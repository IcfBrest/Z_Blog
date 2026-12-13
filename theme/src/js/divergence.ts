import { easeOutValue, formatDivergence, nextDivergence, padDigits, resolveWorldline } from "./logic.mjs";

const ROLL_MS = 600;

export function initDivergence(): void {
  const meter = document.querySelector<HTMLButtonElement>(".sg-divergence");
  if (!meter) return;

  // 0% 到 2% 始终只有一位整数，复用服务端渲染的灯窗和标点。
  const cells = meter.querySelectorAll<HTMLElement>(".sg-divergence__value > span");
  const readWorldline = () => resolveWorldline(document.documentElement.getAttribute("data-worldline"));
  let worldline = readWorldline();
  let current = Number(meter.dataset[worldline]);
  let target = current;
  let frame = 0;

  const render = (value: number): void => {
    current = value;
    const units = padDigits(formatDivergence(value));
    cells.forEach((cell, i) => {
      if (cell.textContent !== units[i].value) cell.textContent = units[i].value;
    });
  };

  const syncTarget = (): void => {
    const text = formatDivergence(target);
    meter.dataset.value = text;
    meter.title = worldline === "alpha" ? "α 世界线 · 0%–1%" : "β 世界线 · 1%–2%";
    meter.setAttribute("aria-label", `随机变动率，当前世界线变动率 ${text}%`);
  };

  // 首屏脚本可能已恢复访客的世界线，覆盖了 Halo 的默认值。
  render(current);
  syncTarget();
  meter.disabled = false;
  document.addEventListener("sg:worldline", () => {
    window.cancelAnimationFrame(frame);
    worldline = readWorldline();
    target = nextDivergence(worldline, target, Math.random());
    // 立即进入新区间，避免沿用上一条世界线的动画中间值。
    render(target);
    syncTarget();
  });

  meter.addEventListener("click", () => {
    window.cancelAnimationFrame(frame);
    target = nextDivergence(worldline, target, Math.random());
    syncTarget();

    if (document.documentElement.getAttribute("data-motion") === "off") {
      render(target);
      return;
    }

    // 连点时从当前画面接着滚动，只保留最后一次点击的目标。
    const from = current;
    const start = performance.now();
    const tick = (now: number): void => {
      const progress = (now - start) / ROLL_MS;
      if (progress >= 1) {
        render(target);
        return;
      }
      render(easeOutValue(from, target, progress));
      frame = window.requestAnimationFrame(tick);
    };
    frame = window.requestAnimationFrame(tick);
  });

  document.addEventListener("sg:motion", (event) => {
    if ((event as CustomEvent<{ motion: string }>).detail?.motion === "off") {
      window.cancelAnimationFrame(frame);
      render(target);
    }
  });
}
