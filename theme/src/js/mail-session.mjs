/** 同路径更新或换口令后，旧正文必须失效。逐项比较载荷，避免仅比较路径或 IV。 */
export function mailSession(payload, path, host = window) {
  const key = "sg-dmail:" + path;
  const { salt, iv, iter } = payload.dataset;
  const cipher = payload.textContent?.trim();
  const version = JSON.stringify([salt, iv, iter, cipher]);

  return {
    read() {
      try {
        const raw = host.sessionStorage.getItem(key);
        if (raw === null) return null;
        const item = JSON.parse(raw);
        if (salt && iv && iter && cipher && item?.version === version && typeof item.html === "string") {
          return item.html;
        }
      } catch {
        // 隐私模式可能拒绝读取，旧版本留下的是未经 JSON 编码的正文。
      }
      try { host.sessionStorage.removeItem(key); } catch { /* 存储不可用 */ }
      return null;
    },
    save(html) {
      try {
        host.sessionStorage.setItem(key, JSON.stringify({ version, html }));
      } catch {
        // 浏览器禁用存储或容量不足时只保留当前页。
      }
    },
  };
}
