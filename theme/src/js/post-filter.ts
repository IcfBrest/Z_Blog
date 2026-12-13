/** 只接管首页文章区。无脚本或通过新标签页打开时，分类链接仍可独立访问。 */
export function initPostFilter(): void {
  const feed = document.querySelector<HTMLElement>("[data-home-feed]");
  if (!feed) return;

  const results = feed.querySelector<HTMLElement>("[data-post-results]");
  const status = feed.querySelector<HTMLElement>(".sg-feed-status");
  const all = feed.querySelector<HTMLButtonElement>("[data-filter-all]");
  const categories = Array.from(feed.querySelectorAll<HTMLAnchorElement>(".sg-worldline a"));
  if (!results || !status || !all || !categories.length) return;

  const original = results.cloneNode(true) as HTMLElement;
  const paginated = !!original.querySelector(".sg-pagination");
  let active: HTMLElement = all;
  let pending: AbortController | undefined;
  all.hidden = false;

  const show = (page: HTMLElement, control: HTMLElement) => {
    active.removeAttribute("aria-current");
    active = control;
    active.setAttribute("aria-current", "true");
    results.replaceChildren(...Array.from(page.children));
    results.removeAttribute("aria-busy");
    status.textContent = results.querySelector(".sg-post-item") ? "" : "暂无文章。";
  };

  const filter = async (control: HTMLElement, url?: string, paging = false) => {
    pending?.abort();
    if (!url || !paginated) {
      // 单页站点的全部文章已经在首页，直接按分类链接匹配，支持一篇文章有多个分类。
      const copy = original.cloneNode(true) as HTMLElement;
      if (url) {
        for (const post of copy.querySelectorAll(".sg-post-item")) {
          const links = post.querySelectorAll<HTMLAnchorElement>(".sg-chip--branch");
          if (!Array.from(links).some((link) => link.href === url)) post.remove();
        }
      }
      show(copy, control);
      return;
    }

    // 有分页时读取 Halo 分类页的列表和分页，避免遗漏当前首页之外的文章。
    const request = new AbortController();
    pending = request;
    results.setAttribute("aria-busy", "true");
    status.textContent = "正在载入文章…";
    try {
      const response = await fetch(url, {
        signal: request.signal,
        mode: "same-origin",
        headers: { Accept: "text/html" },
      });
      if (!response.ok) throw new Error(String(response.status));
      const html = await response.text();
      if (request.signal.aborted) return;
      const doc = new DOMParser().parseFromString(html, "text/html");
      const page = doc.querySelector<HTMLElement>("[data-post-results]");
      if (!page?.querySelector(".sg-post-list")) throw new Error("缺少分类文章列表");
      show(page, control);
      if (paging) feed.scrollIntoView({ block: "start" });
    } catch {
      if (request.signal.aborted) return;
      results.removeAttribute("aria-busy");
      status.textContent = "文章载入失败，请重新点击分类或翻页。";
    } finally {
      if (pending === request) pending = undefined;
    }
  };

  all.addEventListener("click", () => void filter(all));
  feed.addEventListener("click", (event) => {
    if (
      !(event.target instanceof Element) || event.defaultPrevented || event.button !== 0 ||
      event.ctrlKey || event.metaKey || event.shiftKey || event.altKey
    ) return;

    const link = event.target.closest<HTMLAnchorElement>("a");
    if (!link || link.target === "_blank") return;
    const paging = !!link.closest(".sg-pagination");
    if (paging && active === all) return;
    if (!paging && !link.matches(".sg-worldline a, .sg-chip--branch")) return;

    const control = paging ? active : categories.find((cat) => cat.href === link.href);
    if (!control) return;
    event.preventDefault();
    void filter(control, link.href, paging);
  });
}
