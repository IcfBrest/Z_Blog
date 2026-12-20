"""Check the public first-release site without admin credentials or writes."""
import argparse
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup
import requests


PLAN = json.loads((Path(__file__).resolve().parents[2] / "content/launch.json").read_text(encoding="utf8"))
POST = PLAN["article"]
PATH = "/archives/" + POST["slug"]
TAG = "/tags/" + PLAN["tag"]["slug"]
CATEGORIES = {"/categories/" + slug: name for slug, name in PLAN["categories"].items()}
NAV = ["/", "/archives", "/categories", "/tags", *("/" + slug for slug in PLAN["pages"])]
SAMPLE = re.compile(r"Hello Halo|探针正文|示例站点|默认分类|example\.com|/archives/(tech|life|thought|sealed)-1\b")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def soup(content):
    return BeautifulSoup(content, "html.parser")


def field(doc, selector, attr="content"):
    nodes = doc.select(selector)
    require(len(nodes) == 1 and nodes[0].get(attr, "").strip(), f"{selector} 缺失、为空或重复")
    return nodes[0][attr].strip()


def check(origin):
    parts = urlsplit(origin)
    require(parts.scheme in ("http", "https") and parts.hostname and not parts.username
            and not parts.password and not parts.path and not parts.query and not parts.fragment,
            "请输入站点根地址")
    local = parts.hostname in ("localhost", "127.0.0.1", "::1")
    require(local or parts.scheme == "https", "正式验收必须使用 HTTPS")
    session = requests.Session()
    if local:
        session.trust_env = False

    def absolute(path):
        url = urljoin(origin + "/", path)
        require(url.startswith(origin + "/"), "发现非本站地址 " + url)
        return url

    def fetch(path, accept="text/html", status=200, payload=None):
        url = absolute(path)
        response = session.request("POST" if payload else "GET", url, json=payload,
                                   headers={"Accept": accept}, allow_redirects=False, timeout=15)
        require(response.status_code == status, f"{path} 返回 HTTP {response.status_code}，预期 {status}")
        return response

    images = set()

    def image(url):
        absolute(url)
        for _ in range(4):
            if url in images:
                return
            response = session.get(url, timeout=15, allow_redirects=False)
            if response.is_redirect:
                url = absolute(urljoin(url, response.headers["Location"]))
                continue
            require(response.status_code == 200 and response.headers.get("Content-Type", "").startswith("image/")
                    and len(response.content) > 0, "图片不可用 " + url)
            images.add(url)
            return
        raise ValueError("图片重定向过多 " + url)

    pages = {}
    expected = {**CATEGORIES, PATH: POST["title"], TAG: PLAN["tag"]["name"], "/": PLAN["site"],
                "/archives": "归档", "/categories": "分类", "/tags": "标签",
                **{"/" + slug: p["title"] for slug, p in PLAN["pages"].items()}}
    for path in dict.fromkeys([*NAV, *expected]):
        response = fetch(path + "?utm_source=launch-check")
        doc = pages[path] = soup(response.content.decode("utf8"))
        require(not SAMPLE.search(str(doc.select_one("main"))) and not SAMPLE.search(str(doc.select_one(".sg-nav"))),
                path + " 仍含预览示例内容")
        require(doc.title and PLAN["site"] in doc.title.get_text(), path + " 站点标题不符")
        require(not re.search(r"noindex|\bnone\b", response.headers.get("X-Robots-Tag", "") +
                              str(doc.select('meta[name="robots"]')), re.I), path + " 禁止索引")
        require(field(doc, 'link[rel="canonical"]', "href") == field(doc, 'meta[property="og:url"]')
                == origin + path, path + " 规范链接或 og:url 不符")
        title = field(doc, 'meta[property="og:title"]')
        require(title == field(doc, 'meta[name="twitter:title"]') == expected[path], path + " 分享标题不符")
        require(field(doc, 'meta[property="og:type"]') == ("article" if path == PATH else "website"),
                path + " 页面类型不符")
        desc = field(doc, 'meta[property="og:description"]')
        require(desc == field(doc, 'meta[name="twitter:description"]') == field(doc, 'meta[name="description"]'),
                path + " 摘要不一致")
        if path == PATH:
            require(desc == POST["excerpt"], "首篇摘要不符")
        elif path == "/":
            require(desc == PLAN["description"], "站点简介不符")
        elif path[1:] in PLAN["pages"]:
            require(desc == PLAN["pages"][path[1:]]["excerpt"], path + " 页面摘要不符")
        url = field(doc, 'meta[property="og:image"]')
        if path == PATH:
            require(url == absolute(POST["cover"]), "首篇没有使用预期的分享封面")
        require(url == field(doc, 'meta[name="twitter:image"]') and url.startswith(origin + "/")
                and field(doc, 'meta[name="twitter:card"]') == "summary_large_image", path + " 分享图配置错误")
        image(url)
        require(absolute(field(doc, 'head link[type="application/rss+xml"]', "href")) == origin + "/rss.xml",
                path + " 订阅地址不符")
        print("OK", path, title)

    home = pages["/"]
    nav = [a["href"] for a in home.select(".sg-nav a[href]")]
    require(set(nav) == set(NAV) and len(nav) == len(NAV), "主菜单缺失、重复或仍有额外示例项")
    require(set(CATEGORIES) == {a["href"] for a in home.select(".sg-worldline a[href]")}, "首页分类与首发计划不符")
    require({"/rss.xml", "/sitemap.xml"} <= {a["href"] for a in home.select("footer a[href]")}, "页脚缺订阅入口")
    require("非官方粉丝作品" in home.footer.get_text() and "MAGES./Nitroplus" in home.footer.get_text(), "缺粉丝作品声明")
    require(all(word in pages["/about"].main.get_text() for word in ("Artalk", "Umami", "RINE")), "关于页缺数据使用说明")
    for path in ("/", "/archives", "/categories/" + POST["category"], TAG):
        require(pages[path].select_one(f'main a[href="{PATH}"]'), path + " 找不到首篇")
    article = pages[PATH]
    body = article.select_one(".sg-article-content")
    require(body and POST["search"] in body.get_text() and body.select_one("pre code"), "首篇缺正文或代码")
    require(body.select("img"), "首篇没有配图")
    for tag in body.select("img"):
        require(tag.get("alt"), "缺图片说明")
        image(absolute(tag["src"]))
    for link in body.select("a[href]"):
        url = absolute(link["href"])
        if urlsplit(url).path not in pages:
            fetch(url, "*/*")
    hits = fetch("/apis/api.halo.run/v1alpha1/indices/-/search", "application/json",
                 payload={"keyword": POST["search"], "limit": 20}).json()["hits"]
    require(any(x["permalink"] in (PATH, origin + PATH) and x["title"] == POST["title"] for x in hits),
            "全文搜索未命中首篇")
    for path in (PATH, "/about", "/friends"):
        mount = pages[path].select_one("#sg-comments")
        require(mount and mount.get("data-site") == PLAN["site"], path + " 未绑定正确的评论站点")
        url = absolute(mount["data-server"].rstrip("/") + "/api/v2/comments")
        r = session.get(url, params={"site_name": PLAN["site"], "page_key": path},
                        allow_redirects=False, timeout=15)
        require(r.status_code == 200 and r.json()["count"] == 0, path + " 评论不可用或含已有留言，请人工确认")
    print("OK 导航、分类、声明、首篇入口、正文链接、配图、搜索和评论")

    def xml(path):
        raw = fetch(path, "application/xml, text/xml, application/rss+xml").content
        require(b"<!DOCTYPE" not in raw.upper(), path + " 不应包含 DTD")
        return ET.fromstring(raw)

    feed = xml("/rss.xml")
    require(feed.tag == "rss" and feed.findtext("channel/title") == PLAN["site"]
            and (feed.findtext("channel/link") or "").rstrip("/") == origin, "RSS 站点信息不符")
    items = feed.findall("channel/item")
    for item in items:
        require((item.findtext("link") or "").startswith(origin + "/") and
                not SAMPLE.search(ET.tostring(item, encoding="unicode")), "RSS 残留示例或错误域名")
    item = next((x for x in items if x.findtext("link") == origin + PATH), None)
    require(item is not None and item.findtext("title") == POST["title"], "RSS 未收录首篇")
    summary = soup(item.findtext("description") or "").get_text()
    require(POST["excerpt"] in summary or POST["search"] in summary, "RSS 缺少首篇摘要或正文")
    require(item.find("enclosure") is not None, "RSS 缺少封面")
    image(item.find("enclosure").attrib["url"])

    sitemap = xml("/sitemap.xml")
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    require(sitemap.tag == ns + "urlset", "预期单份 Halo urlset")
    locations = [node.text for node in sitemap.findall(f"{ns}url/{ns}loc")]
    require(len(locations) == len(set(locations)), "站点地图含重复地址")
    require({origin + path for path in pages} <= set(locations), "站点地图缺少内容页")
    robots = fetch("/robots.txt", "text/plain").content.decode("utf8")
    rules = RobotFileParser()
    rules.parse(robots.splitlines())
    require(rules.site_maps() == [origin + "/sitemap.xml"], "robots 未声明正确的站点地图")
    for url in locations:
        require(url.startswith(origin + "/") and not SAMPLE.search(url) and not urlsplit(url).query
                and not urlsplit(url).fragment and rules.can_fetch("*", url), "抓取地址异常 " + url)
        if urlsplit(url).path not in pages:
            fetch(url)
    missing = soup(fetch("/__sg_missing_launch_page__", status=404).content)
    require("noindex" in field(missing, 'meta[name="robots"]') and not missing.select('link[rel="canonical"]'),
            "404 页面索引策略错误")
    print(f"OK RSS {len(items)} 篇，站点地图 {len(locations)} 项，图片 {len(images)} 项，robots 与 404")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="世界线观测站首发前公开内容核验")
    parser.add_argument("origin", help="与 Halo 对外 URL 一致的站点根地址")
    try:
        check(parser.parse_args().origin.rstrip("/"))
    except (ValueError, KeyError, ET.ParseError, requests.RequestException) as error:
        raise SystemExit(f"验收失败 · {error}") from error
