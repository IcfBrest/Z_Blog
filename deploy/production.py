"""生产入口。只检查 Compose 最终配置，不把含凭据的渲染结果写入日志。"""
import argparse
import ipaddress
import json
from pathlib import Path
import re
import subprocess
import sys

DEPLOY = Path(__file__).resolve().parent
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def public_domain(domain):
    labels = domain.split(".")
    return (len(domain) <= 253 and len(labels) >= 2 and not labels[-1].isdigit()
            and all(LABEL.fullmatch(label) for label in labels)
            and labels[-1] not in {"localhost", "invalid", "local", "example", "test", "internal"}
            and ".".join(labels[-2:]) not in {"example.com", "example.org", "example.net"})


def validate(config, analytics):
    services = config["services"]
    expected = {"halo", "halodb", "artalk", "caddy"}
    if analytics:
        expected.update({"umami", "umami-db"})
    if set(services) != expected:
        return ["服务集合与生产编排不符"]
    errors = []

    def require(condition, reason):
        if not condition:
            errors.append(reason)

    caddy = services["caddy"]
    domain = caddy["environment"].get("DOMAIN") or ""
    require(public_domain(domain), "DOMAIN 需要单个正式域名，不能带协议、端口或示例后缀")
    origin = "https://" + domain
    halo = services["halo"]
    cmd = halo["command"]
    urls = [x for x in cmd if x.startswith("--halo.external-url=")]
    require(urls == ["--halo.external-url=" + origin], "HALO_EXTERNAL_URL 必须为 https://DOMAIN")
    artalk = services["artalk"]["environment"]
    require(artalk.get("ATK_SITE_URL") == origin, "Artalk 公开 URL 不一致")
    require((artalk.get("ATK_SITE_DEFAULT") or "").strip(), "ARTALK_SITE_NAME 不能为空")
    require(set(caddy.get("depends_on", {})) == {"halo"} and
            caddy["depends_on"]["halo"]["condition"] == "service_healthy",
            "Caddy 只能等待 Halo 健康")
    require("127.0.0.1:9080/ready" in " ".join(caddy["healthcheck"]["test"]), "Caddy 缺少代理探活")

    secrets = {"POSTGRES_PASSWORD": services["halodb"]["environment"].get("POSTGRES_PASSWORD")}
    require("--spring.r2dbc.password=" + str(secrets["POSTGRES_PASSWORD"]) in cmd, "Halo 数据库密码不一致")
    if analytics:
        env = services["umami"]["environment"]
        password = services["umami-db"]["environment"].get("POSTGRES_PASSWORD") or ""
        require(re.fullmatch(r"[A-Za-z0-9._~-]+", password), "UMAMI_DB_PASSWORD 含数据库 URL 未编码字符")
        require(env.get("DATABASE_URL") == f"postgresql://umami:{password}@umami-db:5432/umami",
                "Umami 数据库地址不一致")
        secrets.update(UMAMI_DB_PASSWORD=password, UMAMI_APP_SECRET=env.get("APP_SECRET"),
                       UMAMI_TWO_FACTOR_KEY=env.get("TWO_FACTOR_ENCRYPTION_KEY"))
        volumes = config["volumes"]
        require(volumes["halodb_data"]["name"] != volumes["umami_db_data"]["name"], "两套数据库不能共用卷")
    for name, value in secrets.items():
        minimum = 32 if name.endswith(("SECRET", "KEY")) else 16
        require(value and len(value) >= minimum and value.strip() == value and len(set(value)) >= 6
                and not re.search(r"change[-_ ]?me|replace[-_ ]?me|example|sgpreviewpass", value, re.I),
                f"{name} 为空、过短或疑似示例值（至少 {minimum} 字符）")
    require(len(set(secrets.values())) == len(secrets), "数据库密码与统计密钥须分别生成")

    for name, service in services.items():
        require(service.get("restart") == "unless-stopped", f"{name} 重启策略异常")
        require(not service.get("network_mode"), f"{name} 不能绕过隔离网络")
        for port in service.get("ports", []):
            if name == "caddy":
                continue
            try:
                local = ipaddress.ip_address(port.get("host_ip", "")).is_loopback
            except ValueError:
                local = False
            require(name not in {"halodb", "umami-db"} and local, f"{name} 端口暴露异常")
    ports = {(p["target"], str(p.get("published")), p.get("protocol", "tcp")) for p in caddy.get("ports", [])}
    require(ports == {(80, "80", "tcp"), (443, "443", "tcp"), (443, "443", "udp")}, "Caddy 端口不符合生产配置")
    mounts = halo.get("volumes", [])
    require(len(mounts) == 1 and mounts[0]["target"] == "/root/.halo2"
            and mounts[0]["type"] == "bind" and
            Path(mounts[0]["source"]).resolve() == (DEPLOY / "data/halo2").resolve(),
            "Halo 只允许生产数据目录，禁止开发模板挂载")
    require(str(halo.get("environment", {}).get("SPRING_THYMELEAF_CACHE", "true")).lower() == "true"
            and "spring.thymeleaf.cache=false" not in str(halo).lower(), "禁止关闭模板缓存")
    return errors


def compose_args(path, analytics):
    files = ["docker-compose.yml", "docker-compose.prod.yml"]
    if analytics:
        files.append("docker-compose.analytics.yml")
    return ["docker", "compose", "--env-file", str(path),
            *(arg for f in files for arg in ("-f", str(DEPLOY / f)))]


def render(command):
    # Compose 解析失败的诊断可能包含原始环境变量内容。
    result = subprocess.run([*command, "config", "--format", "json"], capture_output=True, check=True)
    return json.loads(result.stdout)


def initialized(command):
    code = subprocess.check_output([*command, "exec", "-T", "halo", "curl", "-s", "--max-time", "10",
                                    "-o", "/dev/null", "-w", "%{http_code}", "http://localhost:8090/system/setup"])
    return code.strip() in (b"302", b"303")


def start(command, analytics, bootstrap):
    def up(*services, wait=False):
        options = ["--wait", "--wait-timeout", "240"] if wait else []
        subprocess.run([*command, "up", "-d", *options, *services], check=True)

    up("halo", wait=True)
    if not bootstrap:
        if not initialized(command):
            raise ValueError("未确认 Halo 初始化完成，拒绝启动公网入口。请先通过 SSH 隧道完成设置")
        up("caddy", wait=True)
        print("主站入口已启动，仍需外部 HTTPS 验收", flush=True)
    # 评论和统计独立启动。可选服务失败仍返回非零，不回滚正在提供阅读的主站。
    failed = []
    for name in (["artalk", "umami"] if analytics else ["artalk"]):
        try:
            up(name, wait=True)
        except subprocess.CalledProcessError:
            failed.append(name)
    if failed:
        raise ValueError("可选服务启动失败，请检查 " + ", ".join(failed))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "bootstrap", "up"])
    parser.add_argument("--analytics", action="store_true")
    parser.add_argument("--env-file", type=Path, default=DEPLOY / ".env")
    args = parser.parse_args()
    command = compose_args(args.env_file.resolve(), args.analytics)
    try:
        errors = validate(render(command), args.analytics)
        if errors:
            raise ValueError("\n".join(errors))
        print("生产编排预检通过", flush=True)
        if args.action != "check":
            start(command, args.analytics, args.action == "bootstrap")
    except (OSError, subprocess.CalledProcessError, KeyError, TypeError, json.JSONDecodeError):
        sys.exit("生产检查或启动失败，请核对 Compose、变量文件与容器状态")
    except ValueError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
