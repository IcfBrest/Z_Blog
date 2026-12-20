/**
 * 鼠标跟随辉光：用 CSS 变量把指针位置喂给 .sg-glow 的径向渐变。
 *
 * 只在「有精确指针 + 视口够宽 + 动效开启」时启用，触屏与窄屏直接不注册监听。
 */

const MIN_WIDTH = 768;

export function initPointerGlow(): void {
  const layer = document.querySelector<HTMLElement>(".sg-glow");
  if (!layer) return;
  if (layer.dataset.enabled === "off") return;
  const pointer = window.matchMedia(`(pointer: fine) and (min-width: ${MIN_WIDTH}px)`);
  const move = (event: PointerEvent) => {
    layer.style.setProperty("--glow-x", `${event.clientX}px`);
    layer.style.setProperty("--glow-y", `${event.clientY}px`);
    layer.dataset.active = "1";
  };
  const hide = () => {
    delete layer.dataset.active;
  };
  const sync = () => {
    if (pointer.matches && document.documentElement.dataset.motion !== "off") {
      window.addEventListener("pointermove", move, { passive: true });
    } else {
      window.removeEventListener("pointermove", move);
      hide();
    }
  };
  sync();
  pointer.addEventListener("change", sync);
  document.addEventListener("sg:motion", sync);
  document.addEventListener("mouseleave", hide);
}
