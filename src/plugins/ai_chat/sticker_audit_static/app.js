const TOKEN_KEY = "sticker-audit-token";
const list = document.getElementById("list");
const status = document.getElementById("status");
const tokenInput = document.getElementById("token");
const searchInput = document.getElementById("search");
const counts = document.getElementById("counts");
const batchBtn = document.getElementById("batch");

let items = [];
const cards = new Map();
let loadVersion = 0;
let filter = "all";
let query = "";

try {
  tokenInput.value = sessionStorage.getItem(TOKEN_KEY) || "";
} catch {
  // 浏览器不提供会话存储时仍可手工输入。
}
tokenInput.addEventListener("input", () => {
  try {
    sessionStorage.setItem(TOKEN_KEY, tokenInput.value);
  } catch {
    setStatus("浏览器未允许保存令牌，本页仍可使用。");
  }
});

function token() {
  return (tokenInput.value || "").trim();
}

function headers(json) {
  const h = { "x-sticker-audit": "1" };
  if (json) h["content-type"] = "application/json";
  const t = token();
  if (t) h.authorization = "Bearer " + t;
  return h;
}

function setStatus(text, ok) {
  status.textContent = text || "";
  status.className = ok === false ? "err" : ok ? "ok" : "";
}

function visible(item) {
  if (filter === "incomplete" && !item.incomplete) return false;
  if (filter === "disabled" && !item.disabled) return false;
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const hay = [item.name, item.caption, item.text, item.scene, (item.tags || []).join(" "), item.id]
    .join(" ")
    .toLowerCase();
  return hay.includes(q);
}

// 只在图片接近可视区时取图。离开或替换卡片时取消请求，释放浏览器持有的原图。
const previews = new Map();
const observer = typeof IntersectionObserver === "undefined" ? null : new IntersectionObserver(
  (entries) => {
    for (const entry of entries) {
      if (entry.isIntersecting && entry.target.isConnected) showImage(entry.target);
      else releaseImage(entry.target);
    }
  },
  { rootMargin: "360px" }
);

function releaseImage(img) {
  const preview = previews.get(img);
  if (!preview) return;
  previews.delete(img);
  preview.controller.abort();
  if (preview.url) URL.revokeObjectURL(preview.url);
  img.removeAttribute("src");
}

async function showImage(img) {
  if (previews.has(img)) return;
  const preview = { controller: new AbortController() };
  previews.set(img, preview);
  try {
    const response = await fetch(stickerPath(img.dataset.id) + "/image", {
      headers: headers(false), signal: preview.controller.signal,
    });
    if (!response.ok) throw new Error("图片不可用");
    const blob = await response.blob();
    if (previews.get(img) !== preview) return;
    preview.url = URL.createObjectURL(blob);
    img.src = preview.url;
  } catch {
    if (previews.get(img) === preview) releaseImage(img);
  }
}

function removeCard(id) {
  const old = cards.get(id);
  if (!old) return;
  const img = old.querySelector("img");
  if (observer) observer.unobserve(img);
  releaseImage(img);
  old.remove();
  cards.delete(id);
}

function render() {
  let shown = 0, incomplete = 0, disabled = 0;
  let position = 0;
  for (const item of items) {
    if (item.incomplete) incomplete++;
    if (item.disabled) disabled++;
    if (!visible(item)) {
      removeCard(item.id);
      continue;
    }
    shown++;
    let art = cards.get(item.id);
    if (!art) {
      art = card(item);
      cards.set(item.id, art);
      list.insertBefore(art, list.children[position] || null);
      if (item.has_image) {
        const img = art.querySelector("img");
        if (observer) observer.observe(img);
        else showImage(img);
      }
    }
    position++;
  }
  counts.textContent =
    "共 " + items.length + " · 待补标 " + incomplete + " · 禁用 " + disabled + " · 显示 " + shown;
  return incomplete;
}

function upsert(rows) {
  // 旧的刷新请求晚到时，不能把刚保存的字段覆盖掉。
  loadVersion++;
  const updates = new Map(rows.map((row) => [row.id, row]));
  items = items.map((item) => {
    if (!updates.has(item.id)) return item;
    const row = updates.get(item.id);
    updates.delete(item.id);
    removeCard(item.id);
    return row;
  });
  items.push(...updates.values());
  render();
}

function stickerPath(id) {
  return "api/stickers/" + encodeURIComponent(id);
}

async function request(path, action, body) {
  const options = { headers: headers(body !== undefined) };
  if (body !== undefined) {
    options.method = "POST";
    options.body = JSON.stringify(body);
  }
  const resp = await fetch(path, options);
  if (resp.status === 429) throw new Error("已有一批在补标，稍后再试。");
  if (!resp.ok) throw new Error(action + "失败（HTTP " + resp.status + "）");
  return resp.json();
}

