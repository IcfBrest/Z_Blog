"""Portable backup batches. Requires Python 3.12+ and Docker Compose v2."""
import argparse
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

DEPLOY = Path(__file__).resolve().parents[1]
DATA = DEPLOY / "data"
OUT = DEPLOY / "backup/out"
BATCH = re.compile(r"\d{8}T\d{6}Z-[a-f0-9]{8}")
REQUIRED = {"halo.dump", "site.tar.gz"}
MANIFEST = "manifest.json"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def config():
    """Only read literal, single-line values. Never execute .env or hooks."""
    values = {}
    source = DEPLOY / ".env"
    if source.exists():
        for line in source.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.partition("=")
            if key.startswith(("BACKUP_", "COS_")):
                values[key] = value.strip().strip("'\"")
    values.update(os.environ)
    return values


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def check_id(batch):
    require(BATCH.fullmatch(batch), "无效的批次编号")
    return batch


def read_manifest(folder, batch):
    meta = json.loads((folder / MANIFEST).read_text(encoding="utf-8"))
    require(meta["format"] == 1 and meta["batch"] == check_id(batch), "清单格式或批次错误")
    expected = REQUIRED | ({"umami.dump"} if meta["analytics"] else set())
    require(set(meta["sha256"]) == expected, "清单缺件或含未知路径")
    return meta


def verify(folder, batch=None):
    meta = read_manifest(folder, batch or folder.name)
    for name, expected in meta["sha256"].items():
        path = folder / name
        require(path.is_file() and not path.is_symlink() and path.stat().st_size
                and digest(path) == expected, f"文件缺失或校验失败 {name}")
    return meta


def compose(folder=DEPLOY, env=None):
    command = ["docker", "compose", "-f", str(folder / "docker-compose.yml"),
               "-f", str(folder / "docker-compose.analytics.yml")]
    if folder != DEPLOY:
        command += ["-f", str(folder / "drill.yml")]
    if (DEPLOY / ".env").exists():
        command += ["--env-file", str(DEPLOY / ".env")]

    def run(*args, stdin=None, stdout=subprocess.PIPE, timeout=1800):
        result = subprocess.run([*command, *args], env=env, cwd=folder, check=True,
                                stdin=stdin, stdout=stdout, timeout=timeout)
        return result.stdout.decode("utf-8").strip() if result.stdout else ""
    return run


def sql(dc, service, query):
    return dc("exec", "-T", service, "sh", "-ec",
              'psql -XAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"',
              "psql", query)


def records(dc, service):
    if service == "halodb":
        return json.loads(sql(dc, service, """
            SELECT json_build_object(
              'posts', count(*) FILTER (WHERE name LIKE '%/posts/%'),
              'pages', count(*) FILTER (WHERE name LIKE '%/singlepages/%'),
              'accounts', count(*) FILTER (WHERE name LIKE '%/users/%'),
              'plugins', count(*) FILTER (WHERE name LIKE '%/plugins/%'))
            FROM extensions"""))
    # Count actual event rows if the analytics schema is initialized.
    return {"events": int(sql(dc, service, "SELECT count(*) FROM website_event"))}


def dump(dc, service, path):
    with path.open("xb") as stream:
        dc("exec", "-T", service, "sh", "-ec",
           'pg_dump -Fc --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"',
           stdout=stream)
    with path.open("rb") as stream:
        dc("exec", "-T", service, "pg_restore", "--list", stdin=stream,
           stdout=subprocess.DEVNULL)


def sqlite_snapshot(source, dest):
    deadline = time.monotonic() + 120

    def progress(*_):
        if time.monotonic() > deadline:
            raise TimeoutError("Artalk 快照超时")

    src = sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        target = sqlite3.connect(dest)
        try:
            src.backup(target, pages=256, progress=progress)
            target.execute("PRAGMA journal_mode=DELETE")
            require(target.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                    "Artalk 数据库完整性检查失败")
            return target.execute("SELECT count(*) FROM comments").fetchone()[0]
        finally:
            target.close()
    finally:
        src.close()


