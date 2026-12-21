"""从入口外探测公开站点。单次运行，用定时任务调度，不需要 Docker 权限。"""
import argparse
import http.client
import json
import os
from pathlib import Path
import ssl
import sys
from urllib.parse import urlsplit


def request(url, context=None, payload=None):
    """不跟随重定向，既检查首跳，也避免向其他站点转发 Webhook。"""
    u = urlsplit(url)
    if not u.hostname or u.username is not None or u.fragment:
        raise ValueError("地址格式错误")
    if u.scheme == "https":
        conn = http.client.HTTPSConnection(u.hostname, u.port, context=context, timeout=8)
    elif u.scheme == "http" and (payload is None or u.hostname in {"127.0.0.1", "localhost", "::1"}):
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=8)
    else:
        raise ValueError("Webhook 须使用 HTTPS 或本机回环地址")
    path = (u.path or "/") + ("?" + u.query if u.query else "")
    try:
        headers = {"Accept": "text/html, application/json", "User-Agent": "sg-blog-monitor/1"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        conn.request("GET" if payload is None else "POST", path, body=payload, headers=headers)
        response = conn.getresponse()
        return response.status, response.getheader("Location"), response.read(2 * 1024 * 1024)
    finally:
        conn.close()


def probe(article, context=None, http_port=80):
    u = urlsplit(article)
    if (u.scheme != "https" or not u.hostname or u.username is not None or u.query or u.fragment
            or u.path in ("", "/")):
        raise ValueError("请指定 HTTPS 公开文章地址，不含查询、账号或片段")
    origin = "https://" + u.netloc
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    failures = []
    try:
        status, redirect, _ = request(f"http://{host}:{http_port}/")
        if status not in (301, 308) or redirect != origin + "/":
            failures.append("HTTP 跳转")
    except (OSError, http.client.HTTPException):
        failures.append("HTTP 跳转")
    for name, url, marker in [
        ("首页", origin + "/", b"data-home-feed"),
        ("文章", article, b'class="sg-article-content"'),
        ("评论", origin + "/artalk/api/v2/conf", None),
    ]:
        try:
            status, _, body = request(url, context)
            if status != 200:
                failures.append(name)
            elif marker is None:
                if not isinstance(json.loads(body).get("frontend_conf"), dict):
                    failures.append(name)
            elif marker not in body or b'id="main"' not in body:
                failures.append(name)
        except (OSError, http.client.HTTPException, ValueError, AttributeError):
            failures.append(name)
    return failures


def notify(state, webhook, article, failures):
    """仅在状态改变时投递。失败保留上次已确认状态，下轮重试。"""
    previous = None
    if state.exists():
        old = json.loads(state.read_text(encoding="utf8"))
        if old["article"] == article:
            previous = old["failures"]
    if previous == failures:
        return
    if failures or previous:
        event = "异常 · " + "、".join(failures) if failures else "已恢复"
        message = f"世界线观测站 {urlsplit(article).hostname} · {event}"
        status, _, _ = request(webhook, payload=json.dumps({"text": message}).encode())
        if not 200 <= status < 300:
            raise OSError("Webhook 返回非成功状态")
    state.parent.mkdir(parents=True, exist_ok=True)
    tmp = state.with_name(state.name + ".tmp")
    tmp.write_text(json.dumps({"article": article, "failures": failures}), encoding="utf8")
    tmp.replace(state)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("article", help="一篇长期公开的普通文章的 HTTPS 地址")
    parser.add_argument("--state", type=Path, help="启用状态通知，地址通过 MONITOR_WEBHOOK 注入")
    args = parser.parse_args()
    try:
        failures = probe(args.article)
    except (ValueError, OSError, http.client.HTTPException):
        sys.exit("探测配置错误")
    print("异常 · " + "、".join(failures) if failures else "站点正常", flush=True)
    if args.state:
        webhook = os.environ.get("MONITOR_WEBHOOK")
        if not webhook:
            sys.exit("启用通知时必须配置 MONITOR_WEBHOOK")
        try:
            notify(args.state, webhook, args.article, failures)
        except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
            sys.exit("通知或状态记录失败，检查 Webhook 与状态文件，下轮重试")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