async function load() {
  const version = ++loadVersion;
  setStatus("加载中…");
  try {
    const data = await request("api/stickers", "加载");
    if (version !== loadVersion) return;
    for (const id of cards.keys()) removeCard(id);
    items = data.items || [];
    const incomplete = render();
    setStatus("共 " + items.length + " 张，待补标 " + incomplete, true);
  } catch (err) {
    if (version === loadVersion) setStatus(err.message, false);
  }
}

function field(label, name, value) {
  const wrap = document.createElement("label");
  wrap.className = "field";
  const span = document.createElement("span");
  span.textContent = label;
  const input = name === "caption" || name === "scene" || name === "text"
    ? document.createElement("textarea")
    : document.createElement("input");
  input.name = name;
  input.value = value || "";
  input.rows = 2;
  wrap.append(span, input);
  return wrap;
}

function card(item) {
  const art = document.createElement("article");
  art.dataset.id = item.id;
  if (item.disabled) art.classList.add("disabled");
  if (item.incomplete) art.classList.add("incomplete");
  const head = document.createElement("div");
  head.className = "card-head";
  if (item.incomplete) {
    const badge = document.createElement("span");
    badge.className = "badge";
    badge.textContent = item.annotate_tries >= 3 ? "待补标（已停自动）" : "待补标";
    head.appendChild(badge);
  }
  art.appendChild(head);
  const img = document.createElement("img");
  img.alt = item.name || item.id;
  img.dataset.id = item.id;
  art.appendChild(img);
  art.appendChild(field("短名", "name", item.name));
  art.appendChild(field("画面", "caption", item.caption));
  art.appendChild(field("图上文字", "text", item.text));
  art.appendChild(field("场景", "scene", item.scene));
  art.appendChild(field("标签（空格分隔）", "tags", (item.tags || []).join(" ")));
  const row = document.createElement("div");
  row.className = "row";
  const save = actionButton("保存", () => post(item.id, formValues(art)));
  const toggle = actionButton(item.disabled ? "启用" : "禁用", () => post(item.id, { disabled: !item.disabled }));
  const backfill = actionButton("再标一次", () => postBackfill(item.id));
  row.append(save, toggle, backfill);
  art.appendChild(row);
  return art;
}

function formValues(art) {
  const body = {};
  for (const input of art.querySelectorAll("input, textarea")) {
    body[input.name] = input.name === "tags" ? input.value.trim().split(/\s+/).filter(Boolean) : input.value;
  }
  return body;
}

function actionButton(label, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  button.addEventListener("click", async () => {
    const buttons = button.parentNode.querySelectorAll("button");
    for (const other of buttons) other.disabled = true;
    try {
      await action();
    } catch (err) {
      setStatus(err.message, false);
    } finally {
      for (const other of buttons) other.disabled = false;
    }
  });
  return button;
}

async function post(id, body) {
  setStatus("保存中…");
  upsert([await request(stickerPath(id), "保存", body)]);
  setStatus("已保存", true);
}

async function postBackfill(id) {
  setStatus("标注中…");
  const row = await request(stickerPath(id) + "/backfill", "再标", {});
  upsert([row]);
  setStatus(row.incomplete ? "已重标，仍缺画面或文字" : "已重标", !row.incomplete);
}

async function postBatch() {
  const ids = items.filter((row) => visible(row) && row.incomplete && row.has_image)
    .slice(0, 5).map((row) => row.id);
  if (!ids.length) {
    setStatus("当前筛选没有可补标的图。", false);
    return;
  }
  batchBtn.disabled = true;
  batchBtn.textContent = "补标中…";
  setStatus("正在补标最多 5 张…");
  try {
    const data = await request("api/stickers/backfill-batch", "批量补标", { ids });
    upsert(data.items || []);
    const done = (data.items || []).length;
    const left = data.remaining || 0;
    const still = (data.items || []).filter((row) => row.incomplete).length;
    if (!done) {
      setStatus("这批没有补上。", false);
    } else if (left) {
      setStatus("已补 " + done + " 张，还剩 " + left + " 张可再点一次。", still === 0);
    } else {
      setStatus(still ? "已补 " + done + " 张，仍有缺画面或文字的。" : "已补 " + done + " 张。", still === 0);
    }
  } finally {
    batchBtn.disabled = false;
    batchBtn.textContent = "批量补标";
  }
}

document.getElementById("reload").addEventListener("click", load);
batchBtn.addEventListener("click", () => postBatch().catch((err) => setStatus(String(err), false)));
document.getElementById("filters").addEventListener("click", (event) => {
  const btn = event.target.closest("button[data-filter]");
  if (!btn) return;
  filter = btn.dataset.filter;
  for (const other of document.querySelectorAll("#filters button")) {
    other.classList.toggle("active", other === btn);
  }
  render();
});
searchInput.addEventListener("input", () => {
  query = searchInput.value || "";
  render();
});
load();