def archive(folder, data):
    snapshot = folder / "artalk.db"
    comments = sqlite_snapshot(data / "artalk/artalk.db", snapshot)
    for path in ("halo2/themes", "halo2/plugins", "artalk/artalk.yml"):
        require((data / path).exists(), f"站点数据缺失 {path}")

    def selected(member):
        name = member.name
        if name.startswith(("artalk/artalk.db", "artalk/artalk.log")) or name in (
                "halo2/logs", "halo2/indices", "halo2/backups"):
            return None
        require(member.isdir() or member.isfile(), "备份目录包含链接或特殊文件")
        return member

    with tarfile.open(folder / "site.tar.gz", "w:gz") as tar:
        for root in ("halo2", "artalk"):
            tar.add(data / root, arcname=root, filter=selected)
        tar.add(snapshot, arcname="artalk/artalk.db")
    snapshot.unlink()
    return comments


def capture(folder, batch, dc, analytics):
    services = json.loads(dc("config", "--format", "json"))["services"]
    active = dc("ps", "--services", "--status", "running").split()
    provisioned = dc("ps", "-a", "--services").split()
    enabled = analytics or bool({"umami", "umami-db"}.intersection(provisioned))
    databases = {"halodb": "halo.dump"}
    if enabled:
        databases["umami-db"] = "umami.dump"
    require(set(databases) <= set(active), "必需的数据库未启动")
    require(any((DATA / "halo2/themes").glob("*/theme.yaml")), "缺少已安装主题")
    counts = {}
    for service, name in databases.items():
        counts[service] = records(dc, service)
        dump(dc, service, folder / name)
    counts["comments"] = archive(folder, DATA)
    names = [*databases, "halo", "artalk"] + (["umami"] if enabled else [])
    meta = {"format": 1, "batch": batch, "analytics": enabled, "counts": counts,
            "images": {key: services[key]["image"] for key in names},
            "plugins": sorted(p.name for p in (DATA / "halo2/plugins").glob("*.jar")),
            "sha256": {name: digest(folder / name)
                       for name in [*databases.values(), "site.tar.gz"]}}
    write_json(folder / MANIFEST, meta)
    verify(folder, batch)


class Store:
    """A private COS prefix or an explicitly selected, local drill directory."""
    def __init__(self, cfg, mirror):
        self.mirror = mirror
        if mirror:
            return
        from qcloud_cos import CosConfig, CosS3Client
        self.client = CosS3Client(CosConfig(
            Region=cfg["COS_REGION"], SecretId=cfg["COS_SECRET_ID"],
            SecretKey=cfg["COS_SECRET_KEY"], Token=cfg.get("COS_TOKEN") or None,
            Scheme="https"))
        self.bucket = cfg["COS_BUCKET"]
        self.prefix = cfg.get("COS_PREFIX", "sg-blog").strip("/")
        require(self.prefix and self.bucket, "缺少 COS 桶或前缀")

    def put(self, batch, name, path):
        if self.mirror:
            dest = self.mirror / batch / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        else:
            self.client.upload_file(Bucket=self.bucket, Key=f"{self.prefix}/{batch}/{name}",
                                    LocalFilePath=str(path))

    def get(self, batch, name, path):
        if self.mirror:
            shutil.copyfile(self.mirror / batch / name, path)
        else:
            self.client.download_file(Bucket=self.bucket, Key=f"{self.prefix}/{batch}/{name}",
                                      DestFilePath=str(path))


def send(store, folder):
    # Publish the manifest last. A batch without a manifest cannot be fetched.
    meta = verify(folder)
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        for name in [*meta["sha256"], MANIFEST]:
            source = folder / name
            check = Path(tmp) / name
            store.put(folder.name, name, source)
            store.get(folder.name, name, check)
            require(digest(source) == digest(check), f"副本回读失败 {name}")
            check.unlink()


def fetch(store, batch, out):
    dest = out / check_id(batch)
    require(not dest.exists(), "目标批次已存在，请选择空目录")
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        folder = Path(tmp) / batch
        folder.mkdir()
        store.get(batch, MANIFEST, folder / MANIFEST)
        for name in read_manifest(folder, batch)["sha256"]:
            store.get(batch, name, folder / name)
        verify(folder)
        folder.rename(dest)
    return dest


