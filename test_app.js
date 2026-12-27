// Run the actual client with a tiny DOM and controlled, out-of-order responses.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require.resolve("./app.js"), "utf8");
const response = (data) => ({ ok: true, json: async () => data });
const state = (rev, y = 97) => ({
  rev,
  theme: { name: "molt", x: 50, y, width: 420, font: "sans", columns: 2 },
  posts: [],
  jobs: [],
});

async function mount(fetch, pathname = "/", search = "") {
  const nodes = {};
  const style = {
    setProperty(k, v) {
      this[k] = v;
    },
  };
  function element() {
    return {
      hidden: true,
      children: [],
      style: {},
      classList: { toggle() {} },
      setAttribute() {},
      focus() {},
      blur() {},
      append(child) {
        this.children.push(child);
      },
      replaceChildren() {
        this.children = [];
      },
    };
  }
  let poll;
  const document = {
    documentElement: { style },
    querySelector: (key) => (nodes[key] ??= element()),
    createElement: element,
    createElementNS: element,
  };
  vm.runInNewContext(source, {
    document,
    fetch,
    location: { pathname, search },
    navigator: { language: "zh-CN" },
    URLSearchParams,
    AbortController,
    setTimeout,
    clearTimeout,
    setInterval: (fn) => (poll = fn),
  });
  await new Promise(setImmediate);
  async function submit(command) {
    nodes.textarea.value = command;
    await nodes.form.onsubmit({ preventDefault() {} });
  }
  return { nodes, style, submit, poll, document };
}

test("an old poll cannot mask the Agent's new layout", async () => {
  let resolveOld;
  const slow = new Promise((resolve) => (resolveOld = resolve));
  const replies = [response(state(0)), slow, response(state(1, 0))];
  const { nodes, style, submit, poll } = await mount((path, options) => {
    if (path === "/ask") {
      assert.equal(JSON.parse(options.body).command, "顶部居中");
      return response({ reply: "完成" });
    }
    assert.equal(path, "/state");
    return replies.shift();
  });
  const pending = poll();
  await submit("顶部居中");
  assert.equal(style["--y"], "0%");
  assert.equal(style["--topSpace"], "84px");
  resolveOld(response(state(0)));
  await pending;
  assert.equal(style["--y"], "0%");
  assert.equal(nodes.output.textContent, "完成");
  assert.equal(nodes.textarea.readOnly, false);
});

