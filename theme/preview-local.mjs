import { execFileSync } from "node:child_process";
import { existsSync, watch } from "node:fs";
import { build } from "vite";

if (!existsSync("../deploy/data/halo2/themes/z-blog-sg/theme.yaml")) {
  throw new Error("请先在本地 Halo 安装并启用 z-blog-sg 主题，详见 theme/README.md。");
}

// Vite 插件在构建时展开 partials。监听整个 src，新增页面和修改共用片段也要重新编译。
let pending = false;
let building = false;
let timer;
async function rebuild() {
  pending = true;
  if (building) return;
  building = true;
  try {
    while (pending) {
      pending = false;
      await build({ logLevel: "warn" });
      console.log("模板已更新，请刷新 http://localhost:8090/");
    }
  } finally {
    building = false;
  }
}

await rebuild();
const watcher = watch("src", { recursive: true }, () => {
  clearTimeout(timer);
  timer = setTimeout(() => rebuild().catch(console.error), 200);
});
try {
  execFileSync("docker", [
    "compose", "-f", "../deploy/docker-compose.yml", "-f", "../deploy/docker-compose.dev.yml",
    "up", "-d", "--wait", "--wait-timeout", "150", "halodb", "halo", "artalk",
  ], { stdio: "inherit" });
  console.log("本地 Halo 已就绪。正在监听 theme/src，按 Ctrl+C 停止监听，容器继续运行。");
} catch (error) {
  watcher.close();
  throw error;
}
