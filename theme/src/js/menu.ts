/** 折叠导航保留原生复选框，无脚本时也能打开。 */
export function initMenu(): void {
  const button = document.querySelector<HTMLInputElement>("#sg-nav-toggle");
  const menu = document.getElementById("sg-navigation");
  const label = button?.labels?.[0];
  if (!button || !menu || !label) return;

  const close = () => { button.checked = false; };
  document.addEventListener("click", (event) => {
    const target = event.target;
    if (!button.checked || !(target instanceof Element) || target === button || label.contains(target)) return;
    if (!menu.contains(target) || target.closest("a")) close();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && button.checked) {
      close();
      button.focus({ preventScroll: true });
    }
  });
  window.matchMedia("(max-width: 1024px)").addEventListener("change", close);
  window.addEventListener("pageshow", close);
}