def timestamp(batch):
    return datetime.strptime(check_id(batch)[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)


def prune(out, days, now):
    require(days >= 1, "保留期须大于零")
    for path in out.iterdir():
        if (not BATCH.fullmatch(path.name) or not path.is_dir() or path.is_symlink()
                or timestamp(path.name) >= now - timedelta(days=days)):
            continue
        # Never touch legacy backups, failed uploads or unknown extra files.
        if (path / "complete").is_file():
            known = set(read_manifest(path, path.name)["sha256"]) | {MANIFEST, "complete"}
            if {p.name for p in path.iterdir()} == known:
                shutil.rmtree(path)


def check_age(out, mode, hours, now):
    receipts = [p for p in out.glob("*/complete") if BATCH.fullmatch(p.parent.name)
                and p.read_text(encoding="utf-8") == mode]
    require(receipts, "没有已完成的备份")
    latest = max(receipts, key=lambda p: p.parent.name).parent
    require(timedelta() <= now - timestamp(latest.name) < timedelta(hours=hours),
            "备份已超时或时钟异常")
    verify(latest)
    return latest


def alert(url, message):
    if not url:
        return
    parsed = urlsplit(url)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    require(parsed.scheme == "https" or (parsed.scheme == "http" and local),
            "告警仅允许 HTTPS 或本机地址")
    body = json.dumps({"text": message}).encode()
    client = build_opener(ProxyHandler({})) if local else build_opener()
    with client.open(Request(url, body, {"Content-Type": "application/json"}), timeout=10) as response:
        require(200 <= response.status < 300, "通知未送达")


def execute(args, cfg):
    out = args.out.resolve()
    mirror = args.mirror
    if mirror:
        mirror = mirror.resolve()
        require(not mirror.is_relative_to(DATA), "模拟存储不能放在站点数据内")
        require(not mirror.is_relative_to(out) and not out.is_relative_to(mirror),
                "模拟副本目录和输出目录必须相互独立")
    now = datetime.now(timezone.utc)
    mode = "local" if args.no_upload else ("mirror" if mirror else
            "cos" if cfg.get("COS_BUCKET") else "local")
    if args.dry_run:
        print("pg_dump -Fc + pg_restore --list | halo2 + artalk (SQLite snapshot) | "
              f"umami-db when enabled | SHA-256 | {mode} | keep {args.keep} days")
        return
    if args.action == "verify":
        verify(out / check_id(args.batch))
        return out / args.batch
    require(not out.is_relative_to(DATA), "备份目录不能位于站点数据内")
    if args.action == "fetch":
        require(mode != "local", "下载需要 COS 或模拟副本")
        return fetch(Store(cfg, mirror), args.batch, out)
    if not args.no_upload and not mirror:
        require(not cfg.get("COS_UPLOAD_CMD"), "请移除旧 COS_UPLOAD_CMD，改用 COS 配置")
        if cfg.get("BACKUP_REQUIRE_COS") == "1":
            require(mode == "cos" and cfg.get("BACKUP_WEBHOOK"), "生产模式需要 COS 和 Webhook")
    if args.action == "check":
        return check_age(out, mode, args.max_hours, now)
    require(args.keep > 0, "保留期须大于零")
    out.mkdir(parents=True, exist_ok=True)
    batch = now.strftime("%Y%m%dT%H%M%SZ-") + secrets.token_hex(4)
    dest = out / batch
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        folder = Path(tmp) / batch
        folder.mkdir()
        capture(folder, batch, compose(), cfg.get("BACKUP_UMAMI") == "1")
        folder.rename(dest)
    print(f"snapshot {dest} | {mode}", flush=True)
    if mode != "local":
        send(Store(cfg, mirror), dest)
    (dest / "complete").write_text(mode, encoding="utf-8")
    prune(out, args.keep, now)
    return dest


def main(argv=None):
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["create", "fetch", "verify", "check"],
                        default="create", nargs="?")
    parser.add_argument("--batch", default="")
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--keep", type=int, default=30)
    parser.add_argument("--max-hours", type=int, default=20)
    parser.add_argument("--dry-run", action="store_true")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--mirror", type=Path)
    target.add_argument("--no-upload", action="store_true")
    args = parser.parse_args(argv)
    cfg = config()
    try:
        path = execute(args, cfg)
        if path:
            print(f"OK {args.action} {path}")
        return 0
    except Exception as exc:
        # Never include credentials, URLs or SQL in notifications.
        message = f"sg-blog backup {args.action} failed ({type(exc).__name__})"
        print(message, str(exc) if type(exc) is ValueError else "", file=sys.stderr)
        try:
            alert(cfg.get("BACKUP_WEBHOOK"), message)
        except Exception:
            print("Webhook delivery failed", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
