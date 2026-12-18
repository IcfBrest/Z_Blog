/** 普通文章与解锁后的文章共用目录。已有的标题锚点保持不变。 */
export function addContents(content: HTMLElement): void {
  const sections = Array.from(content.querySelectorAll("h2, h3")).filter((el) => el.textContent?.trim());
  if (sections.length < 2) return;

  const contents = document.createElement("details");
  contents.className = "sg-contents";
  const summary = document.createElement("summary");
  summary.textContent = `文章目录 · ${sections.length} 节`;
  const nav = document.createElement("nav");
  nav.setAttribute("aria-label", "文章目录");
  let index = 0;
  for (const heading of sections) {
    if (!heading.id) {
      let id: string;
      do { id = `sg-section-${++index}`; } while (document.getElementById(id));
      heading.id = id;
    }
    const link = document.createElement("a");
    link.href = "#" + encodeURIComponent(heading.id);
    link.textContent = heading.textContent;
    if (heading.tagName === "H3") link.className = "sg-contents__sub";
    nav.append(link);
  }
  contents.append(summary, nav);
  content.closest(".sg-terminal__body")?.before(contents);
}

/** 兼容早期预览页直接输出的 Markdown 链接列表，保留不匹配的原文。 */
function parseLinks(text: string): HTMLUListElement | null {
  const list = document.createElement("ul");
  for (const line of text.trim().split(/\r?\n/)) {
    if (!line.trim()) continue;
    const match = /^\s*[-*+]\s+\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)(.*)$/i.exec(line);
    if (!match) return null;
    const item = document.createElement("li");
    const link = document.createElement("a");
    link.textContent = match[1];
    link.href = match[2];
    item.append(link, match[3]);
    list.append(item);
  }
  return list.childElementCount ? list : null;
}

export function initFriends(): void {
  const content = document.querySelector(".sg-friend-grid .sg-article-content");
  if (!content) return;
  for (const node of Array.from(content.childNodes)) {
    if (node.nodeType !== Node.TEXT_NODE && !(node instanceof HTMLParagraphElement && !node.childElementCount)) continue;
    const list = parseLinks(node.textContent || "");
    if (list) node.replaceWith(list);
  }
  for (const item of content.querySelectorAll(":scope > ul > li")) {
    const link = item.querySelector<HTMLAnchorElement>(":scope > a[href], :scope > p > a[href]");
    if (!link || !link.hostname || !/^https?:$/.test(link.protocol)) continue;
    item.classList.add("sg-friend");
    link.classList.add("sg-friend__link");
    const description = link.nextSibling;
    if (description instanceof Text) {
      description.data = description.data.replace(/^\s*——?\s*/, "");
    }
    const host = document.createElement("small");
    host.textContent = link.hostname;
    const label = document.createElement("span");
    label.setAttribute("aria-hidden", "true");
    label.textContent = Array.from(link.textContent?.trim() || link.hostname)[0].toUpperCase();
    link.prepend(label);
    item.append(host);
  }
}
