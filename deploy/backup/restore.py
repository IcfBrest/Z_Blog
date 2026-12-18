"""Restore only into a new disposable project. No in-place database writes."""
import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import tarfile
import time

from backup import DEPLOY, OUT, compose, records, require, verify, write_json


def extract(archive, dest):
    dest.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        for item in tar:
            parts = item.name.split("/")
            require(parts[0] in ("halo2", "artalk") and not set(parts) & {"..", ".", ""}
                    and "\\" not in item.name and ":" not in item.name
                    and (item.isfile() or item.isdir()), "归档中存在危险路径、链接或特殊文件")
            tar.extract(item, dest, filter="data")


def isolated(folder, project, meta):
    # Copies of the definitions resolve ./data relative to a fresh private directory.
    for name in ("docker-compose.yml", "docker-compose.analytics.yml"):
        shutil.copyfile(DEPLOY / name, folder / name)
    (folder / "drill.yml").write_text(
        "networks:\n  halo_network:\n    internal: true\n", encoding="utf-8")
    env = dict(os.environ, COMPOSE_PROJECT_NAME=project, HALODB_VOLUME=project + "-db",
               UMAMI_DB_VOLUME=project + "-stats", HALO_PORT="0", ARTALK_SERVER_PORT="0",
               POSTGRES_PASSWORD=secrets.token_hex(24), UMAMI_DB_PASSWORD=secrets.token_hex(24),
               HALO_EXTERNAL_URL="http://localhost:8090")
    dc = compose(folder, env)
    model = json.loads(dc("config", "--format", "json"))
    require(model["name"] == project and
            {v["name"] for v in model["volumes"].values()} == {project + "-db", project + "-stats"}
            and model["networks"]["halo_network"]["internal"], "演练项目未正确隔离")
    for key in ("halo", "artalk"):
        mounts = model["services"][key]["volumes"]
        require(len(mounts) == 1 and Path(mounts[0]["source"]).resolve().is_relative_to(folder),
                "检测到外部挂载，取消演练")
    for key, tag in meta["images"].items():
        require(model["services"][key]["image"] == tag, f"组件版本不一致 {key}")
    return dc


def restore(batch):
    start = time.monotonic()
    meta = verify(batch)
    project = "sg-drill-" + secrets.token_hex(6)
    folder = (OUT / project).resolve()
    folder.mkdir(parents=True, mode=0o700)
    print(f"drill {project}", flush=True)
    dc = isolated(folder, project, meta)
    data = folder / "data"
    try:
        run_checks(batch, meta, folder, data, dc, start)
    finally:
        # The drill owns this private directory, including incomplete extractions.
        if data.is_dir():
            shutil.rmtree(data)


def run_checks(batch, meta, folder, data, dc, start):
    extract(batch / "site.tar.gz", data)
    require(sorted(p.name for p in (data / "halo2/plugins").glob("*.jar")) == meta["plugins"],
            "插件清单不一致")
    db = sqlite3.connect((data / "artalk/artalk.db").as_uri() + "?mode=ro", uri=True)
    try:
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "评论库校验失败")
        counts = {"comments": db.execute("SELECT count(*) FROM comments").fetchone()[0]}
    finally:
        db.close()

    dbs = {"halodb": "halo.dump"}
    if meta["analytics"]:
        dbs["umami-db"] = "umami.dump"
    # Teardown is scoped to this random project and its two unique volume names.
    try:
        dc("up", "-d", "--wait", "--wait-timeout", "150", *dbs)
        for service, filename in dbs.items():
            with (batch / filename).open("rb") as stream:
                dc("exec", "-T", service, "sh", "-ec",
                   'pg_restore --exit-on-error --single-transaction --no-owner --no-acl '
                   '-U "$POSTGRES_USER" -d "$POSTGRES_DB"', stdin=stream)
            counts[service] = records(dc, service)
        require(counts == meta["counts"], "恢复计数不符，请核查备份期间的写入")
        dc("up", "-d", "--wait", "--wait-timeout", "240", "halo", "artalk")
        for route, marker in (("/", "sg-footer__line"), ("/archives", "sg-archive-head"),
                              ("/login", "_csrf")):
            page = dc("exec", "-T", "halo", "curl", "-fsS", "--max-time", "20",
                      "-H", "Accept: text/html", "http://localhost:8090" + route)
            require(marker in page, f"恢复后未找到主题标识 {route}")
        dc("exec", "-T", "artalk", "wget", "-q", "-O", "/dev/null",
           "http://127.0.0.1:23366/api/v2/conf")
        result = {"batch": batch.name, "counts": counts, "services": ["halo", "artalk"],
                  "seconds": round(time.monotonic() - start, 1)}
        write_json(folder / "result.json", result)
        print(json.dumps(result))
    finally:
        dc("down", "--volumes", "--timeout", "20")


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", type=Path)
    restore(parser.parse_args().batch.resolve())
