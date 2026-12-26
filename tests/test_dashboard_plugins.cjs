/* 离线运行真实插件管理脚本，验证慢请求、切群、保存和登录变化的交错。 */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// 用最小 DOM 替身记录子元素、文字与事件；设置 innerHTML 会直接抛错，确保外部内容走 textContent。
class Element {
  constructor() {
    this.children = [];
    this.events = {};
    this.dataset = {};
    this.disabled = false;
    this.textContent = "";
    this.classList = {toggle() {}};
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  addEventListener(name, handler) { this.events[name] = handler; }
  setAttribute() {}
  set innerHTML(value) { throw new Error("外部字符串必须使用 textContent"); }
}

// 把 Promise 的 resolve/reject 交给用例，人工安排请求完成顺序；不用真实网络延迟制造偶发竞态。
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}

// 在独立 VM 中执行真实插件管理脚本，替换浏览器、DOM、计时器和后台 API。
// request 仅入队，什么时候返回由用例决定；stateChanged 模拟主页面切群/重新认证事件。
function harness(source) {
  const elements = new Map([
    "plugin-list", "plugin-notice", "plugin-description", "plugin-refresh",
  ].map(id => [id, new Element()]));
  const groupButton = new Element(), globalButton = new Element();
  groupButton.dataset.pluginScope = "group";
  globalButton.dataset.pluginScope = "global";
  const documentEvents = {}, windowEvents = {};
  const state = {
    group: {group_id: "111", bot_id: "1", group_name: "群 A"},
    connected: true, unauthorized: false,
  };
  const requests = [];
  const context = {
    window: {
      dashboard: {
        context: () => state,
        request: (url, signal, options) => {
          const response = deferred();
          requests.push({url, options, response});
          return response.promise;
        },
        handleAuth: error => {
          if (!error.unauthorized) return false;
          state.unauthorized = true;
          state.connected = false;
          documentEvents["dashboard:state"]();
          return true;
        },
      },
      addEventListener: (name, handler) => { windowEvents[name] = handler; },
    },
    document: {
      getElementById: id => elements.get(id),
      querySelector: () => groupButton,
      querySelectorAll: () => [groupButton, globalButton],
      createElement: () => new Element(),
      addEventListener: (name, handler) => { documentEvents[name] = handler; },
    },
    setTimeout: () => {},
  };
  vm.runInNewContext(source, context);
  return {
    state, requests, elements, groupButton, globalButton,
    stateChanged: () => documentEvents["dashboard:state"](),
    rows: () => elements.get("plugin-list").children,
  };
}

const flush = () => new Promise(resolve => setImmediate(resolve));
const item = (name, groupEnabled = true) => ({name, enabled: true, group_enabled: groupEnabled});

