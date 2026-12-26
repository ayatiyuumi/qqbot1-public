/* 发送与附件预览。
 * 第一部分：读取当前目标 → 提交唯一请求编号 → 展示/查询回执。
 * 第二部分：用户展开附件 → 读取结构化节点 → 按需请求图片。
 * 文件后半部另有插件管理入口，共用 app.js 的访问验证。
 * 群聊/API返回的所有文字都通过 textContent 写入页面。
 */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const dashboard = window.dashboard;
  if (!dashboard) return;

  // 同一条发送请求在结果未知时保留 ID，只允许查询回执，不自动重新发一遍。
  let activeRequestId = "";
  let sendBusy = false;
  const objectUrls = new Set();
  let mediaController = new AbortController();

  function clearMedia() {
    mediaController.abort();
    mediaController = new AbortController();
    for (const url of objectUrls) URL.revokeObjectURL(url);
    objectUrls.clear();
  }

  // 生成一次发送操作的 request_id。先用浏览器 randomUUID，再用随机字节构造兼容的 UUID。
  // 这个编号由前端保留并交给服务器去重；查询回执继续用同一编号，不能重新生成后重发。
  function uuid() {
    // 每次新的发送分配一个编号；不是给消息内容做随机命名。
    if (crypto.randomUUID) return crypto.randomUUID();
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    return [...bytes]
      .map((value, index) =>
        `${index === 4 || index === 6 || index === 8 || index === 10 ? "-" : ""}${value.toString(16).padStart(2, "0")}`
      )
      .join("");
  }

  // 发送目标来自左侧明确选中的群；还要找到对应在线 Bot。浏览全部群时不会猜测目标。
  function currentTarget() {
    const context = dashboard.context();
    const group = context.group;
    const bot = group && context.bots.find((item) =>
      String(item.bot_id) === String(group.bot_id)
    );
    return { context, group, online: !!bot?.online };
  }

  // 发送需要后台开启发送、明确群目标、在线 Bot、有效访问状态，且没有正在提交/未核实的操作。
  // 按钮禁用只是交互提示；服务器仍会再次校验授权、目标与发送规则。
  function updateComposer() {
    // 只有目标群、Bot、访问验证和连接均准备好，且没有未知回执时才能编辑发送。
    const { context, group, online } = currentTarget();
    const enabled = !!context.overview?.sending_enabled;
    const ready = enabled
      && group
      && online
      && !context.unauthorized
      && context.connected
      && !sendBusy
      && !activeRequestId;
    $("send-text").disabled = !ready;
    $("send-button").disabled = !ready || !$("send-text").value.trim();
    if (!enabled && context.overview) {
      $("send-target").textContent = "当前服务未启用发送";
      $("send-hint").textContent = "请重启 Bot 并确认 message_dashboard 已正常加载。";
    } else if (!group) {
      $("send-target").textContent = "请先选择一个群聊";
      $("send-hint").textContent = "消息将以所选 Bot 的身份发送。";
    } else {
      $("send-target").textContent = `${group.group_name || `群 ${group.group_id}`} · Bot ${group.bot_id}`;
      $("send-hint").textContent = online
        ? "只发送纯文字；Ctrl + Enter 可发送。"
        : "该 Bot 当前离线，暂时不能发送。";
    }
  }

  // sent：确认完成，清空编号和输入；failed：确认失败，释放编号并保留文字供修改。
  // pending/unknown：继续保留编号，展示查询与人工核实入口，避免将一次超时变成重复发送。
  function showReceipt(receipt, preview) {
    const status = String(receipt?.status || "unknown");
    const labels = {
      sent: "发送成功",
      failed: "发送失败",
      pending: "正在等待 QQ 回执",
      unknown: "发送结果未确认"
    };
    const box = $("send-result");
    box.className = `send-result ${status}`;
    box.hidden = false;
    $("send-status").textContent = `${labels[status] || "发送状态未知"}：${receipt?.detail || "没有更多信息。"}`;
    $("send-preview").textContent = preview ? `内容：${preview}` : "";
    $("send-check").hidden = !["pending", "unknown"].includes(status);
    $("send-dismiss").hidden = status !== "unknown";
    if (status === "sent") {
      activeRequestId = "";
      $("send-text").value = "";
      $("send-count").textContent = "0 / 2000";
    } else if (status === "failed") {
      activeRequestId = "";
    }
    updateComposer();
  }

  // 这是按原 request_id 读取结果的 GET 请求，只查回执，不调用新的消息发送。
  // 正在查询时锁住提交入口，查询结束后按回执状态决定是否允许下一次操作。
  async function queryReceipt() {
    // 查询已有请求的结果，不重新调用发送接口。
    if (!activeRequestId || sendBusy) return;
    sendBusy = true;
    updateComposer();
    try {
      const receipt = await dashboard.request(
        `/send/${encodeURIComponent(activeRequestId)}`
      );
      showReceipt(receipt, $("send-text").value);
    } catch (error) {
      if (!dashboard.handleAuth(error)) {
        showReceipt(
          {
            status: "unknown",
            detail: error.message || "回执查询失败，请查看目标群。"
          },
          $("send-text").value
        );
      }
    } finally {
      sendBusy = false;
      updateComposer();
    }
  }

  $("send-text").addEventListener("input", () => {
    $("send-count").textContent = `${$("send-text").value.length} / 2000`;
    updateComposer();
  });
  $("send-text").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && event.ctrlKey) {
      event.preventDefault();
      $("send-form").requestSubmit();
    }
  });
  // 提交前固定 Bot、群号、文字和 request_id，然后 POST 到后台；等待期间禁止并发提交。
  // 发生网络错误/超时仍保留编号，因为 QQ 侧可能已完成发送，只是网页没有收到结果。
  $("send-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const { group, online } = currentTarget();
    const text = $("send-text").value;
    if (!group
      || !online
      || !text.trim()
      || sendBusy
      || activeRequestId
    ) return;
    activeRequestId = uuid();
    sendBusy = true;
    $("send-result").hidden = false;
    $("send-result").className = "send-result pending";
    $("send-status").textContent = `正在发送到 ${group.group_name || `群 ${group.group_id}`}…`;
    $("send-preview").textContent = `内容：${text}`;
    $("send-check").hidden = true;
    $("send-dismiss").hidden = true;
    updateComposer();
    try {
      const receipt = await dashboard.request("/send", undefined, {
        method: "POST",
        body: {
          request_id: activeRequestId,
          bot_id: String(group.bot_id),
          group_id: String(group.group_id),
          text
        },
      });
      showReceipt(receipt, text);
    } catch (error) {
      if (!dashboard.handleAuth(error)) {
        // 网络错误发生时不能判断 QQ 是否收到，因此保留同一个 request_id 供查询。
        showReceipt(
          {
            status: "unknown",
            detail: error.message || "无法确认发送结果，请先查看目标群。"
          },
          text
        );
      }
    } finally {
      sendBusy = false;
      updateComposer();
    }
  });
  $("send-check").addEventListener("click", queryReceipt);
  // 这是用户已核实目标群后的显式解锁：释放旧编号，保留输入，允许用户决定下一次发送。
  $("send-dismiss").addEventListener("click", () => {
    // 用户明确关闭未知结果后才解除发送锁；下一次发送会生成全新的请求 ID。
    activeRequestId = "";
    $("send-result").hidden = true;
    updateComposer();
    $("send-text").focus();
  });

  function node(tag, className, text) {
    const value = document.createElement(tag);
    if (className) value.className = className;
    if (text !== undefined) value.textContent = String(text);
    return value;
  }

  // 图片通过后台短键接口取得 Blob，再生成当前页面的 object URL；不把原始远程地址直接嵌入。
  // 消息列表替换后取消本轮下载，晚到的附件也不能再创建地址。
  async function renderImage(segment, parent) {
    // 浏览器拿的是短期图片编号。服务端验证原地址，浏览器只显示下载后的Blob。
    const card = node("figure", "media-image loading");
    card.append(node("div", "image-placeholder", "正在读取图片…"));
    parent.append(card);
    const signal = mediaController.signal;
    try {
      const blob = await dashboard.request(
        `/images/${encodeURIComponent(segment.image_key)}`,
        signal,
        { binary: true }
      );
      if (signal.aborted) return;
      const url = URL.createObjectURL(blob);
      objectUrls.add(url);
      const image = node("img");
      image.alt = "群聊图片预览";
      image.loading = "lazy";
      image.src = url;
      card.className = "media-image";
      card.replaceChildren(image);
    } catch (error) {
      if (!signal.aborted && !dashboard.handleAuth(error)) {
        card.className = "media-image error";
        card.replaceChildren(
          node("div", "image-placeholder", error.message || "图片加载失败。")
        );
      }
    }
  }

  // loaded 防止成功后重复拉取，loading 防止双击造成并行请求；失败后仍允许再次展开重试。
  // 依据本地消息记录 id 向后台请求完整内容，后台负责实际媒体访问与大小限制。
  async function loadContent(details) {
    // dataset记录同一展开区域是否已加载/正在加载，防止反复展开重复请求。
    if (details.dataset.loaded === "true"
      || details.dataset.loading === "true"
    ) return;
    details.dataset.loading = "true";
    const body = details.querySelector(".media-body");
    const signal = mediaController.signal;
    body.replaceChildren(node("p", "media-loading", "正在从 QQ 读取消息内容…"));
    try {
      const data = await dashboard.request(
        `/messages/${encodeURIComponent(details.dataset.recordId)}/content`, signal
      );
      if (signal.aborted) return;
      body.replaceChildren();
      for (const item of Array.isArray(data.nodes) ? data.nodes : []) {
        body.append(renderForwardNode(item, 0));
      }
      if (!body.children.length)
        body.append(node("p", "media-loading", "这条消息没有可展示的内容。"));
      if (data.truncated)
        body.append(node("p", "media-limit", "合并转发内容较多，已按安全上限截断。"));
      details.dataset.loaded = "true";
    } catch (error) {
      if (!signal.aborted && !dashboard.handleAuth(error))
        body.replaceChildren(node("p", "media-error", error.message || "内容读取失败。"));
    } finally {
      details.dataset.loading = "false";
    }
  }

  // 合并转发节点递归显示；缩进最多取 4 层只是样式限制，实际深度/节点预算由后台处理。
  function renderForwardNode(item, depth) {
    const forwarded = node("article", `forward-node forward-depth-${Math.min(depth, 4)}`);
    const heading = node("div", "forward-heading", item.user_name || "群聊成员");
    if (item.time)
      heading.append(
        node("time", "", new Date(Number(item.time) * 1000).toLocaleString("zh-CN"))
      );
    forwarded.append(heading);
    const content = node("div", "forward-content");
    renderSegments(item.segments, content, depth);
    forwarded.append(content);
    return forwarded;
  }

  // 逐种消息段选择展示方法：文字写 textContent，图片按需获取，转发节点递归构建详情。
  // 此函数组织 DOM；不支持的段保留可读摘要，不能当作原始 HTML 插入。
  function renderSegments(segments, parent, depth) {
    for (const segment of Array.isArray(segments) ? segments : []) {
      if (segment.type === "image" && segment.image_key) {
        renderImage(segment, parent);
      } else if (segment.type === "forward") {
        const nodes = Array.isArray(segment.nodes) ? segment.nodes : [];
        const nested = node("details", "nested-forward");
        // 外层已由用户主动展开；内层默认展开，让具体内容立即可见，也可以手动收起。
        nested.open = true;
        nested.append(
          node("summary", "", `合并转发${nodes.length ? ` · ${nodes.length} 条` : ""}`)
        );
        const nestedBody = node("div", "nested-forward-body");
        for (const child of nodes)
          nestedBody.append(renderForwardNode(child, depth + 1));
        if (!nodes.length && !segment.notice)
          nestedBody.append(node("p", "media-loading", "这层合并转发没有可展示的内容。"));
        if (segment.notice)
          nestedBody.append(node("p", "media-limit", segment.notice));
        if (segment.truncated)
          nestedBody.append(node("p", "media-limit", "内容较多，已按安全上限截断。"));
        nested.append(nestedBody);
        parent.append(nested);
      } else {
        parent.append(
          node("span", "forward-text", segment.text || `[${segment.type || "消息"}]`)
        );
      }
    }
  }

  document.addEventListener("toggle", (event) => {
    const details = event.target;
    if (details instanceof HTMLDetailsElement
      && details.classList.contains("media-details")
      && details.open
    ) loadContent(details);
  }, true);
  document.addEventListener("dashboard:state", updateComposer);
  document.addEventListener("dashboard:clear-media", clearMedia);
  window.addEventListener("beforeunload", clearMedia);
  updateComposer();
})();

