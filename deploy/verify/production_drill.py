"""只用本机回环端口、独立卷和临时内部 CA 演练生产入口，须先构建主题。"""
import argparse
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor
import production

ROOT = production.DEPLOY.parent


def require(ok, label):
    if not ok:
        raise RuntimeError(label)
    print("OK", label, flush=True)


class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.events.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["text"])
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_):
        pass


def prepare(work, project, port, *, package=None, bind_data=False):
    deploy = work / "deploy"
    (deploy / "caddy").mkdir(parents=True)
    version = re.search(r"^  version: *(.+)$", (ROOT / "theme/theme.yaml").read_text(encoding="utf8"), re.M)[1]
    for file in ("theme/public/assets/worldlines.png", "theme/verify/preview-test.sh"):
        (work / file).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / file, work / file)
    package = package or ROOT / f"theme/dist/z-blog-sg-{version}.zip"
    (work / "theme/dist").mkdir()
    shutil.copyfile(package, work / "theme/dist" / package.name)
    with zipfile.ZipFile(package) as archive:
        (work / "theme/theme.yaml").write_bytes(archive.read("theme.yaml"))

    # 沿用服务、依赖图和健康检查。用项目私有卷代替宿主数据目录。
    def read(file):
        return (production.DEPLOY / file).read_text(encoding="utf8")

    base = read("docker-compose.yml").replace("name: sg-blog", "name: " + project)
    if not bind_data:
        base = base.replace("./data/halo2:", "drill_halo:").replace("./data/artalk:", "drill_artalk:")
        base += "\n  drill_halo:\n  drill_artalk:\n"
    prod = read("docker-compose.prod.yml")
    prod = prod.replace('"80:80"', f'"127.0.0.1:{port}:80"')
    prod = prod.replace('"443:443"', f'"127.0.0.1:{port+1}:{port+1}"').replace('      - "443:443/udp"', "")
    prod = prod.replace("./data/caddy/data:", "drill_tls:").replace("./data/caddy/config:", "drill_config:")
    prod += "\nvolumes:\n  drill_tls:\n  drill_config:\n"
    for path, content in [("docker-compose.yml", base), ("docker-compose.prod.yml", prod)]:
        (deploy / path).write_text(content.replace("restart: unless-stopped", 'restart: "no"'), encoding="utf8")
    # Caddy 自动生成重定向。只信任该次生成的 CA，不修改系统信任库。
    shutil.copyfile(production.DEPLOY / "caddy/Caddyfile", deploy / "caddy/Caddyfile")
    origin = f"https://localhost:{port+1}"
    (deploy / ".env").write_text(
        f"DOMAIN=localhost:{port+1}\nHALO_EXTERNAL_URL={origin}\nHALO_PORT={port+2}\nARTALK_SERVER_PORT={port+3}\n"
        f"HALODB_VOLUME={project}-db\nPOSTGRES_PASSWORD={secrets.token_hex(32)}\n", encoding="ascii")
    return origin


def isolate(project):
    # 不继承用户的编排覆盖、数据库、外部备份或通知渠道。
    for key in list(os.environ):
        if key.startswith(("COMPOSE_", "HALO", "ARTALK_", "CADDY_", "POSTGRES_", "UMAMI_",
                           "BACKUP_", "COS_")) or key == "DOMAIN":
            del os.environ[key]
    os.environ.update(COMPOSE_PROJECT_NAME=project, NO_PROXY="localhost,127.0.0.1", no_proxy="localhost,127.0.0.1")


