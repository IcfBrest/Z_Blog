"""Render real Compose definitions offline. No Docker daemon, site or webhook required."""
import copy
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import monitor
import production


class Preflight(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = dict(DOMAIN="blog.sg-demo.cn", HALO_EXTERNAL_URL="https://blog.sg-demo.cn")
        for key in ("POSTGRES_PASSWORD", "UMAMI_DB_PASSWORD", "UMAMI_APP_SECRET", "UMAMI_TWO_FACTOR_KEY"):
            values[key] = secrets.token_hex(32)
        env = {k: v for k, v in os.environ.items() if not k.startswith(
            ("HALO", "ARTALK_", "UMAMI_", "COMPOSE_", "POSTGRES_", "CADDY_", "JVM_OPTS", "DOMAIN"))}
        cmd = production.compose_args(production.DEPLOY / ".env.example", True)
        with patch.dict(os.environ, env, clear=True):
            cls.example = production.render(cmd)
            with patch.dict(os.environ, values):
                cls.config = production.render(cmd)
                cls.basic = production.render(production.compose_args(production.DEPLOY / ".env.example", False))
                cls.dev = production.render([*cmd, "-f", str(production.DEPLOY / "docker-compose.dev.yml")])

    def setUp(self):
        self.c = copy.deepcopy(self.config)
        self.s = self.c["services"]

    def reject(self, message):
        self.assertIn(message, " ".join(production.validate(self.c, True)))

    def test_valid(self):
        self.assertEqual(production.validate(self.basic, False), [])
        self.assertEqual(production.validate(self.c, True), [])

    def test_examples_blocked(self):
        errors = " ".join(production.validate(self.example, True))
        for key in ("DOMAIN", "HALO_EXTERNAL_URL", "POSTGRES_PASSWORD", "UMAMI_APP_SECRET",
                    "UMAMI_DB_PASSWORD", "UMAMI_TWO_FACTOR_KEY"):
            self.assertIn(key, errors)
        self.assertNotIn("change-me", errors)

    def test_domains(self):
        for value in ("localhost", "localhost.local", "app.localhost", "blog.example.com", "example.net",
                      "127.0.0.1", "::1", "", "https://blog.cn", "a.b/ok", "blog.cn:8443", "bad..cn", "*.*"):
            self.assertFalse(production.public_domain(value), value)

    def test_wrong_origin(self):
        self.s["halo"]["command"].append("--halo.external-url=http://localhost:8090")
        self.s["artalk"]["environment"]["ATK_SITE_URL"] = "https://other.sg-demo.cn"
        self.reject("HALO_EXTERNAL_URL")
        self.reject("Artalk")

    def test_weak_or_shared(self):
        env = self.s["umami"]["environment"]
        env["APP_SECRET"] = env["TWO_FACTOR_ENCRYPTION_KEY"]
        self.reject("分别生成")
        for value in ("", " " * 32, "change-me-please" * 2, "x" * 32):
            env["APP_SECRET"] = value
            self.reject("UMAMI_APP_SECRET")

    def test_port_exposure(self):
        self.s["artalk"]["ports"][0]["host_ip"] = "0.0.0.0"
        self.s["halodb"]["ports"] = [{"target": 5432, "host_ip": "127.0.0.1"}]
        self.s["umami"]["ports"][0].pop("host_ip")
        for name in ("artalk", "halodb", "umami"):
            self.reject(name + " 端口")

    def test_dev_overlay(self):
        errors = " ".join(production.validate(self.dev, True))
        self.assertIn("模板挂载", errors)
        self.assertIn("模板缓存", errors)

    def test_optional_dependency(self):
        self.s["caddy"]["depends_on"]["artalk"] = {"condition": "service_healthy"}
        self.reject("只能等待 Halo")

    def test_init_required(self):
        with patch.object(production, "initialized", return_value=False), \
                patch.object(production.subprocess, "run") as run:
            with self.assertRaises(ValueError):
                production.start(["docker", "compose"], True, False)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][-1], "halo")


class Monitor(unittest.TestCase):
    article = "https://blog.sg-demo.cn/archives/test"

    def test_redirect_wrong_site_and_fake_200(self):
        responses = [(308, "https://other.sg-demo.cn/", b""), (200, None, b"login"),
                     (200, None, b"maintenance"), (200, None, b'{"error":true}')]
        with patch.object(monitor, "request", side_effect=responses):
            self.assertEqual(monitor.probe(self.article), ["HTTP 跳转", "首页", "文章", "评论"])

    def test_insecure_webhook(self):
        with self.assertRaises(ValueError):
            monitor.request("http://blog.sg-demo.cn/token", payload=b"test")

    def test_alert_lifecycle(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(monitor, "request") as send:
            def update(errors):
                monitor.notify(Path(tmp) / "state", "https://example.invalid", self.article, errors)
            update([])
            send.assert_not_called()
            send.return_value = (503, None, b"")
            with self.assertRaises(OSError):
                update(["评论"])
            send.return_value = (204, None, b"")
            update(["评论"])
            update(["评论"])
            update(["首页", "评论"])
            update([])
            update([])
            self.assertEqual(send.call_count, 4)
            self.assertIn("已恢复", json.loads(send.call_args.kwargs["payload"])["text"])


if __name__ == "__main__":
    unittest.main()
