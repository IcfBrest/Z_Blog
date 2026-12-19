import test from "node:test";
import assert from "node:assert/strict";
import { initAnalytics, trackerUrl } from "../src/js/analytics.mjs";

function fixture(id = "site-id", content = "", origin = "https://example.org") {
  const doc = new EventTarget();
  const scripts = [];
  const events = [];
  const win = { location: { origin }, umami: { track: (...args) => events.push(args) } };
  const config = id === null ? null : { dataset: { websiteId: id }, content };
  doc.head = { appendChild: script => scripts.push(script) };
  doc.querySelector = selector => selector.startsWith("meta") ? config : scripts[0];
  doc.createElement = () => Object.assign(new EventTarget(), { dataset: {} });
  const change = worldline => doc.dispatchEvent(Object.assign(new Event("sg:worldline"), {
    detail: { worldline, unrelated: "never send" },
  }));
  initAnalytics(doc, win);
  return { doc, win, scripts, events, change };
}

test("未启用、空白或无效 URL 均不加载", () => {
  for (const id of [null, "", "  "]) assert.equal(fixture(id).scripts.length, 0);
  for (const src of ["https://[", "data:text/plain,hello"]) {
    assert.equal(fixture("id", src).scripts.length, 0);
  }
});

test("默认路径同源，直连 Halo 仅对本机走 3000", () => {
  for (const origin of ["https://example.org", "http://localhost:8091", "http://example.org:8090"]) {
    assert.equal(trackerUrl("", origin).href, origin + "/umami/script.js");
  }
  for (const host of ["localhost", "127.0.0.1"]) {
    assert.equal(trackerUrl("/umami/script.js", "http://" + host + ":8090").href,
      "http://" + host + ":3000/script.js");
  }
});

test("脚本异步且不重复加载，排除查询参数和锚点", () => {
  const { doc, win, scripts } = fixture();
  initAnalytics(doc, win);
  assert.equal(scripts.length, 1);
  assert.ok(scripts[0].async);
  assert.deepEqual(scripts[0].dataset, { sgUmami: "", websiteId: "site-id",
    excludeSearch: "true", excludeHash: "true", hostUrl: "https://example.org/umami" });
});

test("自定义脚本保留其所在目录", () => {
  const { scripts } = fixture("id", "https://stats.example.org/foo/script.js", "http://localhost:8090");
  assert.equal(scripts[0].dataset.hostUrl, "https://stats.example.org/foo");
});

test("切换只发送两个允许的事件，初始化与随机刷新不上报", () => {
  const { doc, scripts, events, change } = fixture();
  change("alpha");
  scripts[0].dispatchEvent(new Event("load"));
  change("invalid");
  doc.dispatchEvent(new Event("click"));
  assert.deepEqual(events, []);
  change("alpha");
  change("beta");
  assert.deepEqual(events, [["worldline-alpha"], ["worldline-beta"]]);
});

test("上报失败不打断世界线切换", () => {
  const { win, scripts, change } = fixture();
  scripts[0].dispatchEvent(new Event("load"));
  for (const track of [() => { throw new Error(); }, () => Promise.reject(new Error())]) {
    win.umami = { track };
    assert.doesNotThrow(() => change("alpha"));
  }
});
