"""M5.8：仅在随机的本地 Compose 项目内对已核对的主题包执行发布和回退。"""
import argparse
import base64
from datetime import datetime, timezone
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
from zipfile import ZipFile

from bs4 import BeautifulSoup
from cryptography.hazmat.primitives.asymmetric.padding import PKCS1v15
from cryptography.hazmat.primitives.serialization import load_der_public_key
import requests

from production_drill import ROOT, isolate, monitor, prepare, production, require
from backup.backup import digest, verify, write_json

OLD, NEW = "1.9.3", "1.9.4"
HASHES = {
    OLD: "37d547e3d737e7af1dd974a20ee47dffb059bcfd0f63a3db05678d2dd9085deb",
    NEW: "8f7265df06e0398195858b729c6af4659d9be5026ecd0b9312a9240b07eb71a8",
}
CONFIG = (".env.example", "docker-compose.yml", "docker-compose.analytics.yml",
          "docker-compose.prod.yml", "caddy/Caddyfile", "production.py", "monitor.py",
          "backup/backup.py", "verify/production_drill.py", "verify/release_drill.py")
POST = "/archives/m58-post"
CONSOLE = "/apis/api.console.halo.run/v1alpha1/"
COMMENT = "/artalk/api/v2/comments"
THREAD = {"page_key": POST, "site_name": "世界线观测站"}
SETTINGS = "/api/v1alpha1/configmaps/z-blog-sg-configmap"
PHOTO = ROOT / "theme/src/images/kurisu-mobile.webp"
CANARY = "SG-SEALED-CANARY-7F3A"


def archive(out):
    packages = {}
    for version, expected in HASHES.items():
        path = out / f"z-blog-sg-{version}.zip"
        shutil.copyfile(ROOT / "theme/dist" / path.name, path)
        require(digest(path) == expected, f"v{version} 包与验收记录一致")
        packages[version] = path
    with ZipFile(packages[OLD]) as old, ZipFile(packages[NEW]) as new:
        require(old.read("settings.yaml") == new.read("settings.yaml"), "设置结构兼容")
    with ZipFile(out / "config.zip", "x") as config:
        for name in CONFIG:
            config.write(production.DEPLOY / name, name)
    return packages


def setup(work, project, port, package):
    isolate(project)
    origin = prepare(work, project, port, package=package, bind_data=True)
    deploy = work / "deploy"
    for name in ("backup/backup.py", "docker-compose.analytics.yml"):
        (deploy / name).parent.mkdir(exist_ok=True)
        shutil.copyfile(production.DEPLOY / name, deploy / name)
    shutil.copytree(ROOT / "theme/verify/fixtures", work / "theme/verify/fixtures")
    with (deploy / ".env").open("a", encoding="ascii") as env:
        env.write(f"UMAMI_PORT={port+4}\nUMAMI_DB_VOLUME={project}-stats\nBACKUP_UMAMI=1\n")
        for key in ("UMAMI_DB_PASSWORD", "UMAMI_APP_SECRET", "UMAMI_TWO_FACTOR_KEY"):
            env.write(f"{key}={secrets.token_hex(32)}\n")
    command = ["docker", "compose", "-p", project, "--env-file", str(deploy / ".env")]
    for file in ("docker-compose.yml", "docker-compose.prod.yml", "docker-compose.analytics.yml"):
        command.extend(["-f", str(deploy / file)])
    cfg = production.render(command)
    require(cfg["name"] == project and all(v["name"].startswith((project + "-", project + "_"))
            for v in cfg["volumes"].values()), "数据库、证书卷仅属于本次演练")
    for service in cfg["services"].values():
        for mount in service.get("volumes", []):
            if mount["type"] == "bind" and not Path(mount["source"]).resolve().is_relative_to(deploy):
                raise ValueError("发现演练目录之外的挂载")
    ports = [p for service in cfg["services"].values() for p in service.get("ports", [])]
    require(all(p.get("host_ip") == "127.0.0.1" for p in ports) and
            sorted(int(p["published"]) for p in ports) == list(range(port, port + 5)), "仅使用指定回环端口")
    return origin, command