test("ambiguous records show references and a rejected command stays editable", async () => {
  const data = state(1);
  data.posts.push({ id: "a1", title: "日报", body: "正文", stamp: 10 });
  data.jobs.push({ id: "b2", name: "日报", schedule: 5, active: true });
  const { nodes, submit } = await mount((path) =>
    response(path === "/ask" ? { reply: "未完成 · 同名" } : data),
  );
  const text = (el) => el.textContent + el.children.map(text).join("");
  assert.match(text(nodes["#posts"]), /#a1/);
  assert.match(text(nodes["#tasks"]), /#b2/);
  await submit("删除 日报");
  assert.equal(nodes.textarea.value, "删除 日报");
  assert.equal(nodes.textarea.readOnly, false);
});

test("keep the code visible while typing a confirmation, allow Escape", async () => {
  const reply = "删除任务。两分钟内输入「确认 abc123」执行整组操作";
  const { submit, nodes, document } = await mount((path) =>
    response(path === "/ask" ? { reply } : state(0)),
  );
  await submit("删除任务 示例");
  nodes.textarea.value = "确认 ";
  nodes.textarea.oninput();
  assert.equal(nodes.output.hidden, false);
  assert.equal(nodes.output.textContent, reply);
  document.onkeydown({ key: "Escape" });
  assert.equal(nodes.output.hidden, true);
});

test("public board fetches only the feed and never displays the composer", async () => {
  const paths = [];
  const { nodes, style } = await mount((path) => {
    paths.push(path);
    return response({
      ...state(1),
      theme: { name: "公开", font: "sans" },
      posts: [{ id: "a1", title: "日志", body: "正文", stamp: 10, published: true }],
    });
  }, "/board");
  assert.deepEqual(paths, ["/feed"]);
  assert.equal(nodes.form.hidden, true);
  assert.equal(nodes["#brand"].textContent, "公开");
  const card = nodes["#posts"].children[0].children;
  assert.equal(card[0].children[0].textContent, "公开");
  assert.equal(card[2].textContent, "正文");
  assert.equal(style["--width"], undefined);
});

test("English override localizes the composer without translating posts", async () => {
  const data = state(1);
  data.theme.hint = "告诉我，想改什么？";
  data.posts.push({ title: "原文", body: "正文", stamp: 1 });
  const { nodes, document } = await mount(() => response(data), "/", "?lang=en");
  assert.equal(document.documentElement.lang, "en");
  assert.equal(nodes["#heading"].textContent, "Feed");
  assert.match(nodes.textarea.placeholder, /change/);
  assert.equal(nodes["#posts"].children[0].children[2].textContent, "正文");
});

test("model changes and configuration recovery update the bar without a site edit", async () => {
  const local = { ...state(1), mode: "本地", model: "local" };
  const data = [
    { ...local, mode: "模型", model: "demo:a" },
    { ...local, mode: "模型", model: "demo:b" },
    { ...local, modelError: "Check providers.json" },
    local,
  ];
  const { nodes, poll } = await mount(() => response(data.shift()));
  const mode = nodes["#mode"];
  assert.equal(mode.title, "demo:a");
  await poll();
  assert.equal(mode.title, "demo:b");
  await poll();
  assert.match(mode.textContent, /配置异常/);
  assert.match(mode.title, /providers\.json/);
  assert.equal(nodes.form.hidden, false);
  await poll();
  assert.equal(mode.textContent, "本地模式");
  assert.equal(mode.title, "local");
});

test("Shift+Enter and IME composition keep the multiline draft intact", async () => {
  const { nodes } = await mount(() => response(state(0)));
  const area = nodes.textarea;
  let submits = 0;
  nodes.form.requestSubmit = () => submits++;
  for (const skip of [{ shiftKey: true }, { isComposing: true }, { keyCode: 229 }]) {
    area.onkeydown({ key: "Enter", ...skip, preventDefault: assert.fail });
  }
  assert.equal(submits, 0);
  area.value = "draft Flight|One\n\nTwo";
  area.scrollHeight = 86;
  area.oninput();
  assert.equal(area.style.height, "86px");
  let prevented = false;
  area.onkeydown({ key: "Enter", preventDefault() { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(submits, 1);
});

test("only this tab carries @ across edits of the same revision", async () => {
  const sent = [];
  let rev = 0;
  const { nodes, submit, poll } = await mount((path, options) => {
    if (path === "/ask") {
      sent.push(JSON.parse(options.body));
      if (rev === 3) return response({ reply: "Expired", error: true });
      return response({ reply: "Done", focus: { id: "one", rev: ++rev } });
    }
    const data = state(rev);
    data.posts.push({ id: "one", title: "Flight", body: "Text", stamp: 1 });
    return response(data);
  });
  const label = () => nodes["#posts"].children[0].children[0].children[0].textContent;
  await submit("draft Flight|One\n\nTwo");
  assert.equal(sent[0].command, "draft Flight|One\n\nTwo");
  assert.equal(sent[0].focus, null);
  assert.match(label(), /@ +#one/);
  assert.equal(nodes.textarea.style.height, "auto");
  await submit("revise @|2|Shorten");
  assert.deepEqual(sent[1].focus, { id: "one", rev: 1 });
  rev = 3;
  await poll();
  assert.doesNotMatch(label(), /@/);
  await submit("publish @");
  assert.equal(sent[2].focus, null);
  assert.equal(nodes.textarea.value, "publish @");
});
