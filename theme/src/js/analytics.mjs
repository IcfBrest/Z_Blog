/** 保留默认同源采集路径，只有直连 Halo 的本机预览需要绕过 Caddy。 */
export function trackerUrl(value, origin) {
  const url = new URL(value?.trim() || "/umami/script.js", origin);
  if (url.pathname === "/umami/script.js" && url.origin === origin &&
      ["http://localhost:8090", "http://127.0.0.1:8090"].includes(origin)) {
    url.port = "3000";
    url.pathname = "/script.js";
  }
  return url;
}

export function initAnalytics(doc = document, win = window) {
  const config = doc.querySelector('meta[name="sg-analytics"]');
  const id = config?.dataset.websiteId?.trim();
  if (!id || doc.querySelector("script[data-sg-umami]")) return;

  let src;
  try {
    src = trackerUrl(config.content, win.location.origin);
  } catch {
    return;
  }
  if (!["http:", "https:"].includes(src.protocol)) return;

  const script = doc.createElement("script");
  script.async = true;
  script.src = src.href;
  script.dataset.sgUmami = "";
  script.dataset.websiteId = id;
  script.dataset.excludeSearch = "true";
  script.dataset.excludeHash = "true";
  // 让采集请求跟随脚本的路径前缀。自定义地址也可以部署在另一个域名。
  script.dataset.hostUrl = new URL(".", src).href.replace(/\/$/, "");

  function switched(event) {
    const value = event.detail?.worldline;
    if (value !== "alpha" && value !== "beta") return;
    // 仅上报主动切换，不把初始化或变动率随机刷新计为切换。
    try {
      Promise.resolve(win.umami?.track("worldline-" + value)).catch(() => {});
    } catch {
      // 统计脚本被拦截或请求失败时，不影响主题切换。
    }
  }
  script.addEventListener("load", () => doc.addEventListener("sg:worldline", switched), { once: true });
  doc.head.appendChild(script);
}