def snapshot(work, out):
    tool = [sys.executable, "-X", "utf8", "-B", str(work / "deploy/backup/backup.py")]
    mirror = ["--mirror", str(out / "mirror")]
    subprocess.run([*tool, "create", *mirror, "--out", out / "source"], check=True, timeout=300)
    folder, = (out / "source").iterdir()
    meta = verify(folder)
    require(meta["analytics"] and (folder / "complete").read_text() == "mirror", "双库及文件备份完成")
    subprocess.run([*tool, "fetch", *mirror, "--out", work / "download", "--batch", folder.name],
                   check=True, timeout=180)
    require(verify(work / "download" / folder.name) == meta, "模拟异地下载与原始清单一致")
    return meta


class Site:
    def __init__(self, work, args, project, packages):
        self.work, self.port, self.packages = work, args.port, packages
        self.origin, self.command = setup(work, project, args.port, packages[OLD])
        self.password = "M5!" + secrets.token_hex(12)
        self.ca = work / "root.pem"
        self.public = self.session()
        self.theme = work / "deploy/data/halo2/themes/z-blog-sg"

    def dc(self, *args):
        return subprocess.check_output([*self.command, *args], timeout=280).decode().strip()

    def session(self):
        session = requests.Session()
        session.trust_env = False
        session.verify = str(self.ca)
        return session

    def boot(self, bash):
        production.start(self.command, True, True)
        result = subprocess.run([bash, "theme/verify/preview-test.sh", "--keep", "--search", "--upload",
                                 "--sealed", "--integrations"], cwd=self.work, timeout=360,
                                env=dict(os.environ, BASE_URL=f"http://localhost:{self.port+2}",
                                         ARTALK_URL=f"http://localhost:{self.port+3}",
                                         HALO_SETUP_EXTERNAL_URL=self.origin, HALO_ADMIN_PASS=self.password),
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        lines = result.stdout.decode("utf8", "replace").splitlines()
        if result.returncode:
            for line in lines:
                if "❌" in line:
                    print(line[:120])
            raise RuntimeError("空站安装旧版失败")
        print("预览通过项", sum("✅" in line for line in lines))
        production.start(self.command, True, False)
        pem = self.dc("exec", "-T", "caddy", "cat", "/data/caddy/pki/authorities/local/root.crt")
        self.ca.write_text(pem, encoding="ascii")
        self.context = ssl.create_default_context(cadata=pem)

    def request(self, path, method="GET", *, admin=False, **kwargs):
        session = self.admin if admin else self.public
        response = session.request(method, self.origin + path, timeout=12, allow_redirects=False, **kwargs)
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"{method} {path} HTTP {response.status_code}")
        response.encoding = "utf-8"
        return response

    def login(self):
        self.admin = self.session()
        html = self.request("/login", admin=True).text
        csrf = BeautifulSoup(html, "html.parser").select_one('input[name="_csrf"]')["value"]
        public = re.search(r'publicKey\s*=\s*"([^"]+)"', html)[1].replace("\\", "")
        key = load_der_public_key(base64.b64decode(public))
        password = base64.b64encode(key.encrypt(self.password.encode(), PKCS1v15())).decode()
        result = self.admin.post(self.origin + "/login", data=dict(username="admin", password=password,
                                 _csrf=csrf), allow_redirects=False, timeout=12)
        require(result.status_code == 302 and "error" not in result.headers["Location"], "后台重新登录")
        self.admin.headers.update({"X-XSRF-TOKEN": self.admin.cookies["XSRF-TOKEN"], "Accept": "application/json"})

    def configure(self):
        self.login()
        base = f"http://127.0.0.1:{self.port+4}/api/"
        # 仅访问本次创建的空 Umami 实例，不读取日常站点凭证。
        auth = self.public.post(base + "auth/login", json={"username": "admin", "password": "umami"}, timeout=10)
        auth.raise_for_status()
        website = self.public.post(base + "websites", json={"name": "M5.8", "domain": "localhost"},
                                   headers={"Authorization": "Bearer " + auth.json()["token"]}, timeout=10)
        website.raise_for_status()
        self.website = website.json()["id"]
        cfg = self.request(SETTINGS, admin=True).json()
        integration = json.loads(cfg["data"].get("integration", "{}"))
        integration["umami_website_id"] = self.website
        cfg["data"]["integration"] = json.dumps(integration)
        self.request(SETTINGS, "PUT", admin=True, json=cfg)
        self.settings = {k: json.loads(v) for k, v in cfg["data"].items()}

    def switch(self, version, broken=False):
        # 离线整目录切换，保留原目录直到本次演练结束，不触及数据库或上传目录。
        package = self.packages[version]
        require(digest(package) == HASHES[version], "切换前复核包哈希 " + version)
        stage = Path(tempfile.mkdtemp(dir=self.work))
        with ZipFile(package) as archive:
            archive.extractall(stage)
        if broken:
            (stage / "templates/post.html").write_text("<main>maintenance</main>", encoding="utf8")
        self.dc("stop", "halo")
        self.theme.rename(self.work / ("previous-" + stage.name))
        stage.rename(self.theme)
        self.dc("up", "-d", "--wait", "--wait-timeout", "200", "halo")

    def add_content(self):
        title, body = "升级后新增的观测记录", "星轨回退验证"
        spec = dict(title=title, slug="m58-post", template="post", cover="", deleted=False,
                    publish=True, publishTime=datetime.now(timezone.utc).isoformat(), pinned=False,
                    allowComment=True, visible="PUBLIC", priority=0, excerpt=dict(autoGenerate=True, raw=""),
                    categories=["sg-cat-tech"], tags=[], htmlMetas=[])
        post = dict(apiVersion="content.halo.run/v1alpha1", kind="Post", spec=spec,
                    metadata=dict(name="sg-m58-post", labels={}, annotations={}))
        self.request(CONSOLE + "posts", "POST", admin=True, json=dict(post=post, contentPatch="",
                     content=dict(raw=body, content=body, rawType="markdown")))
        self.request(CONSOLE + "attachments/upload", "POST", admin=True,
                     data=dict(policyName="default-policy", groupName=""),
                     files={"file": ("m58.webp", PHOTO.read_bytes(), "image/webp")})
        comment = self.request(COMMENT, "POST", json=dict(THREAD, name="观测员", email="m58@example.com",
                               content="回退后仍保留的留言", page_title=title, rid=0)).json()
        self.comment_id = comment["id"]
        self.check_comment()
        print("已在候选版新增正文、附件和评论")

    def check_comment(self):
        # Artalk 不指定 limit 时仅返回总数，列表为空。
        result = self.request(COMMENT, params=dict(THREAD, limit=10, offset=0)).json()
        require(result["count"] == 1 and result["page"]["key"] == POST and
                result["page"]["site_name"] == THREAD["site_name"] and
                any(item["id"] == self.comment_id and item["content"] == "回退后仍保留的留言"
                    for item in result["comments"]), "同一站点、文章下评论 ID 和内容一致")

    def search(self, keyword):
        return self.request("/apis/api.halo.run/v1alpha1/indices/-/search", "POST",
                            json=dict(keyword=keyword, limit=10)).json()["hits"]

    def events(self):
        return int(self.dc("exec", "-T", "umami-db", "psql", "-U", "umami", "-Atc",
                           "SELECT count(*) FROM website_event"))

    def smoke(self, version, added=True):
        require(not monitor.probe(self.origin + "/archives/tech-1", self.context, self.port),
                "HTTP 跳转、HTTPS 首页、文章与评论服务")
        self.login()
        theme = "/apis/theme.halo.run/v1alpha1/themes/z-blog-sg"
        if self.request(theme, admin=True).json()["spec"]["version"] != version:
            self.request(CONSOLE + "themes/z-blog-sg/reload", "PUT", admin=True, json={})
        require(self.request(theme, admin=True).json()["spec"]["version"] == version,
                "Halo 后台版本 " + version)
        # Halo 重载设置时可能重排 JSON 字段，逐组比较实际值。
        settings = {k: json.loads(v) for k, v in self.request(SETTINGS, admin=True).json()["data"].items()}
        for group in self.settings.keys() | settings.keys():
            if self.settings.get(group) != settings.get(group):
                before, after = self.settings.get(group, {}), settings.get(group, {})
                changed = [key for key in before.keys() | after.keys() if before.get(key) != after.get(key)]
                raise RuntimeError(f"主题设置变化 {group} {changed}")
        require(bool(settings), "全部主题设置值保留")
        home = self.request("/").text
        with ZipFile(self.packages[version]) as archive:
            for file in archive.namelist():
                if re.fullmatch(r"templates/assets/main-.*\.(js|css)", file):
                    path = "/themes/z-blog-sg/" + file.removeprefix("templates/")
                    require(path in home and self.request(path).content == archive.read(file), "资源一致 " + path)
        article = self.request("/archives/tech-1").text
        require("探针正文" in article and 'id="sg-comments"' in article, "原正文和评论入口")
        require(self.request("/upload/worldlines.png").content ==
                (self.work / "theme/public/assets/worldlines.png").read_bytes(), "原附件逐字节一致")
        rss = self.request("/rss.xml").text
        sealed = self.request("/archives/sealed-1").text
        require("data-dmail-sealed" in sealed and CANARY not in home + sealed + rss + self.request("/archives").text and
                not self.search(CANARY), "受保护正文未出现在公开页面、RSS 或搜索中")
        require("tech-1" in str(self.search("探针正文")), "原正文可检索")
        require(self.website in home and self.request("/umami/script.js").content and
                self.public.get(self.origin + "/umami/", timeout=8).status_code == 404, "统计启用且后台隔离")
        before = self.events()
        self.request("/umami/api/send", "POST", headers={"User-Agent": "Mozilla/5.0 Chrome/131.0.0.0"},
                     json={"type": "event", "payload": dict(website=self.website, hostname="localhost",
                           screen="1280x800", language="zh-CN", url="/archives/tech-1", title="M58")})
        require(self.events() == before + 1, "同源统计新增一条事件")
        if added:
            require("星轨回退验证" in self.request(POST).text and POST in home and POST in rss and
                    POST in str(self.search("星轨回退验证")), "新增正文、首页、订阅和全文检索一致")
            require(self.request("/upload/m58.webp").content == PHOTO.read_bytes(), "新增附件逐字节一致")
            self.check_comment()

    def run(self, out, report):
        self.configure()
        self.smoke(OLD, False)
        report["backup"] = snapshot(self.work, out)
        self.switch(NEW)
        self.smoke(NEW, False)
        self.add_content()
        report["added"] = {"article": POST, "comment_id": self.comment_id, "attachment_sha256": digest(PHOTO)}
        self.dc("stop", "artalk", "umami")
        require(monitor.probe(self.origin + "/archives/tech-1", self.context, self.port) == ["评论"]
                and self.public.get(self.origin + "/umami/script.js", timeout=10).status_code >= 500
                and "星轨回退验证" in self.request(POST).text and POST in str(self.search("星轨回退验证")),
                "评论、统计中断期间正文和搜索可用")
        self.dc("up", "-d", "--wait", "--wait-timeout", "120", "artalk", "umami")
        self.smoke(NEW)
        self.switch(NEW, broken=True)
        for attempt in range(2):
            if attempt:
                time.sleep(3)
            require(monitor.probe(self.origin + POST, self.context, self.port) == ["文章"],
                    "探测到正文丢失，首页和评论正常")
        report["rollback_started_utc"] = datetime.now(timezone.utc).isoformat()
        start = time.monotonic()
        self.switch(OLD)
        self.smoke(OLD)
        report["rollback_seconds"] = round(time.monotonic() - start, 1)
        print("回退及复核耗时", report["rollback_seconds"])
        self.switch(NEW)
        self.smoke(NEW)
        report["events"] = self.events()
        require(report["events"] == 5, "统计历史完整")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=19480)
    parser.add_argument("--bash", default="bash")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65531:
        parser.error("需要连续五个非特权端口")
    os.umask(0o077)
    project = "sg-m58-" + secrets.token_hex(6)
    out = production.DEPLOY / "backup/out" / project
    out.mkdir(parents=True)
    print("演练归档", out)
    packages = archive(out)
    report = {"project": project, "start": datetime.now(timezone.utc).isoformat(),
              "git_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT).decode().strip(),
              "config_sha256": digest(out / "config.zip"), "packages": HASHES}
    cache = ROOT / "theme/.cache"
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache, prefix=project) as temp:
        site = Site(Path(temp), args, project, packages)
        try:
            site.boot(args.bash)
            report["images"] = {svc: subprocess.check_output(
                ["docker", "inspect", "--format", "{{.Image}}", site.dc("ps", "-q", svc)]).decode().strip()
                for svc in site.dc("ps", "--services", "--status", "running").split()}
            site.run(out, report)
        finally:
            site.dc("down", "--volumes", "--timeout", "12")
    report["end"] = datetime.now(timezone.utc).isoformat()
    write_json(out / "passed.json", report)
    print("PASS", out / "passed.json")


if __name__ == "__main__":
    main()
