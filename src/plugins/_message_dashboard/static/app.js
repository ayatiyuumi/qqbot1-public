/* 群消息监控台的主入口。
 * 阅读顺序：state 保存当前界面状态 → api 请求后台 → loadOverview/loadMessages 取数据
 * → render 开头的函数更新页面 → 文件尾部把按钮事件接到这些函数。
 * features.js 和 health.js 通过 window.dashboard 复用访问验证和当前群信息。
 * 所有来自群聊/API的内容用 textContent 写入，避免把消息当 HTML 执行。
 */
(() => {
  "use strict";
  const API = "/message-dashboard/api";
  const TOKEN_KEY = "message-dashboard-token";
  const $ = (id) => document.getElementById(id);

  // generation 标记当前筛选条件；旧请求即使晚返回，也不能覆盖新条件下的消息列表。
  // pending 暂存轮询结果，让正在阅读旧消息的用户自己决定何时刷新页面。
  // 界面状态只属于当前标签页：筛选条件、已经展示的记录、尚未展示的新记录都放在这里。
  // busy/overviewController 防止同类请求重叠；generation 是消息请求版本，切群或改筛选时递增。
  // messagesReady/overviewReady 描述监控台 HTTP 请求，不等同于 QQ Bot 已连接。
  // signature 用于判断列表是否实际变化，避免每次轮询都重建 DOM、打断焦点或滚动位置。
  const state = {
    token: readToken(),
    groups: [],
    bots: [],
    selectedGroup: null,
    kind: "all",
    query: "",
    botId: "",
    items: [],
    hasMore: false,
    paused: false,
    history: false,
    pending: null,
    generation: 0,
    controller: null,
    busy: false,
    overviewController: null,
    unauthorized: false,
    messagesReady: false,
    overviewReady: false,
    messagesError: "",
    overviewError: "",
    groupSignature: "",
    botSignature: "",
    lastRenderedIds: "",
    lastOverview: null,
  };
  const numberFormat = new Intl.NumberFormat("zh-CN");
  const fullTimeFormat = new Intl.DateTimeFormat("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false
  });
  const clockFormat = new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false
  });
  const dayFormat = new Intl.DateTimeFormat("zh-CN", {
    month: "2-digit",
    day: "2-digit"
  });

  // 访问凭证只保存在当前标签页会话，不写进网址；浏览器禁用存储时使用内存状态。

  function readToken() {
    try {
      return sessionStorage.getItem(TOKEN_KEY) || "";
    } catch {
      return "";
    }
  }

  // 先更新内存，再尝试写 sessionStorage。存储被浏览器禁止时，本次打开的页面仍能使用凭证。
  // 空值会移除保存项；是否允许无凭证访问，由服务器结合访问来源决定。
  function saveToken(value) {
    state.token = value;
    try {
      if (value) sessionStorage.setItem(TOKEN_KEY, value);
      else sessionStorage.removeItem(TOKEN_KEY);
    } catch {
      /* 浏览器禁止存储时，凭证仍可在本页面内使用。 */
    }
  }

  // 统一创建页面元素。文字通过 textContent 设置，不经过 HTML 解析。

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = String(text);
    return node;
  }

  // 这里只选择代码里固定的 SVG 路径；群消息、名称、搜索内容不会被拼进 SVG 标记。
  function svgIcon(kind) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", kind === "bot" ? "M8 8h8a4 4 0 0 1 4 4v4a4 4 0 0 1-4 4H8a4 4 0 0 1-4-4v-4a4 4 0 0 1 4-4ZM12 4v4M9 13v2m6-2v2" : "M20 11a8 8 0 0 1-8 8H5l-3 3v-10a9 9 0 1 1 18-1ZM7 9h9M7 13h6");
    svg.append(path);
    return svg;
  }

  // 把后台统计字段转为有限数值；缺失或非法值显示为 0，不让 NaN/Infinity 进入卡片。
  function finiteNumber(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) ? parsed : 0;
  }

  function formatNumber(value) {
    return numberFormat.format(finiteNumber(value));
  }

  // 后台时间以秒为单位，浏览器 Date 以毫秒为单位，所以要乘1000。

  function dateOf(value) {
    const timestamp = Number(value);
    if (!timestamp || !Number.isFinite(timestamp)) return null;
    const result = new Date(timestamp * 1000);
    return Number.isNaN(result.getTime()) ? null : result;
  }

  function fullTime(value) {
    const date = dateOf(value);
    return date ? fullTimeFormat.format(date) : "—";
  }

  function shortTime(value) {
    const date = dateOf(value);
    if (!date) return "—";
    const today = new Date();
    return (date.toDateString() === today.toDateString() ? "" : `${dayFormat.format(date)} `) + clockFormat.format(date);
  }

  // 同一个 QQ 群可能由多个 Bot 收到消息，所以用 Bot 号与群号一起作为界面身份。
  // 只比较 group_id 会把不同 Bot 的消息来源和发送目标混在一起。
  function groupKey(group) {
    return `${group.bot_id}:${group.group_id}`;
  }

  function selectedGroupName() {
    return state.selectedGroup ? String(state.selectedGroup.group_name || `群 ${state.selectedGroup.group_id}`) : "全部群聊";
  }

  // 统一请求出口：令牌放 Authorization 请求头；JSON 写操作另带 X-Dashboard-Request。
  // signal 由消息加载流程控制，用于取消过时请求；函数内部还有独立超时，二者共用 controller。
  // GET 等读取超时为 15 秒，POST 为 35 秒；POST 超时只能判断回执未知，不能认定 QQ 未发送。
  // 二进制接口返回 Blob，其余读取 JSON；401 标记为 unauthorized，交给上层打开凭证弹窗。
  // finally 清除计时器和外部 abort 监听，避免已结束的请求继续占用资源。
  async function api(path, signal, options = {}) {
    // 三个调用参数：接口路径、可选取消信号、可选POST/二进制设置。
    // 主动超时和外部取消都要清理监听器；请求错误由页面功能决定如何展示。
    const headers = {
      Accept: "application/json"
    };
    if (state.token) headers.Authorization = `Bearer ${state.token}`;
    if (options.body) {
      headers["Content-Type"] = "application/json";
      headers["X-Dashboard-Request"] = "1";
    }
    // 网络断开或服务卡住时主动结束等待，让按钮恢复可用，后续轮询还能重试。
    const controller = new AbortController();
    let timedOut = false;
    const cancel = () => controller.abort();
    if (signal?.aborted) cancel();
    else signal?.addEventListener("abort", cancel, {
      once: true
    });
    const timer = setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, options.method === "POST" ? 35000 : 15000);
    try {
      const response = await fetch(`${API}${path}`, {
        headers,
        method: options.method || "GET",
        body: options.body ? JSON.stringify(options.body) : undefined,
        signal: controller.signal,
        cache: "no-store",
        credentials: "same-origin"
      });
      if (response.status === 401) {
        let detail = "需要有效的访问令牌才能读取消息。";
        try {
          const body = await response.json();
          if (typeof body.detail === "string") detail = body.detail;
        } catch {
          /* 保留通用提示。 */
        }
        const error = new Error(detail);
        error.unauthorized = true;
        throw error;
      }
      if (!response.ok) {
        let message = `请求失败（HTTP ${response.status}）。`;
        try {
          const body = await response.json();
          if (typeof body.detail === "string") message = body.detail;
        } catch {
          /* 使用状态码提示。 */
        }
        const error = new Error(message);
        error.status = response.status;
        throw error;
      }
      if (options.binary) return await response.blob();
      try {
        return await response.json();
      } catch {
        throw new Error("服务返回了无法识别的数据，请检查 Bot 服务状态。");
      }
    } catch (error) {
      if (timedOut) throw new Error(options.method === "POST" ? "发送结果未确认，请查询回执或查看目标群，系统不会自动重发。" : "读取超时，请检查 Bot 服务与网络连接；恢复后会自动重试。");
      throw error;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener("abort", cancel);
    }
  }

  function errorText(error) {
    return error instanceof TypeError ? "无法连接 Bot 服务，请检查 Bot 是否运行以及网络连接。" : String(error.message || "读取失败，请稍后重试。");
  }

  // 只有明确的 401 会切换到未授权状态。网络故障仍保留现有界面，方便恢复后继续查看。
  // dashboard:state 通知发送框、插件面板等扩展同步收起可操作入口。
  function handleAuth(error) {
    if (!error.unauthorized) return false;
    const wasUnauthorized = state.unauthorized;
    state.unauthorized = true;
    $("auth-error").textContent = error.message;
    if (!wasUnauthorized) {
      resetView();
      openAuth();
    }
    return true;
  }

  // 连接徽章综合概览和消息接口的结果；这里表示网页与监控台的连接情况。
  // 各个 Bot 是否在线由 bots 数据另行展示；一个接口成功不能代替另一个接口成功。
  function updateConnection() {
    const badge = $("connection-status"), label = badge.querySelector("span");
    const problem = state.messagesError || state.overviewError;
    badge.className = "connection-badge";
    if (state.unauthorized) {
      badge.classList.add("locked");
      label.textContent = "等待验证";
    }
    else if (problem) {
      badge.classList.add("offline");
      label.textContent = "连接中断";
    }
    else if (state.messagesReady && state.overviewReady) {
      badge.classList.add("online");
      label.textContent = "服务已连接";
    }
    else label.textContent = "正在连接";
    $("error-banner").hidden = !problem && !state.unauthorized;
    $("error-message").textContent = state.unauthorized ? "访问凭证已失效或尚未填写，请验证后继续查看。" : problem;
    $("retry-button").textContent = state.unauthorized ? "填写凭证" : "重试";
    $("access-label").textContent = state.token ? "已使用凭证" : "访问凭证";
    $("auth-clear").hidden = !state.token;
    document.dispatchEvent(new Event("dashboard:state"));
  }

  function updateMode() {
    const stopped = state.paused || state.history;
    $("pause-button").setAttribute("aria-pressed", String(state.paused));
    $("pause-button").querySelector("span").textContent = state.paused ? "继续实时" : "暂停实时";
    $("pause-button").querySelector("path").setAttribute("d", state.paused ? "m8 5 11 7-11 7Z" : "M8 5v14M16 5v14");
    $("feed-mode").classList.toggle("paused", stopped);
    $("feed-mode").querySelector("span").textContent = state.history ? "历史浏览" : state.paused ? "已暂停实时" : "每 3 秒更新";
    $("history-banner").hidden = !state.history;
    $("new-messages-wrapper").hidden = !state.pending;
  }

  // 概览与消息列表分别请求，暂停消息轮询后仍可更新群、Bot、留存统计。
  // 切换凭证时取消这次概览，旧请求即使晚到也不能覆盖新数据。
  async function loadOverview() {
    // 概览与消息列表独立请求。切换凭证后，旧凭证的结果不能覆盖新会话。
    if (state.overviewController || state.unauthorized) return;
    const controller = new AbortController();
    state.overviewController = controller;
    try {
      const data = await api("/overview", controller.signal);
      if (controller.signal.aborted) return;
      state.lastOverview = data;
      state.groups = Array.isArray(data.groups) ? data.groups : [];
      state.bots = Array.isArray(data.bots) ? data.bots : [];
      state.overviewReady = true;
      state.overviewError = "";
      renderOverview(data);
      renderGroups();
      renderBots();
    } catch (error) {
      if (controller.signal.aborted) return;
      if (!handleAuth(error)) state.overviewError = errorText(error);
      if (!state.overviewReady) {
        $("group-list").replaceChildren(element("p", "sidebar-empty", "暂时无法读取群聊，请检查连接后重试。"));
        $("retention-info").textContent = "连接后显示保留策略";
      }
    } finally {
      if (state.overviewController === controller) {
        state.overviewController = null;
        updateConnection();
      }
    }
  }

  // 统计的是数据库当前保留的记录；清理过期记录后数字可能降低，不是从开机起累计的业务成功数。
  function renderOverview(data) {
    $("recording-warning").hidden = !data.recording_error;
    const stats = data.stats || {};
    $("stat-messages").textContent = formatNumber(stats.message_count);
    $("stat-commands").textContent = formatNumber(stats.command_count);
    $("stat-groups").textContent = formatNumber(stats.group_count);
    $("all-group-count").textContent = formatNumber(stats.message_count);
    $("group-total").textContent = formatNumber(state.groups.length);
    const total = finiteNumber(stats.message_count);
    $("command-ratio").textContent = total ? `占已记录消息的 ${(finiteNumber(stats.command_count) / total * 100).toFixed(1)}%` : "按配置的指令前缀识别";
    const online = state.bots.filter((bot) => bot.online).length;
    $("bot-summary").textContent = state.bots.length ? `${online} / ${state.bots.length} 个 Bot 在线` : "暂无 Bot 连接";
    const received = dateOf(stats.last_received_at);
    $("stat-last-time").textContent = received ? clockFormat.format(received) : "暂无消息";
    $("last-time-date").textContent = received ? `${received.getFullYear()} 年 ${received.getMonth() + 1} 月 ${received.getDate()} 日` : "等待 Bot 收到第一条消息";
    $("retention-info").textContent = `保留 ${formatNumber(data.retention_days)} 天 · 最多 ${formatNumber(data.max_messages)} 条`;
    $("recording-since").textContent = data.recording_since ? `开始记录于 ${fullTime(data.recording_since)}` : "";
    if (state.selectedGroup) {
      const updatedGroup = state.groups.find((group) => groupKey(group) === groupKey(state.selectedGroup));
      if (updatedGroup) {
        state.selectedGroup = updatedGroup;
        $("feed-title").textContent = selectedGroupName();
      }
    }
  }

  // 搜索只过滤已获取的群列表；signature 未变化时保留 DOM，避免轮询重置左侧滚动位置。
  // 群名通过 element/textContent 写入；按钮闭包保存对应 Bot 与群的组合身份。
  function renderGroups(force = false) {
    const query = $("group-search").value.trim().toLocaleLowerCase();
    const groups = state.groups.filter((group) => (!state.botId || String(group.bot_id) === state.botId) && (!query || `${group.group_name || ""} ${group.group_id} ${group.bot_id}`.toLocaleLowerCase().includes(query)));
    const signature = JSON.stringify([groups, query, state.botId, state.selectedGroup && groupKey(state.selectedGroup)]);
    if (!force && signature === state.groupSignature) return;
    state.groupSignature = signature;
    const nav = $("group-list"), scrollTop = nav.scrollTop;
    const fragment = document.createDocumentFragment();
    for (const group of groups) {
      const selected = !!state.selectedGroup && groupKey(group) === groupKey(state.selectedGroup);
      const button = element("button", `group-button${selected ? " active" : ""}`);
      button.type = "button";
      button.setAttribute("aria-pressed", String(selected));
      const name = String(group.group_name || `群 ${group.group_id}`);
      button.title = `${name} · 群 ${group.group_id} · Bot ${group.bot_id}`;
      button.append(element("span", "group-avatar", "#"));
      const label = element("span", "group-label");
      label.append(element("span", "group-name", name), element("span", "group-id", `${group.group_id} · Bot ${group.bot_id}`));
      button.append(label, element("span", "group-count", formatNumber(group.message_count)));
      button.addEventListener("click", () => selectGroup(group));
      fragment.append(button);
    }
    if (!groups.length) fragment.append(element("p", "sidebar-empty", query || state.botId ? "没有匹配的群聊" : "还没有群聊记录。Bot 收到消息后，群聊会自动出现在这里。"));
    nav.replaceChildren(fragment);
    nav.scrollTop = scrollTop;
    $("all-groups").classList.toggle("active", !state.selectedGroup);
    $("all-groups").setAttribute("aria-pressed", String(!state.selectedGroup));
  }

  // 保留当前筛选值；所选 Bot 暂时离线时补一个选项，避免静默跳到别的 Bot。
  function renderBots() {
    const bots = [...state.bots];
    if (state.botId && !bots.some((bot) => String(bot.bot_id) === state.botId)) bots.push({
      bot_id: state.botId,
      online: false
    });
    const signature = JSON.stringify(bots);
    if (signature === state.botSignature) return;
    state.botSignature = signature;
    const select = $("bot-filter");
    select.replaceChildren(new Option("所有 Bot", ""));
    for (const bot of bots) select.append(new Option(`${bot.bot_id}${bot.online ? " · 在线" : " · 离线"}`, String(bot.bot_id)));
    select.value = state.botId;
  }

  // 选群会重置消息页、同步 Bot 筛选，并通知发送框和插件面板切换目标。
  // null 表示浏览所有群；它不是可发送消息的实际群号。
  function selectGroup(group) {
    state.selectedGroup = group;
    if (group && state.botId && String(group.bot_id) !== state.botId) {
      state.botId = "";
      $("bot-filter").value = "";
    }
    $("feed-title").textContent = selectedGroupName();
    $("feed-subtitle").textContent = group ? `群 ${group.group_id} · Bot ${group.bot_id}` : "消息时间线";
    renderGroups(true);
    closeSidebar();
    resetMessages();
    document.dispatchEvent(new Event("dashboard:state"));
  }

  // 查询条件用 URLSearchParams 编码；before_id 是数据库记录游标，用于读取更早的 100 条记录。
  // 选择具体群时必须同时传 Bot 号，确保筛选范围与左侧选中的来源一致。
  function messageParams(beforeId) {
    const params = new URLSearchParams({
      kind: state.kind,
      limit: "100"
    });
    const botId = state.selectedGroup ? String(state.selectedGroup.bot_id) : state.botId;
    if (botId) params.set("bot_id", botId);
    if (state.selectedGroup) params.set("group_id", String(state.selectedGroup.group_id));
    if (state.query) params.set("q", state.query);
    if (beforeId !== undefined) params.set("before_id", String(beforeId));
    return params;
  }

  // generation 先递增，再取消旧请求；即使取消来不及，旧响应也无法通过后续版本检查。
  // 这里只清空页面显示与筛选结果，不删除数据库里的历史消息。
  function resetMessages() {
    // 切换群、Bot 或搜索条件时，取消旧请求并让其后续回调失效。
    state.generation += 1;
    if (state.controller) state.controller.abort();
    state.busy = false;
    state.items = [];
    state.pending = null;
    state.history = false;
    state.hasMore = false;
    state.lastRenderedIds = "";
    state.messagesReady = false;
    state.messagesError = "";
    updateMode();
    showEmpty(state.unauthorized ? "locked" : "loading");
    updateResults();
    if (state.unauthorized) {
      $("message-list").setAttribute("aria-busy", "false");
      $("refresh-button").disabled = true;
    } else {
      loadMessages("replace");
    }
  }

  function appendOlder(data) {
    // 用数据库 ID 去重：加载历史页时，实时轮询或清理可能已改变页边界。
    const existing = new Set(state.items.map((item) => String(item.id)));
    const older = data.items.filter((item) => !existing.has(String(item.id)));
    state.items.push(...older);
    state.hasMore = !!data.has_more;
    appendMessages(older);
    state.lastRenderedIds = state.items.map((item) => String(item.id)).join(",");
  }

  function receiveLatest(data, mode) {
    const newIds = data.items.map((item) => String(item.id)).join(",");
    // 离开列表顶部或正在展开详情时，不替换正在阅读的 DOM；用提示让用户自行更新。
    const hasOpenDetails = !!$("message-list").querySelector("details[open]");
    const readingOlder = $("message-list").getBoundingClientRect().top < 15 || hasOpenDetails || $("message-list").contains(document.activeElement);
    if (mode === "poll" && state.items.length && newIds !== state.lastRenderedIds && readingOlder) {
      // 保留当前 DOM、滚动位置和展开状态，只显示“有新消息”的提示。
      state.pending = data;
      const previousIds = new Set(state.items.map((item) => String(item.id)));
      const count = data.items.filter((item) => !previousIds.has(String(item.id))).length;
      $("new-messages-label").textContent = count ? `有 ${count}${data.has_more && count === data.items.length ? "+" : ""} 条新消息，点击更新` : "记录已更新，点击刷新列表";
    } else if (newIds !== state.lastRenderedIds || !state.items.length || mode === "replace") {
      applyMessages(data);
    } else {
      state.hasMore = !!data.has_more;
    }
  }

  // mode 区分首次/刷新、定时轮询、历史翻页；同一时刻只允许一个消息请求执行。
  // 版本相同才处理响应；历史翻页按记录 id 去重，再把较早记录接到列表末尾。
  // 用户滚动阅读、展开媒体或正在操作列表时，把轮询结果放 pending，由用户点击更新。
  // finally 也要核对版本：旧请求结束时不能解锁新请求的按钮或覆盖新请求的连接状态。
  async function loadMessages(mode = "poll") {
    // poll=实时轮询，replace=换筛选/主动刷新，more=继续读历史页。
    // 请求开始记住generation，结束时再比较，防止不同群的结果交错覆盖。
    if (state.busy || state.unauthorized) return;
    if (mode === "poll" && (state.paused || state.history)) return;
    const generation = state.generation, controller = new AbortController();
    state.controller = controller;
    state.busy = true;
    const before = mode === "more" && state.items.length ? state.items[state.items.length - 1].id : undefined;
    $("message-list").setAttribute("aria-busy", "true");
    $("refresh-button").disabled = true;
    $("load-more").disabled = true;
    try {
      const data = await api(`/messages?${messageParams(before)}`, controller.signal);
      if (generation !== state.generation) return;
      if (!Array.isArray(data.items)) throw new Error("消息列表格式不正确，请检查服务端版本。");
      state.messagesReady = true;
      state.messagesError = "";
      if (mode === "more") appendOlder(data);
      else receiveLatest(data, mode);
      $("last-updated").textContent = `更新于 ${clockFormat.format(new Date())}`;
      updateMode();
      updateResults();
    } catch (error) {
      if (error.name === "AbortError" || generation !== state.generation) return;
      if (!handleAuth(error)) state.messagesError = errorText(error);
      if (!state.items.length) showEmpty(state.unauthorized ? "locked" : "error");
    } finally {
      if (generation === state.generation) {
        state.busy = false;
        $("message-list").setAttribute("aria-busy", "false");
        $("refresh-button").disabled = false;
        $("load-more").disabled = false;
        updateResults();
        updateConnection();
      }
    }
  }

  function clearMessageList(...children) {
    document.dispatchEvent(new Event("dashboard:clear-media"));
    $("message-list").replaceChildren(...children);
  }

  function applyMessages(data) {
    state.items = data.items;
    state.hasMore = !!data.has_more;
    state.pending = null;
    state.lastRenderedIds = state.items.map((item) => String(item.id)).join(",");
    clearMessageList();
    if (state.items.length) appendMessages(state.items);
    else showEmpty("empty");
  }

  // 先在 DocumentFragment 中构建一批行，再一次加入页面，减少逐条插入触发布局计算。
  function appendMessages(items) {
    const fragment = document.createDocumentFragment();
    for (const item of items) fragment.append(messageRow(item));
    $("message-list").append(fragment);
  }

  function updateResults() {
    $("results-label").textContent = state.items.length ? `已显示 ${formatNumber(state.items.length)} 条消息 · 最新在前` : state.messagesReady ? "暂无匹配记录" : state.unauthorized ? "验证后显示消息" : state.messagesError ? "读取失败" : "正在读取记录…";
    $("load-more").hidden = !state.hasMore || !state.items.length;
    $("load-more").disabled = state.busy;
  }

  function avatarHue(value) {
    let hash = 0;
    for (const char of String(value)) hash = (hash * 31 + char.charCodeAt(0)) | 0;
    return [218, 167, 32, 274, 195, 346][Math.abs(hash) % 6];
  }

  // 此处只展示记录摘要和媒体入口，不会为了每条消息立即请求图片或合并转发。
  // 超过长度/行数阈值的文字先折叠，完整字符串仍保留在当前对象中，展开时恢复显示。
  // 原始聊天内容用 textContent；媒体详情在 features.js 中由用户展开后按需加载。
  function messageRow(item) {
    // 一条记录分为发送者、群与时间、正文、附件展开入口、详情几块。
    // 本函数只创建页面；用户主动展开附件后，features.js才向QQ读具体内容。
    const row = element("article", `message-row${item.is_command ? " command-row" : ""}`);
    row.dataset.messageId = String(item.id);
    const sender = String(item.user_name || item.user_id || "未知发送者");
    const avatar = element("span", `sender-avatar avatar-${avatarHue(item.user_id || sender)}`, Array.from(sender).slice(0, 1).join(""));
    avatar.setAttribute("aria-hidden", "true");
    row.append(avatar);
    const content = element("div", "message-content"), meta = element("div", "message-meta");
    const senderNode = element("span", "sender-name", sender);
    senderNode.title = `${sender} · ${item.user_id || "未知用户"}`;
    meta.append(senderNode, element("span", "meta-separator", "·"));
    const groupButton = element("button", "message-group", item.group_name || `群 ${item.group_id}`);
    groupButton.type = "button";
    groupButton.title = `查看群 ${item.group_id} 的消息`;
    groupButton.addEventListener("click", () => selectGroup({
      bot_id: item.bot_id,
      group_id: item.group_id,
      group_name: item.group_name
    }));
    meta.append(groupButton);
    if (item.is_command) meta.append(element("span", "message-badge", "⌘ 指令"));
    if (item.is_tome) meta.append(element("span", "message-badge mention-badge", "@ Bot"));
    const time = element("time", "message-time", shortTime(item.time || item.received_at));
    const date = dateOf(item.time || item.received_at);
    if (date) time.dateTime = date.toISOString();
    time.title = fullTime(item.time || item.received_at);
    meta.append(time);
    content.append(meta);
    const segments = Array.isArray(item.segments) ? item.segments : [];
    if (segments.some(segment => ["image", "forward"].includes(segment.type))) {
      const media = element("details", "media-details");
      media.dataset.recordId = String(item.id);
      media.append(element("summary", "", segments.some(segment => segment.type === "forward") ? "展开合并转发" : "查看图片"), element("div", "media-body"));
      content.append(media);
    }
    const messageText = item.text === undefined || item.text === null || item.text === "" ? segments.map((segment) => segment.text || `[${segment.type || "消息"}]`).join(" ") || "[无文本消息]" : String(item.text);
    const body = element("div", `message-text${item.is_command ? " is-command" : ""}`, messageText);
    const longText = messageText.length > 360 || messageText.split("\n").length > 5;
    if (longText) body.classList.add("truncated");
    content.append(body);
    if (longText) {
      const expand = element("button", "expand-text", "展开完整消息");
      expand.type = "button";
      expand.setAttribute("aria-expanded", "false");
      expand.addEventListener("click", () => {
        const collapsed = body.classList.toggle("truncated");
        expand.textContent = collapsed ? "展开完整消息" : "收起消息";
        expand.setAttribute("aria-expanded", String(!collapsed));
      });
      content.append(expand);
    }
    const bottom = element("div", "message-bottom"), botTag = element("span", "bot-tag");
    botTag.append(svgIcon("bot"), document.createTextNode(`Bot ${item.bot_id}`));
    bottom.append(botTag, element("span", "", `QQ ${item.user_id || "—"}`));
    const details = element("details", "message-details");
    details.append(element("summary", "", "详情"));
    const detailBody = element("div", "details-body");
    for (const [label, value] of [["发送者 QQ", item.user_id], ["群号", item.group_id], ["Bot QQ", item.bot_id], ["消息 ID", item.message_id], ["消息时间", fullTime(item.time)], ["接收时间", fullTime(item.received_at)]]) {
      const cell = element("div", "detail-item");
      cell.append(element("span", "detail-label", label), element("span", "detail-value", value === undefined || value === null || value === "" ? "—" : value));
      detailBody.append(cell);
    }
    if (item.is_command) {
      const command = element("div", "detail-item wide");
      command.append(element("span", "detail-label", "识别的指令（不代表执行成功）"), element("span", "detail-value", item.command || "根据指令前缀识别"));
      detailBody.append(command);
    }
    if (segments.length) {
      const segmentCell = element("div", "detail-item wide");
      segmentCell.append(element("span", "detail-label", "消息分段"), element("span", "detail-value", segments.map((segment) => `${segment.type || "未知"}${segment.text ? `：${segment.text}` : ""}`).join("\n")));
      detailBody.append(segmentCell);
    }
    details.append(detailBody);
    bottom.append(details);
    content.append(bottom);
    row.append(content);
    return row;
  }

  function showEmpty(kind) {
    const modes = {
      loading: ["正在加载消息", "连接 Bot，读取最近的群聊记录。"],
      empty: state.query || state.kind !== "all" || state.botId || state.selectedGroup ? ["没有找到匹配的消息", "尝试调整关键词、消息类型或群聊筛选。这里只显示启用监控后收到的记录。"] : ["等待第一条群消息", "Bot 收到群消息后，会自动显示在这里。请确认 Bot 已连接并已加入需要观察的群聊。"],
      error: ["暂时无法读取消息", "请检查 Bot 服务是否运行。连接恢复后，监控台会自动重试。"],
      locked: ["验证后查看群消息", "填写配置的访问令牌，即可连接此监控台。"],
    };
    const [title, description] = modes[kind], container = element("div", "empty-state");
    const symbol = element("span", kind === "loading" ? "loading-spinner" : "empty-icon");
    symbol.setAttribute("aria-hidden", "true");
    if (kind !== "loading") symbol.append(svgIcon("message"));
    container.append(symbol, element("h3", "", title), element("p", "", description));
    clearMessageList(container);
  }

  // 主动刷新回到最新记录：使旧请求失效、退出历史模式、清除待展示的新消息。
  // scroll 只决定是否滚回顶部，不影响后台数据库查询范围。
  function refreshLatest(scroll = false) {
    state.history = false;
    state.pending = null;
    updateMode();
    // 主动刷新可以抢占尚未结束的轮询；generation 防止旧轮询随后写回。
    if (state.busy) {
      state.generation += 1;
      if (state.controller) state.controller.abort();
      state.busy = false;
    }
    loadMessages("replace");
    loadOverview();
    if (scroll) $("feed-title").scrollIntoView({
      behavior: "smooth",
      block: "start"
    });
  }

  function openAuth() {
    $("auth-token").value = state.token;
    $("auth-clear").hidden = !state.token;
    if (!$("auth-dialog").open) $("auth-dialog").showModal();
  }

  function closeSidebar() {
    $("sidebar").classList.remove("open");
    $("sidebar-scrim").hidden = true;
    $("mobile-menu").setAttribute("aria-expanded", "false");
  }

  // 最后把用户操作接到上面的函数。注册监听器不会立即执行点击动作。
  $("all-groups").addEventListener("click", () => selectGroup(null));
  $("group-search").addEventListener("input", () => renderGroups(true));
  let searchTimer;
  $("message-search").addEventListener("input", () => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      state.query = $("message-search").value.trim();
      resetMessages();
    }, 300);
  });
  for (const button of document.querySelectorAll("[data-kind]")) button.addEventListener("click", () => {
    state.kind = button.dataset.kind;
    for (const other of document.querySelectorAll("[data-kind]")) {
      const selected = other === button;
      other.classList.toggle("selected", selected);
      other.setAttribute("aria-pressed", String(selected));
    }
    resetMessages();
  });
  $("bot-filter").addEventListener("change", () => {
    state.botId = $("bot-filter").value;
    if (state.selectedGroup && state.botId && String(state.selectedGroup.bot_id) !== state.botId) state.selectedGroup = null;
    $("feed-title").textContent = selectedGroupName();
    $("feed-subtitle").textContent = state.selectedGroup ? `群 ${state.selectedGroup.group_id} · Bot ${state.selectedGroup.bot_id}` : "消息时间线";
    renderGroups(true);
    resetMessages();
  });
  // 暂停的是网页消息更新；机器人采集、后台订阅和数据库留存仍由服务器继续管理。
  $("pause-button").addEventListener("click", () => {
    state.paused = !state.paused;
    if (!state.paused && state.history) state.history = false;
    updateMode();
    if (!state.paused) refreshLatest();
  });
  $("refresh-button").addEventListener("click", () => refreshLatest());
  $("retry-button").addEventListener("click", () => {
    if (state.unauthorized) openAuth();
    else refreshLatest();
  });
  $("latest-button").addEventListener("click", () => refreshLatest(true));
  $("new-messages-button").addEventListener("click", () => {
    if (state.pending) {
      applyMessages(state.pending);
      updateMode();
      updateResults();
      $("feed-title").scrollIntoView({
        behavior: "smooth",
        block: "start"
      });
    }
  });
  $("load-more").addEventListener("click", () => {
    if (state.busy) return;
    state.history = true;
    state.pending = null;
    updateMode();
    loadMessages("more");
  });
  // 清除旧凭证取得的快照，保留尚未确认的发送编号，避免重复发消息。
  function resetView() {
    document.dispatchEvent(new Event("dashboard:reset"));
    state.overviewController?.abort();
    state.overviewController = null;
    state.overviewError = "";
    state.messagesError = "";
    state.groups = [];
    state.bots = [];
    state.overviewReady = false;
    state.groupSignature = "";
    state.botSignature = "";
    state.selectedGroup = null;
    state.botId = "";
    state.lastOverview = null;
    $("feed-title").textContent = "全部群聊";
    $("feed-subtitle").textContent = "消息时间线";
    $("bot-summary").textContent = "等待验证";
    $("recording-since").textContent = "";
    $("recording-warning").hidden = true;
    $("group-total").textContent = "0";
    $("command-ratio").textContent = "按配置的指令前缀识别";
    $("last-time-date").textContent = "验证后显示记录";
    for (const id of ["stat-messages", "stat-commands", "stat-groups", "stat-last-time", "all-group-count"]) $(id).textContent = "—";
    renderGroups(true);
    renderBots();
    resetMessages();
    loadOverview();
    updateConnection();
  }

  $("access-button").addEventListener("click", () => {
    $("auth-error").textContent = "";
    openAuth();
  });
  $("auth-close").addEventListener("click", () => $("auth-dialog").close());
  $("auth-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const token = $("auth-token").value.trim();
    if (!token) {
      $("auth-error").textContent = "请填写访问令牌。";
      $("auth-token").focus();
      return;
    }
    saveToken(token);
    state.unauthorized = false;
    $("auth-error").textContent = "";
    $("auth-dialog").close();
    resetView();
  });
  // 退出凭证时清除页面里的群、Bot、消息及统计快照，并取消旧请求。
  // 不能仅清除 token 而继续展示上一个凭证取得的数据；下一次连接会重新加载。
  $("auth-clear").addEventListener("click", () => {
    saveToken("");
    state.unauthorized = false;
    $("auth-dialog").close();
    // 清除现有记录，远程访问会重新要求验证；本机仍可按服务端规则直接查看。
    resetView();
  });
  $("mobile-menu").addEventListener("click", () => {
    const open = $("sidebar").classList.toggle("open");
    $("sidebar-scrim").hidden = !open;
    $("mobile-menu").setAttribute("aria-expanded", String(open));
  });
  $("sidebar-scrim").addEventListener("click", closeSidebar);
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeSidebar();
    if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey && !$("auth-dialog").open && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement.tagName) && !document.activeElement.isContentEditable) {
      event.preventDefault();
      $("message-search").focus();
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      loadOverview();
      loadMessages();
    }
  });

  // 扩展功能通过这个小接口读取选中群/调用 API，并按下面的只读约定使用返回的数据。
  // 三个脚本的协作接口：扩展复用认证请求、认证错误处理和当前选择，无需重复维护主流程。
  // context 返回新的外层对象，但其中群与 Bot 对象仍是引用；扩展应按只读约定使用。
  window.dashboard = {
    request: api,
    handleAuth,
    context: () => ({
      group: state.selectedGroup,
      bots: state.bots,
      overview: state.lastOverview,
      unauthorized: state.unauthorized,
      connected: state.overviewReady && !state.overviewError
    })
  };
  updateMode();
  updateConnection();
  loadOverview();
  loadMessages("replace");
  // 每 3 秒检查一次；标签页隐藏或未授权时跳过。loadMessages 再判断暂停、历史模式和 busy。
  setInterval(() => {
    if (!document.hidden && !state.unauthorized) {
      loadOverview();
      loadMessages();
    }
  }, 3000);
})();