/* 插件管理。复用主页面的认证 API；群级状态由 group_settings 在下一条事件立即读取。 */
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  let scope = "global",
    items = [],
    loading = false;
  let itemsKey = "", requestKey = "", refreshPending = false;
  const saving = new Set();
  const element = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  function selectedGroup() {
    return window.dashboard?.context?.().group || null;
  }
  // 把管理范围与当前目标组成版本键：global 或 group:Bot号:群号。
  // API 请求发出后切换范围/群聊，会改变这个键，迟到响应因此失去更新当前面板的资格。
  function selectionKey() {
    // 记录状态属于哪个管理范围；同一群号在不同 Bot 下也要区分。
    const group = selectedGroup();
    return scope === "group" && group
      ? `group:${group.bot_id}:${group.group_id}`
      : "global";
  }
  function canManage() {
    const context = window.dashboard?.context?.();
    return !!context?.connected && !context.unauthorized;
  }
  function setNotice(text, error = false) {
    const notice = $("plugin-notice");
    notice.textContent = text;
    notice.classList.toggle("error", error);
  }
  function updateScopeControls() {
    const group = selectedGroup(),
      groupButton = document.querySelector('[data-plugin-scope="group"]');
    groupButton.disabled = !group;
    if (!group && scope === "group") scope = "global";
    for (const button of document.querySelectorAll("[data-plugin-scope]")) {
      const active = button.dataset.pluginScope === scope;
      button.classList.toggle("selected", active);
      button.setAttribute("aria-pressed", String(active));
    }
    $("plugin-description").textContent = scope === "group"
      ? `正在管理「${group.group_name || `群 ${group.group_id}`}」：开关立即生效。`
      : "全局状态决定 Bot 下次启动时是否加载插件。";
  }
  // item.enabled 与 group_enabled 分别属于全局目录状态和群级状态，不可互相替代。
  // 受保护、读取中、无访问权限、旧目标数据、正在保存的项目都禁用按钮，防止展示可误操作的状态。
  function render() {
    const list = $("plugin-list");
    list.replaceChildren();
    if (!items.length) {
      list.append(element("p", "sidebar-empty", loading ? "正在读取插件状态…" : "没有读取到可管理插件。"));
      return;
    }
    for (const item of items) {
      const enabled = scope === "group" ? item.group_enabled !== false : !!item.enabled;
      const row = element("article", "plugin-row"),
        name = element("div", "plugin-name");
      name.append(
        element("strong", "", item.label || item.name),
        element("small", "", item.protected
          ? "管理/监控插件，受保护"
          : scope === "group"
            ? (enabled ? "本群：已开启 · 即时" : (item.opt_in ? "本群未开启 · 默认关（OPT_IN）" : "本群：已关闭 · 即时"))
            : (enabled ? "下次启动：加载" : "下次启动：不加载")
        )
      );
      const button = element(
        "button", enabled ? "is-on" : "", enabled ? "已开启" : "已关闭"
      );
      button.type = "button";
      button.disabled = item.protected || loading || !canManage()
        || itemsKey !== selectionKey() || saving.has(`${itemsKey}:${item.name}`);
      if (!item.protected) button.addEventListener("click", () => toggle(item, !enabled, button));
      row.append(name, button);
      list.append(row);
    }
  }
  // 请求前记录范围和 selectionKey；请求完成后再次比对，避免 A 群结果覆盖刚切换的 B 群。
  // loading 期间的新刷新先记为 refreshPending；旧请求 finally 解锁后再读取最新目标。
  // 未授权时先清空项目；页面重新认证后重新获取，不复用上一凭证的插件状态。
  async function refresh() {
    // 群级开关读取所选群的即时状态；全局开关读取下次启动的目录状态。
    updateScopeControls();
    if (!canManage()) {
      items = [];
      itemsKey = "";
      render();
      return;
    }
    if (loading) {
      // 切群时正在读取的请求仍属于旧目标；记住补刷，并立刻撤下旧目标的按钮。
      refreshPending = true;
      if (requestKey !== selectionKey()) {
        items = [];
        itemsKey = "";
        render();
      }
      return;
    }
    loading = true;
    requestKey = selectionKey();
    const requestedKey = requestKey;
    const requestedScope = scope;
    if (itemsKey !== requestedKey) {
      items = [];
      itemsKey = "";
    }
    $("plugin-refresh").disabled = true;
    render();
    const group = selectedGroup();
    try {
      const suffix = requestedScope === "group" && group
        ? `?group_id=${encodeURIComponent(group.group_id)}`
        : "";
      const data = await window.dashboard.request(`/plugins${suffix}`);
      if (!canManage() || requestedKey !== selectionKey()) {
        refreshPending = canManage();
        return;
      }
      items = Array.isArray(data.items) ? data.items : [];
      itemsKey = requestedKey;
      render();
      setNotice(requestedScope === "group"
        ? "本群开关会立即影响后续消息和已接入的后台推送。"
        : "全局开关不会热卸载正在运行的代码；请重启 Bot 后生效。"
      );
    } catch (error) {
      if (requestedKey === selectionKey()) {
        window.dashboard.handleAuth(error);
        items = [];
        itemsKey = "";
        setNotice(String(error.message || "读取插件失败。"), true);
      }
    }
    finally {
      loading = false;
      $("plugin-refresh").disabled = false;
      render();
      if (refreshPending) {
        refreshPending = false;
        refresh();
      }
    }
  }
  // 保存请求固定点击时的范围、群号与目标键；saving 按目标与插件名称锁定同一项操作。
  // 切群后旧保存仍可能完成，但其回执只能更新原目标，不能覆盖当前面板的提示或按钮状态。
  // 保存后刷新服务器状态；finally 释放本次锁，再按当前选择重画按钮。
  async function toggle(item, enabled, button) {
    // 点击后先禁用按钮，再保存。成功后重新读取状态，不靠按钮文字猜保存结果。
    const targetKey = selectionKey();
    const savingKey = `${targetKey}:${item.name}`;
    if (button.disabled || loading || !canManage() || itemsKey !== targetKey || saving.has(savingKey)) return;
    const group = selectedGroup();
    const targetScope = scope;
    saving.add(savingKey);
    button.disabled = true;
    setNotice("正在保存插件设置…");
    try {
      const path = targetScope === "group" && group
        ? `/plugins/groups/${encodeURIComponent(group.group_id)}`
        : "/plugins/global";
      const result = await window.dashboard.request(path, undefined, {
        method: "POST",
        body: { plugin_name: item.name, enabled }
      });
      if (canManage() && targetKey === selectionKey()) {
        setNotice(result.message || "设置已保存。");
        await refresh();
      }
    } catch (error) {
      if (targetKey === selectionKey()) {
        window.dashboard.handleAuth(error);
        setNotice(String(error.message || "保存失败。"), true);
      }
    } finally {
      saving.delete(savingKey);
      render();
    }
  }
  document.addEventListener("dashboard:state", () => {
    updateScopeControls();
    // 登录失效时清空所有范围；重新登录后全局列表也需要重新读取。
    if (!canManage() || scope === "group" || itemsKey !== selectionKey()) refresh();
  });
  document.querySelectorAll("[data-plugin-scope]").forEach((button) =>
    button.addEventListener("click", () => {
      if (button.disabled) return;
      scope = button.dataset.pluginScope;
      updateScopeControls();
      refresh();
    })
  );
  $("plugin-refresh").addEventListener("click", refresh);
  window.addEventListener("load", () => {
    updateScopeControls();
    setTimeout(refresh, 250);
  });
})();
