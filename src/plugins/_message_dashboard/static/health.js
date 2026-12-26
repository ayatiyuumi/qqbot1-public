/* 插件健康面板。
 * 阅读顺序：名称/原因映射 → cacheText 整理计数 → refresh 读取并渲染 → 尾部注册刷新事件。
 * loaded=实际已加载；stages=业务阶段结果；gauges=最近观测的数量/服务状态。
 * 健康数据与消息一样需要验证，服务端字符串只使用 textContent 渲染。
 */
(() => {
  "use strict";
  const dashboard = window.dashboard;
  const panel = document.getElementById("health-panel");
  const rows = document.getElementById("health-rows");
  const note = document.getElementById("health-note");
  let pending = null;
  const time = (value) => value ? new Date(value * 1000).toLocaleString("zh-CN", {hour12: false}) : "暂无记录";
  // 服务端使用稳定字段名；这里把它们翻译成页面上显示的中文。
  const labels = {
    execution: "执行",
    fetch: "抓取",
    parse: "解析",
    convert: "转 GIF",
    delivery: "投递",
    render: "渲染",
    model: "模型",
    expired: "过期丢弃",
    poll: "轮询",
    screenshot: "截图",
    download: "下载",
    pack: "打包",
    delivery_worker: "投递任务"
  };
  Object.assign(labels, {
    login: "登录",
    connection: "连接",
    subscription: "订阅请求",
    launch: "启动",
    service_start: "服务启动",
    service_probe: "服务检查",
    event: "事件处理",
    comments: "评论",
    danmaku: "弹幕",
    summary: "AI 分析",
    entry: "查询入口",
    render_comments: "评论词云",
    render_danmaku: "弹幕词云"
  });
  const skipReasons = {
    empty_samples: "没有样本",
    no_words: "没有可绘制词语",
    insufficient_samples: "样本不足",
    insufficient_content: "有效讨论内容不足",
    user_disabled: "用户选择跳过",
    hot_only: "仅查询热评",
    unsupported_combination: "没有对应 emoji 组合",
    workload_busy: "资源繁忙或请求受限"
  };
  const serviceStates = {
    starting: "正在启动",
    logging_in: "正在登录",
    connecting: "正在连接",
    loading: "模型或服务加载中",
    ready: "服务已就绪",
    connected: "已连接",
    subscribed: "已连接 · 已发送订阅请求",
    no_subscriptions: "已连接 · 没有可订阅的域",
    subscription_failed: "已连接 · 订阅请求失败",
    reconnecting: "正在重连",
    waiting_connection: "等待 OneBot 连接",
    waiting_login: "等待扫码登录",
    disconnected: "连接已断开",
    failed: "启动或运行失败",
    conflict: "端口被其他服务占用",
    unknown: "无法确认就绪状态",
    skipped: "未配置，已跳过",
    stopped: "已停止"
  };
  const unhealthyStates = new Set(["failed", "conflict", "unknown", "disconnected", "subscription_failed", "no_subscriptions"]);
  const categoryLabels = {
    ai: "AI任务",
    search: "搜源",
    memes: "图片制作",
    screenshot: "截图",
    steam: "Steam查询",
    parser: "数据抓取",
    video: "视频处理"
  };
  const cacheLabels = {
    result: "查询结果",
    detail: "视频身份",
    samples: "评论/弹幕",
    short: "短链",
    render: "词云",
    summary: "AI文字",
    image: "emoji图片",
    missing: "暂无组合"
  };
  // 缓存容量/条目是最近一次观测值；命中次数是当前机器人进程累计值，不是每次刷新新增的命中。
  // 缓存命中不能证明源站刚刚请求成功；展示时保留观测时间供判断数据新旧。
  function cacheText(gauges) {
    // entries是最近操作时的条数，hits/misses是本次启动累计次数，不是实时网络成功率。
    return Object.entries(gauges?.caches || {}).map(([key, stats]) =>
      `${cacheLabels[key] || key} ${stats.entries ?? 0} 条 · 命中 ${stats.hits ?? 0} 次 / 未命中 ${stats.misses ?? 0} 次 · 观测 ${time(stats.observed_at)}`
    ).join("\n") || "暂无缓存观测";
  }
  function statusText(stages, failures, retrying, service, errorType) {
    if (service) {
      const state = serviceStates[service] || "服务状态待确认";
      const detail = failures.map(([k, s]) => `${labels[k] || k}连续失败 ${s.consecutive_failures} 次`).join("；");
      return state + (errorType ? " · " + errorType : "") + (detail ? "；" + detail : "");
    }
    if (failures.length) {
      return failures.map(([k, s]) =>
        `${labels[k] || k}失败 ${s.consecutive_failures} 次 · ${s.error_type}`
      ).join("；");
    }
    if (retrying) return `${retrying} 个目标等待重试`;
    const skipped = stages.filter(([, s]) => s.last_outcome === "skipped")
      .map(([k, s]) => `${labels[k] || k}：${skipReasons[s.skip_reason] || "正常跳过"}`);
    if (skipped.length) return `正常跳过 · ${skipped.join("；")}`;
    if (!stages.length) return "尚无操作观测";
    const hasBusinessStage = stages.some(([k]) => !["execution", "poll", "delivery_worker"].includes(k));
    return hasBusinessStage ? "最近业务阶段成功" : "响应器/任务正常结束 · 业务结果见提示/日志";
  }

  // 桌面和手机共用同一行数据。窄屏上的短标题来自表头，不重复维护一份列顺序。
  const headings = panel.querySelectorAll("thead th");
  function healthRow(item) {
    const stages = Object.entries(item.stages || {});
    const failures = stages.filter(([, stage]) => stage.consecutive_failures > 0);
    const gauges = item.gauges || {};
    const {retrying, service_state: service} = gauges;
    const latest = time(Math.max(0, ...stages.map(([, s]) => s.last_success || 0)));
    const values = [
      item.label || item.name,
      item.loaded ? "已加载" : (item.enabled ? "未加载，请查看启动日志" : "下次启动禁用"),
      statusText(stages, failures, retrying, service, gauges.error_type),
      service ? `观测：${time(gauges.observed_at)}；成功：${latest}` : latest,
      String(gauges.pending ?? "—"),
      stages.filter(([, s]) => s.elapsed_ms !== undefined)
        .map(([k, s]) => `${labels[k] || k} ${s.elapsed_ms}ms`).join("；") || "—",
      cacheText(gauges)
    ];
    const tr = document.createElement("tr");
    tr.className = failures.length || retrying || unhealthyStates.has(service) ? "health-warning" : "";
    for (const [index, value] of values.entries()) {
      const td = document.createElement("td");
      const label = headings[index].dataset.short;
      if (label) td.dataset.label = label;
      td.textContent = value;
      tr.append(td);
    }
    return tr;
  }

  function clearHealth() {
    pending?.abort();
    pending = null;
    rows.replaceChildren();
    note.textContent = "验证后显示健康信息";
  }

  async function refresh() {
    if (!dashboard) return;
    if (dashboard.context().unauthorized) return clearHealth();
    if (pending || document.hidden) return;
    const controller = new AbortController();
    pending = controller;
    try {
      const data = await dashboard.request("/health", controller.signal);
      if (pending !== controller) return;
      if (dashboard.context().unauthorized) return clearHealth();
      const fragment = document.createDocumentFragment();
      for (const item of data.items) fragment.append(healthRow(item));
      rows.replaceChildren(fragment);
      const workload = data.workload || {};
      // 查询数量包含等待/发送，类别数量仅表示当前实际工作，两者可以不同。
      const active = Object.entries(workload.active || {}).map(([k,v]) => `${categoryLabels[k] || k} ${v}`).join(" · ");
      note.textContent = `全局状态 · 本次启动 ${time(data.started_at)} · 正在处理的耗时查询 ${workload.queries ?? 0} 个 · 当前运行的阶段：${active || "0"}。查询数包含等待共享结果和发送回复的阶段；缓存条数为最近观测，命中次数按本次启动累计。暂无观测不代表故障。`;
    } catch (error) {
      if (pending !== controller) return;
      rows.replaceChildren();
      note.textContent = error.unauthorized ? "验证后显示健康信息" : "健康信息暂不可用，请稍后刷新。";
      if (error.unauthorized) dashboard.handleAuth(error);
    } finally {
      if (pending === controller) pending = null;
    }
  }
  document.addEventListener("dashboard:reset", clearHealth);
  // 展开先刷新一次；随后定时器只在展开时调用 refresh，函数内部还会检查页面可见性。
  panel.addEventListener("toggle", () => {
    if (panel.open) refresh();
  });
  document.getElementById("health-refresh").addEventListener("click", refresh);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && panel.open) refresh();
  });
  setInterval(() => {
    if (panel.open) refresh();
    else if (dashboard.context().unauthorized) clearHealth();
  }, 10000);
})();
