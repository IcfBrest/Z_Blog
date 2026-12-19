"""Read-only smoke checks for a local Caddy + Umami preview, Python 3.12+."""
import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import time
from urllib.request import build_opener, ProxyHandler, Request
from urllib.error import HTTPError
from urllib.parse import urlencode

http = build_opener(ProxyHandler({}))


def request(url, *, body=None, token=None):
    headers = {"Accept": "application/json" if token or body else "*/*"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    if token:
        headers["Authorization"] = "Bearer " + token
    with http.open(Request(url, data, headers), timeout=10) as response:
        return response.read().decode("utf-8")


def check(value, message):
    if not value:
        raise SystemExit("FAIL " + message)
    print("OK", message)


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = []
        self.readable = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("name") == "sg-analytics":
            self.ids.append(values.get("data-website-id"))
        if tag == "main" and values.get("id") == "main":
            self.readable = True


def reports(base, website_id, start):
    local = Path(__file__).resolve().parents[1] / ".umami-local.json"
    creds = json.loads(local.read_text(encoding="utf-8"))
    check(creds["websiteId"] == website_id, "本机报表与主题站点 ID 一致")
    auth = json.loads(request(base + "/api/auth/login", body={
        "username": creds["username"], "password": creds["password"]}))
    api = f"{base}/api/websites/{website_id}"
    end = int(time.time() * 1000)
    period = {"startAt": start or end - 86400000, "endAt": end}

    def read(path, **extra):
        return json.loads(request(api + path + "?" + urlencode(period | extra), token=auth["token"]))

    stats = read("/stats")
    for key, minimum in (("pageviews", 2), ("visits", 2), ("visitors", 1)):
        count = stats[key]
        if isinstance(count, dict):
            count = count["value"]
        check(count >= minimum, f"{key} {count} (至少 {minimum})")
    for metric in ("path", "referrer", "device", "event"):
        rows = read("/metrics", type=metric)
        names = {row["x"] for row in rows if row["x"] and row["y"] > 0}
        if metric == "path":
            check(len(names) >= 2, "访问至少两个页面")
        elif metric == "event":
            check({"worldline-alpha", "worldline-beta"} <= names, "α 和 β 切换事件")
        else:
            check(bool(names), f"{metric} 有数据")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edge-port", type=int, default=8091)
    parser.add_argument("--umami-port", type=int, default=3000)
    parser.add_argument("--since-ms", type=int, help="开始时间，Unix 毫秒")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--disabled", action="store_true")
    mode.add_argument("--reports", action="store_true")
    args = parser.parse_args()
    edge = f"http://127.0.0.1:{args.edge_port}"
    dashboard = f"http://127.0.0.1:{args.umami_port}"
    website_id = None
    for path in ["/", "/archives", "/about"]:
        page = Page()
        page.feed(request(edge + path))
        check(page.readable, f"{path} 正文")
        if args.disabled:
            check(not page.ids, f"{path} 统计已关闭")
        else:
            website_id = website_id or next(iter(page.ids), None)
            check(website_id and page.ids == [website_id], f"{path} 单一站点 ID")
    if args.disabled:
        return
    request(dashboard + "/api/heartbeat")
    script = request(edge + "/umami/script.js")
    check("website-id" in script, "经 Caddy 获取追踪脚本")
    for path in ["/umami/login", "/umami/api/auth/login"]:
        try:
            request(edge + path)
        except HTTPError as exc:
            check(exc.code == 404, f"博客域名未代理管理路径 {path}")
        else:
            raise SystemExit(f"管理路径意外开放 {path}")
    if args.reports:
        reports(dashboard, website_id, args.since_ms)


if __name__ == "__main__":
    main()