def drill(work, bash, port, receiver):
    project = "sg-drill-" + secrets.token_hex(6)
    origin = prepare(work, project, port)
    article = origin + "/archives/tech-1"
    env = work / "deploy/.env"
    command = ["docker", "compose", "-p", project, "--env-file", str(env),
               "-f", str(work / "deploy/docker-compose.yml"), "-f", str(work / "deploy/docker-compose.prod.yml")]
    isolate(project)
    cfg = production.render(command)
    require(cfg["name"] == project and all(v["name"].startswith(project + "-") or
            v["name"].startswith(project + "_") for v in cfg["volumes"].values()), "临时项目和全部卷独立")
    require(all(p.get("host_ip") == "127.0.0.1" for svc in cfg["services"].values()
                for p in svc.get("ports", [])), "仅绑定回环端口")
    require(list(cfg["services"]["caddy"]["depends_on"]) == ["halo"], "入口不等待评论或统计")

    def dc(*args):
        return subprocess.check_output([*command, *args], timeout=260).decode().strip()

    def sample(expected):
        failures = monitor.probe(article, context, port)
        require(failures == expected, f"探测结果 {failures}，预期 {expected}")
        monitor.notify(work / "state.json", f"http://127.0.0.1:{receiver.server_port}/", article, failures)

    try:
        production.start(command, False, True)
        require(not production.initialized(command) and not dc("ps", "-q", "caddy"), "未初始化时仅启动内网服务")
        proc = subprocess.run([bash, "theme/verify/preview-test.sh", "--search", "--keep", "--upload"], cwd=work,
                              env=dict(os.environ, BASE_URL=f"http://localhost:{port+2}",
                                       HALO_SETUP_EXTERNAL_URL=origin, HALO_ADMIN_PASS="M5!" + secrets.token_hex(12)),
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
        if proc.returncode:
            for line in proc.stdout.decode("utf8", "replace").splitlines():
                if "❌" in line:
                    print(line[:120])
            raise RuntimeError("隔离站初始化或主题安装失败")
        production.start(command, False, False)
        pem = dc("exec", "-T", "caddy", "cat", "/data/caddy/pki/authorities/local/root.crt")
        context = ssl.create_default_context(cadata=pem)
        sample([])
        require("首页" in monitor.probe(article, http_port=port), "未授信的证书无法通过探测")
        require(monitor.request(origin + "/umami/", context)[0] == 404, "统计后台未公开")
        require(monitor.request(origin + "/artalk/sidebar/", context)[0] == 200, "评论控制中心入口可达")
        require(monitor.request(origin + "/artalk/dist/Artalk.js", context)[0] == 200, "评论前端资源可达")
        # 入口自身仍在运行，模拟上游中断，执行容器配置中的实际探活命令。
        dc("stop", "halo")
        probe = cfg["services"]["caddy"]["healthcheck"]["test"][1]
        result = subprocess.run([*command, "exec", "-T", "caddy", "sh", "-c", probe],
                                capture_output=True, timeout=10)
        require(result.returncode == 1 and dc("ps", "-q", "caddy"), "Halo 停止时入口探活失败")
        dc("down", "--timeout", "12")
        start = time.monotonic()
        dc("up", "-d", "--wait", "--wait-timeout", "240", "caddy")
        require(not dc("ps", "-q", "artalk"), f"无评论冷启动 {time.monotonic()-start:.1f} 秒")
        sample(["评论"])
        sample(["评论"])
        code, _, png = monitor.request(origin + "/upload/worldlines.png", context)
        require(code == 200 and png == (work / "theme/public/assets/worldlines.png").read_bytes(),
                "重建容器后 HTTPS 取回附件，文件内容一致")
        require(len(receiver.events) == 1, "持续故障只通知一次")
        status, _, body = monitor.request(article, context)
        require(status == 200 and "探针正文".encode() in body and b'id="sg-comments"' in body, "正文可读、保留评论降级入口")
        require(('href="' + article + '"').encode() in body, "文章使用对外 HTTPS 地址")
        status, _, body = monitor.request(origin + "/apis/api.halo.run/v1alpha1/indices/-/search", context,
                                          json.dumps({"keyword": "探针正文", "limit": 10}).encode())
        require(status == 200 and json.loads(body)["hits"], "无评论时全文检索可用")
        dc("up", "-d", "--wait", "--wait-timeout", "100", "artalk")
        sample([])
        dc("stop", "caddy")
        sample(["HTTP 跳转", "首页", "文章", "评论"])
        dc("up", "-d", "--wait", "--wait-timeout", "120", "caddy")
        sample([])
        require(len(receiver.events) == 4 and all(word in event for word, event in
                zip(["评论", "已恢复", "首页", "已恢复"], receiver.events)), "回环收到评论中断、恢复、整站中断、恢复")
    finally:
        dc("down", "--volumes", "--timeout", "12")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bash", default="bash", help="Windows 请指定 Git Bash 路径")
    parser.add_argument("--port", type=int, default=19380, help="从此端口起连续使用四个本机端口")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65532:
        parser.error("端口范围错误")
    cache = ROOT / "theme/.cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="m53-", dir=cache) as temp, HTTPServer(("127.0.0.1", 0), Receiver) as server:
        server.events = []
        Thread(target=server.serve_forever, daemon=True).start()
        try:
            drill(Path(temp), args.bash, args.port, server)
        finally:
            server.shutdown()
