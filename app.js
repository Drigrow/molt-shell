const $ = (s) => document.querySelector(s);
const admin = location.pathname === "/";
const form = $("form"),
  input = $("input"),
  out = $("output");
let version = -1,
  busy = false,
  loading = null;
const day = new Intl.DateTimeFormat("zh-CN", {
  month: "long",
  day: "numeric",
  weekday: "long",
});
$("#date").textContent = day.format(new Date());
for (let i = 0; i < 66; i++) {
  const e = document.createElementNS("http://www.w3.org/2000/svg", "ellipse");
  const t = i / 65;
  for (const [key, value] of Object.entries({
    cx: 190 + 78 * t,
    cy: 100,
    rx: 155 - 134 * t,
    ry: 62 - 43 * t,
    transform: "rotate(" + (-17 + 200 * t) + " " + (190 + 78 * t) + " 100)",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": 0.85,
  })) {
    e.setAttribute(key, value);
  }
  $("#whorl").append(e);
}
function add(parent, tag, text, cls = "") {
  const el = document.createElement(tag);
  el.className = cls;
  el.textContent = text;
  parent.append(el);
  return el;
}
function render(s) {
  const t = s.theme,
    css = document.documentElement.style;
  document.title = $("#brand").textContent = t.name;
  for (const key of ["bg", "ink", "accent", "panel"])
    css.setProperty("--" + key, t[key]);
  for (const key of ["size", "gap", "radius"])
    css.setProperty("--" + key, t[key] + "px");
  css.setProperty(
    "--font",
    { sans: "system-ui", serif: "Georgia,serif", mono: "monospace" }[t.font],
  );
  css.setProperty("--cols", t.layout === "list" ? 1 : t.columns);
  if (admin) {
    for (const key of ["text", "bar"]) css.setProperty("--" + key, t[key]);
    for (const key of ["barSize", "barRadius", "width"])
      css.setProperty("--" + key, t[key] + "px");
    for (const key of ["x", "y"]) css.setProperty("--" + key, t[key] + "%");
    css.setProperty("--topSpace", t.y === 0 ? "84px" : "0px");
    // Inset at the edges even when the agent requests 0% or 100%.
    form.style.marginLeft = (1 - t.x / 50) * 14 + "px";
    form.style.marginTop = (1 - t.y / 50) * 14 + "px";
    form.classList.toggle("high", t.y < 50);
    form.hidden = false;
    input.placeholder = t.hint;
    $("#mode").textContent = s.mode + "模式";
  }
  const posts = $("#posts"),
    tasks = $("#tasks");
  posts.replaceChildren();
  tasks.replaceChildren();
  $("#summary").textContent = admin
    ? s.posts.length +
      " 条内容  /  " +
      s.jobs.filter((j) => j.active).length +
      " 个任务运行中"
    : s.posts.length + " 条公开内容";
  if (!s.posts.length) {
    const examples = admin
      ? [
          ["01   /   外观", "让输入框挪个位置", "输入框移到右上角，宽 420"],
          [
            "02   /   内容",
            "写下第一条动态",
            "发布 你好，世界|这是我的第一条动态。",
          ],
          ["03   /   任务", "跟踪一个网页", "监测 示例 https://example.org 30"],
          [
            "04   /   快捷键",
            "随时唤起 molt",
            "按 ⌘ K 或 Ctrl K 聚焦，输入「恢复默认界面」复位。",
          ],
        ]
      : [["molt", "暂无公开内容", ""]];
    for (const [label, title, body] of examples) {
      const card = add(posts, "article", "");
      add(card, "small", label, "meta");
      add(card, "h2", title);
      add(card, "p", body);
    }
  }
  // Only show a targeting reference where a name could be ambiguous.
  const counts = new Map();
  if (admin) {
    for (const item of [...s.posts, ...s.jobs]) {
      const name = item.title ?? item.name;
      counts.set(name, (counts.get(name) || 0) + 1);
    }
  }
  function ref(name, id) {
    return counts.get(name) > 1 ? "  #" + id : "";
  }
  for (const p of s.posts.sort((a, b) => Number(b.pinned) - Number(a.pinned))) {
    const card = add(posts, "article", "");
    const meta = add(card, "div", "", "meta");
    add(
      meta,
      "span",
      (p.pinned ? "置顶 · " : "") +
        (p.published ? "公开" : "草稿") +
        ref(p.title, p.id),
    );
    add(meta, "time", new Date(p.stamp * 1000).toLocaleString("zh-CN"));
    add(card, "h2", p.title);
    add(card, "p", p.body);
  }
  if (s.jobs.length) add(tasks, "h2", "本地任务");
  for (const j of s.jobs) {
    const row = add(tasks, "div", "", "job");
    add(row, "b", j.name + ref(j.name, j.id));
    add(
      row,
      "small",
      [
        j.kind,
        typeof j.schedule === "number" ? j.schedule + " min" : j.schedule,
        j.active || j.status === "Cron 无效，已暂停" ? j.status : "暂停",
        j.last ? new Date(j.last * 1000).toLocaleString("zh-CN") : "",
      ].join("  /  "),
    );
  }
}
async function sync(force = false) {
  if (loading && !force) return;
  // A command needs a fresh read even if a pre-command poll is still pending.
  loading?.abort();
  const request = new AbortController();
  loading = request;
  const timeout = setTimeout(() => request.abort(), 10000);
  try {
    const res = await fetch(admin ? "/state" : "/feed", {
      signal: request.signal,
    });
    if (!res.ok) throw Error();
    const data = await res.json();
    if (request !== loading) return;
    if (data.rev !== version) {
      render(data);
      version = data.rev;
    }
    $("#live").textContent = "已连接";
  } catch {
    if (request === loading) $("#live").textContent = "重连中";
  } finally {
    clearTimeout(timeout);
    if (request === loading) loading = null;
  }
}
function say(text) {
  out.textContent = text;
  out.hidden = false;
}
form.onsubmit = async (e) => {
  e.preventDefault();
  if (!admin || busy || !input.value.trim()) return;
  busy = true;
  input.readOnly = true;
  say("正在处理…");
  try {
    const res = await fetch("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Molt": "1" },
      body: JSON.stringify({ command: input.value }),
    });
    const { reply } = await res.json();
    if (!reply.startsWith("未完成")) input.value = "";
    await sync(true);
    say(reply);
  } catch {
    say("连接中断，请检查结果。");
  } finally {
    input.readOnly = false;
    busy = false;
    input.focus();
  }
};
input.oninput = () => {
  if (!out.textContent.includes("两分钟内输入「确认 ")) out.hidden = true;
};
document.onkeydown = (e) => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k" && admin) {
    e.preventDefault();
    input.focus();
  }
  if (e.key === "Escape") {
    out.hidden = true;
    input.blur();
  }
};
sync();
setInterval(sync, 5000);
