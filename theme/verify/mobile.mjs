// Node 22+. Run Lighthouse on three routes, or summarize existing JSON reports.
import { spawnSync } from "node:child_process";
import { readFileSync, mkdirSync, writeFileSync } from "node:fs";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

const [dir, base, article] = process.argv.slice(2);
if (!dir || (base && !article)) {
  throw new Error("node verify/mobile.mjs <报告目录> [站点地址 /archives/图文路径]");
}
const pages = { home: "/", article, archives: "/archives" };
const cli = process.env.LIGHTHOUSE_CLI || fileURLToPath(
  new URL("../.cache/m56-tools/node_modules/lighthouse/cli/index.js", import.meta.url));
const data = {};
let profile;
mkdirSync(dir, { recursive: true });
for (let run = 1; run <= 3; run++) {
  for (const [page, route] of Object.entries(pages)) {
    const file = resolve(dir, page + "-" + run + ".json");
    if (base) {
      const url = new URL(route, base);
      if (url.origin !== new URL(base).origin) throw new Error("文章必须与站点同源");
      const result = spawnSync(process.execPath, [cli, url.href, "--only-categories=performance",
        "--form-factor=mobile", "--throttling-method=simulate", "--port=49256",
        "--chrome-flags=--headless=new --no-first-run --no-default-browser-check --no-proxy-server --disable-background-networking",
        "--output=json", "--output-path=" + file, "--quiet"], { stdio: "inherit" });
      if (result.error || result.status !== 0) throw result.error || new Error("Lighthouse failed");
    }
    const r = JSON.parse(readFileSync(file, "utf8"));
    const a = r.audits;
    const cfg = r.configSettings;
    const url = new URL(r.finalUrl);
    const config = JSON.stringify([r.lighthouseVersion, cfg.throttling, cfg.screenEmulation, r.userAgent]);
    profile ??= config;
    if (profile !== config || cfg.formFactor !== "mobile" || cfg.throttlingMethod !== "simulate" ||
        cfg.disableStorageReset || r.runtimeError ||
        a["network-requests"].details.items.find(x => x.resourceType === "Document")?.statusCode !== 200 ||
        r.finalUrl !== r.requestedUrl || !Number.isFinite(r.categories.performance.score) ||
        (route && url.pathname !== new URL(route, url.origin).pathname) ||
        (page === "article" && ["/", "/archives"].includes(url.pathname))) {
      throw new Error("页面、设备或测量条件异常 " + file);
    }
    const resources = a["resource-summary"].details.items;
    const kb = type => Math.round(resources.find(x => x.resourceType === type).transferSize / 1024);
    const row = {
      score: Math.round(r.categories.performance.score * 100),
      lcpMs: Math.round(a["largest-contentful-paint"].numericValue),
      cls: +a["cumulative-layout-shift"].numericValue.toFixed(3),
      tbtMs: Math.round(a["total-blocking-time"].numericValue),
      totalKiB: kb("total"), fontsKiB: kb("font")
    };
    const assets = a["network-requests"].details.items.map(x => x.url)
      .filter(x => /\/themes\/z-blog-sg\/assets\/main-.*\.(css|js)$/.test(x))
      .map(x => new URL(x).pathname.split("/").pop()).sort();
    const item = data[page] ??= { path: new URL(r.finalUrl).pathname, assets, runs: [] };
    if (assets.length !== 2 || !assets.some(x => x.endsWith(".css")) || !assets.some(x => x.endsWith(".js")) ||
        assets.join() !== data.home.assets.join() ||
        new URL(r.finalUrl).pathname !== item.path) throw new Error("主题资源或测量路径不一致 " + file);
    item.runs.push(row);
    console.log(page, run, row.score, row.lcpMs);
  }
}
for (const item of Object.values(data)) {
  item.median = Object.fromEntries(Object.keys(item.runs[0]).map(key =>
    [key, item.runs.map(x => x[key]).sort((a, b) => a - b)[1]]));
  item.pass = item.median.score >= 85 && item.median.lcpMs < 2500;
}
writeFileSync(resolve(dir, "summary.json"), JSON.stringify({ profile: JSON.parse(profile), data }, null, 2) + "\n");
console.table(Object.fromEntries(Object.entries(data).map(([k, v]) => [k, v.median])));
if (!Object.values(data).every(x => x.pass)) process.exitCode = 1;