async function main() {
  // 只提取独立的插件管理入口；函数和事件处理器都来自生产文件，未重写其逻辑。
  const file = process.env.DASHBOARD_FEATURES_FILE || path.join(__dirname, "../src/plugins/_message_dashboard/static/features.js");
  const fullSource = fs.readFileSync(file, "utf8");
  const start = fullSource.indexOf("/* 插件管理。");
  assert.ok(start >= 0);
  const source = fullSource.slice(start);

  // 场景一：读取 A 群途中切到 B 群。A 的迟到结果不得变成 B 的按钮，还必须补查并保存到 B。
  {
    const h = harness(source);
    h.groupButton.events.click();
    assert.equal(h.requests[0].url, "/plugins?group_id=111");
    h.state.group = {group_id: "222", bot_id: "1", group_name: "群 B"};
    h.stateChanged();
    h.requests[0].response.resolve({items: [item("旧群插件", false)]});
    await flush();
    assert.equal(h.requests.length, 2, "旧请求结束后必须补查新群");
    assert.equal(h.requests[1].url, "/plugins?group_id=222");
    assert.equal(h.rows()[0].children.length, 0, "等待新群数据时不展示旧群按钮");
    h.requests[1].response.resolve({items: [{...item("weather", false), label: "天气查询（weather）"}]});
    await flush();
    const button = h.rows()[0].children[1];
    assert.equal(h.rows()[0].children[0].children[0].textContent, "天气查询（weather）");
    assert.equal(button.textContent, "已关闭");
    const save = button.events.click();
    assert.equal(h.requests[2].url, "/plugins/groups/222");
    assert.equal(h.requests[2].options.body.enabled, true);
    assert.equal(h.requests[2].options.body.plugin_name, "weather");
    h.requests[2].response.resolve({message: "已保存"});
    await flush();
    h.requests[3].response.resolve({items: [item("weather", true)]});
    await save;
  }

  // 场景二：全局请求未结束时切到本群。旧全局响应只解锁请求，随后必须重新读取群级状态。
  {
    const h = harness(source);
    const first = h.elements.get("plugin-refresh").events.click();
    h.groupButton.events.click();
    h.requests[0].response.resolve({items: [item("旧全局插件")]});
    await first;
    assert.equal(h.requests.length, 2, "切换管理范围需要补刷");
    assert.equal(h.requests[1].url, "/plugins?group_id=111");
    h.requests[1].response.resolve({items: [item("群插件", false)]});
    await flush();
    assert.equal(h.rows()[0].children[0].children[0].textContent, "群插件");
  }

  // 场景三：A 群保存途中切到 B 群。旧回执不能覆盖 B 的提示；旧 DOM 按钮也不能再改 B。
  {
    const h = harness(source);
    h.groupButton.events.click();
    h.requests[0].response.resolve({items: [item("测试插件")]});
    await flush();
    const staleButton = h.rows()[0].children[1];
    const save = staleButton.events.click();
    assert.equal(h.requests[1].url, "/plugins/groups/111");
    h.state.group = {group_id: "222", bot_id: "1", group_name: "群 B"};
    h.stateChanged();
    h.requests[2].response.resolve({items: [item("新群插件", false)]});
    await flush();
    const notice = h.elements.get("plugin-notice").textContent;
    h.requests[1].response.resolve({message: "旧群已经保存"});
    await save;
    assert.equal(h.elements.get("plugin-notice").textContent, notice, "旧群回执不能覆盖新群提示");
    await staleButton.events.click();
    assert.equal(h.requests.length, 3, "旧页面按钮不能修改新群");
  }

  // 场景四：凭证失效时撤下列表和旧按钮；恢复认证后重新请求全局列表，不能复用旧权限数据。
  {
    const h = harness(source);
    const first = h.elements.get("plugin-refresh").events.click();
    h.requests[0].response.resolve({items: [item("全局插件")]});
    await first;
    const staleButton = h.rows()[0].children[1];
    h.state.unauthorized = true;
    h.state.connected = false;
    h.stateChanged();
    await staleButton.events.click();
    assert.equal(h.requests.length, 1);
    assert.equal(h.rows()[0].children.length, 0, "登录失效后清空全局插件按钮");
    h.state.unauthorized = false;
    h.state.connected = true;
    h.stateChanged();
    assert.equal(h.requests.length, 2, "重新登录后重读全局列表");
    h.requests[1].response.resolve({items: [item("重新读取的插件")]});
    await flush();
  }

  // 场景五：保存尚未完成时又刷新列表。重新绘制的按钮仍应禁用，直到原保存及状态刷新完成。
  {
    const h = harness(source);
    h.groupButton.events.click();
    h.requests[0].response.resolve({items: [item("测试插件")]});
    await flush();
    const save = h.rows()[0].children[1].events.click();
    h.stateChanged();
    h.requests[2].response.resolve({items: [item("测试插件")]});
    await flush();
    assert.equal(h.rows()[0].children[1].disabled, true, "保存未结束时重新绘制也不能解除按钮锁定");
    await h.rows()[0].children[1].events.click();
    assert.equal(h.requests.length, 3);
    h.requests[1].response.resolve({message: "保存完成"});
    await flush();
    h.requests[3].response.resolve({items: [item("测试插件", false)]});
    await save;
    assert.equal(h.rows()[0].children[1].disabled, false);
  }

  console.log("插件管理回归通过：切群、切范围、旧回执、登录恢复、保存中刷新与过期按钮。");
}

main().catch(error => { console.error(error); process.exitCode = 1; });
