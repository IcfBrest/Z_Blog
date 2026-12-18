"""Offline tests. Never read real credentials, contact COS or touch real containers."""
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import patch

import backup as b
from restore import extract


class BackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = datetime.now(timezone.utc)
        self.batch = self.now.strftime("%Y%m%dT%H%M%SZ-0123abcd")
        self.out = self.root / "out"
        self.store = b.Store({}, self.root / "mirror")

    def make_batch(self, analytics=False):
        folder = self.out / self.batch
        folder.mkdir(parents=True)
        files = b.REQUIRED | ({"umami.dump"} if analytics else set())
        for name in files:
            (folder / name).write_bytes(b"example")
        b.write_json(folder / b.MANIFEST, {
            "format": 1, "batch": self.batch, "analytics": analytics,
            "sha256": {n: b.digest(folder / n) for n in files}})
        return folder

    def test_round_trip_includes_analytics(self):
        folder = self.make_batch(True)
        b.send(self.store, folder)
        downloaded = b.fetch(self.store, self.batch, self.root / "download")
        self.assertEqual(b.verify(folder), b.verify(downloaded))
        self.assertEqual((downloaded / "umami.dump").read_bytes(), b"example")

    def test_missing_analytics_fails(self):
        folder = self.make_batch(True)
        (folder / "umami.dump").unlink()
        with self.assertRaises(ValueError):
            b.send(self.store, folder)
        self.assertFalse(self.store.mirror.exists())

    def test_production_cannot_silently_fall_back(self):
        with patch.object(b, "config", return_value={"BACKUP_REQUIRE_COS": "1"}), \
                patch.object(b, "capture") as capture, redirect_stderr(io.StringIO()):
            self.assertEqual(b.main(["create", "--out", str(self.out)]), 1)
            capture.assert_not_called()

    def test_bad_remote_readback_aborts_before_manifest(self):
        folder = self.make_batch()
        with patch.object(self.store, "get", side_effect=lambda _, n, p: p.write_bytes(b"bad")):
            with self.assertRaises(ValueError):
                b.send(self.store, folder)
        self.assertFalse((self.store.mirror / self.batch / b.MANIFEST).exists())

    def test_corrupt_download_not_published(self):
        b.send(self.store, self.make_batch())
        (self.store.mirror / self.batch / "halo.dump").write_bytes(b"wrong")
        with self.assertRaises(ValueError):
            b.fetch(self.store, self.batch, self.root / "download")
        self.assertFalse((self.root / "download" / self.batch).exists())

    def test_bad_remote_manifest(self):
        folder = self.make_batch()
        doc = b.verify(folder)
        doc["sha256"]["../escape"] = "bad"
        b.write_json(folder / b.MANIFEST, doc)
        with self.assertRaises(ValueError):
            b.verify(folder)
        with self.assertRaises(ValueError):
            b.fetch(self.store, "../x", self.root)

    def test_retention_and_watchdog(self):
        folder = self.make_batch()
        other = self.out / "manual"
        other.mkdir()
        later = self.now + timedelta(days=31)
        b.prune(self.out, 30, later)
        self.assertTrue(folder.exists())  # failed upload is not disposable
        (folder / "complete").write_text("mirror", encoding="utf-8")
        self.assertEqual(b.check_age(self.out, "mirror", 20, self.now), folder)
        for mode, at in (("cos", self.now), ("mirror", self.now + timedelta(hours=21))):
            with self.assertRaises(ValueError):
                b.check_age(self.out, mode, 20, at)
        b.prune(self.out, 30, later)
        self.assertFalse(folder.exists())
        self.assertTrue(other.exists())

    def test_safe_extraction(self):
        for i, name in enumerate(("../escape", "halo2/../escape", "artalk/link")):
            with tarfile.open(self.root / "test.tar.gz", "w:gz") as tar:
                member = tarfile.TarInfo(name)
                if i == 2:
                    member.type = tarfile.SYMTYPE
                    member.linkname = "/"
                tar.addfile(member)
            with self.assertRaises(ValueError):
                extract(self.root / "test.tar.gz", self.root / str(i))

    def test_live_wal_comment_and_attachment(self):
        for name in ("halo2/themes", "halo2/plugins", "halo2/attachments", "artalk"):
            (self.root / name).mkdir(parents=True)
        (self.root / "artalk/artalk.yml").write_bytes(b"conf")
        (self.root / "halo2/attachments/test.png").write_bytes(b"fixture")
        db = sqlite3.connect(self.root / "artalk/artalk.db")
        self.addCleanup(db.close)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE comments (id INTEGER PRIMARY KEY, content TEXT)")
        db.execute("INSERT INTO comments VALUES (1, 'hello')")
        db.commit()
        db.execute("INSERT INTO comments VALUES (2, 'uncommitted')")
        self.out.mkdir()
        self.assertEqual(b.archive(self.out, self.root), 1)
        dest = self.root / "restored"
        extract(self.out / "site.tar.gz", dest)
        self.assertFalse((dest / "artalk/artalk.db-wal").exists())
        clone = sqlite3.connect(dest / "artalk/artalk.db")
        self.addCleanup(clone.close)
        self.assertEqual(clone.execute("SELECT content FROM comments").fetchall(), [("hello",)])
        self.assertEqual((dest / "halo2/attachments/test.png").read_bytes(), b"fixture")

    def test_webhooks_on_upload_failure_and_missed_run(self):
        received = []

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"])))["text"])
                self.send_response(204)
                self.end_headers()

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Receiver)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.shutdown)
        cfg = {"BACKUP_WEBHOOK": f"http://127.0.0.1:{server.server_port}/notify"}
        args = ["--out", str(self.out), "--mirror", str(self.store.mirror)]
        with patch.object(b, "config", return_value=cfg), redirect_stderr(io.StringIO()):
            with patch.object(b, "capture"), patch.object(b, "send", side_effect=OSError("secret")):
                self.assertEqual(b.main(["create", *args]), 1)
            self.assertEqual(b.main(["check", *args]), 1)
        self.assertEqual(len(received), 2)
        self.assertIn("create failed", received[0])
        self.assertIn("check failed", received[1])
        self.assertNotIn("secret", "".join(received))
        self.assertFalse(list(self.out.glob("*/complete")))


if __name__ == "__main__":
    unittest.main()
