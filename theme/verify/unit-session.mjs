import { test } from "node:test";
import assert from "node:assert/strict";
import { mailSession } from "../src/js/mail-session.mjs";

function preview() {
  const data = new Map();
  const host = { sessionStorage: {
    getItem: key => data.get(key) ?? null,
    setItem: (key, item) => data.set(key, item),
    removeItem: key => data.delete(key),
  } };
  const payload = { dataset: { salt: "salt", iv: "iv", iter: "200000" }, textContent: "body" };
  const open = (path = "/a") => mailSession(payload, path, host);
  return { data, payload, open, host };
}

test("只在同路径和相同载荷下恢复正文", () => {
  const { open, payload } = preview();
  open().save("<p>内容</p>");
  assert.equal(open("/b").read(), null);
  payload.textContent = " body\n";
  assert.equal(open().read(), "<p>内容</p>");
});

for (const part of ["salt", "iv", "iter", "cipher"]) {
  test(`同路径更新 ${part} 后丢弃旧正文`, () => {
    const { open, payload, data } = preview();
    open().save("旧内容");
    if (part === "cipher") payload.textContent += "x";
    else payload.dataset[part] += "1";
    assert.equal(open().read(), null);
    assert.equal(data.size, 0);
    open().save("新内容");
    assert.equal(open().read(), "新内容");
  });
}

test("旧版明文、坏数据和空载荷不解锁", () => {
  const { open, data, payload } = preview();
  for (const value of ["<b>旧版</b>", "{", "null", "{}"]) {
    data.set("sg-dmail:/a", value);
    assert.equal(open().read(), null);
    assert.equal(data.size, 0);
  }
  payload.textContent = "";
  open().save("不能显示");
  assert.equal(open().read(), null);
});

test("禁止访问会话存储或写满时不抛异常", () => {
  const { open, host } = preview();
  const unavailable = () => { throw new Error("disabled"); };
  host.sessionStorage.setItem = unavailable;
  open().save("内容");
  assert.equal(open().read(), null);
  Object.defineProperty(host, "sessionStorage", { get: unavailable });
  assert.equal(open().read(), null);
  open().save("内容");
});
