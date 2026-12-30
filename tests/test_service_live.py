"""The real process and the real command, with a fake `bb`."""
import json
import os
import pathlib
import plistlib
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from helpers import ROOT
from agent_notification_manager import service

BB = """#!/bin/sh
[ "$2" = show ] && exit 0
case "$3" in *slow*) sleep 30;; esac
case "$3" in *dead*) echo "no such thread" >&2; exit 1;; esac
{ echo "TO $3"; cat; echo; } >> "$BB_LOG"
"""


class Live(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        self.d = pathlib.Path(d.name)
        (self.d / "bin").mkdir(), (self.d / "cfg/subs").mkdir(parents=True)
        (self.d / "bin/bb").write_text(BB), (self.d / "bin/bb").chmod(0o755)
        (self.d / "cfg/config.toml").write_text('timezone="Europe/Moscow"\n')
        self.log = self.d / "bb.log"
        self.log.write_text("")
        self.env = {"PATH": f"{self.d}/bin:{os.path.dirname(sys.executable)}:/usr/bin:/bin", "HOME": str(self.d), "BB_LOG": str(self.log),
                    "NOTIFY_CONFIG_DIR": str(self.d / "cfg"), "NOTIFY_STATE_DIR": str(self.d / "state"), "BB_THREAD_ID": "thr_me",
                    "NOTIFY_PYTHON": sys.executable}
        self.p = None
        self.addCleanup(self.stop)

    def notify(self, *a, ok=True, **env):
        r = subprocess.run([ROOT / "bin/notify", *a], env=self.env | env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode == 0, ok, r.stdout + r.stderr)
        return r.stdout + r.stderr

    def start(self):
        self.p = subprocess.Popen([ROOT / "bin/notify", "service", "run"], env=self.env, stderr=subprocess.PIPE, text=True)
        self.wait(lambda: "running, version" in subprocess.run([ROOT / "bin/notify", "status"], env=self.env, capture_output=True, text=True).stdout)

    def stop(self, sig=signal.SIGTERM):
        if self.p:
            self.p.send_signal(sig)
            err = self.p.communicate(timeout=10)[1]
            self.p = None
            return err

    def wait(self, cond, seconds=12):
        end = time.monotonic() + seconds
        while not (r := cond()):
            self.assertLess(time.monotonic(), end, "timed out; bb log:\n" + self.log.read_text())
            time.sleep(0.1)
        return r

    def items(self):
        return {i["id"]: i for i in json.loads(self.notify("list", "--all", "--json"))["items"]}

    def test_promise_from_start_to_done(self):
        self.start()
        out = self.notify("add", "--in", "1s", 'say "hi" $(id)')
        i = out.split(":")[0]
        self.assertNotIn("WARNING", out)
        self.assertIn("Europe/Moscow", out)
        self.wait(lambda: i in self.log.read_text())
        self.assertIn('TO thr_me\n[notify ', self.log.read_text())
        self.assertIn('"say "hi" $(id)"', self.log.read_text())
        self.wait(lambda: self.items()[i]["state"] == "awaiting")
        self.assertIn("WAITING", self.notify("list"))
        self.assertIn("done", self.notify("done", i, "all", "good"))
        self.assertIn("already", self.notify("done", i))
        self.assertIn("nothing planned", self.notify("list"))
        self.assertIn("no such id", self.notify("done", "zzz", ok=False))

    def test_saved_while_down_and_delivered_after_kill(self):
        out = self.notify("add", "--in", "1s", "first")
        self.assertIn("WARNING", out)
        self.assertIn("NOT RUNNING", self.notify("status", ok=False))
        self.start()
        self.wait(lambda: "first" in self.log.read_text())
        self.stop(signal.SIGKILL)
        self.notify("add", "--in", "1s", "second")
        self.start()
        self.wait(lambda: "second" in self.log.read_text())

    def test_hung_and_dead_targets_do_not_block_others(self):
        self.start()
        self.notify("add", "--in", "1s", "--to", "bb:slow", "a")
        self.notify("add", "--in", "1s", "--to", "bb:dead", "b")
        self.notify("add", "--in", "2s", "c")
        self.wait(lambda: '"c"' in self.log.read_text())
        self.wait(lambda: "no such thread" in self.notify("status"))
        t = time.monotonic()
        self.stop()
        self.assertLess(time.monotonic() - t, 5)

    def test_only_one_service(self):
        self.start()
        r = subprocess.run([ROOT / "bin/notify", "service", "run"], env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 1)
        self.assertIn("already running", r.stderr)

    def test_source_is_picked_up_and_broken_one_reported(self):
        self.start()
        (self.d / "due.py").write_text('print(\'{"key": "k", "text": "ping"}\')')
        (self.d / "cfg/subs/ci.toml").write_text(
            f'to = "bb:thr_s"\n[source]\ncommand = [{json.dumps(sys.executable)}, "{self.d}/due.py"]\n')
        (self.d / "cfg/subs/bad.toml").write_text("to=1")
        self.wait(lambda: "ping" in self.log.read_text())
        self.assertIn("BROKEN subscription bad.toml", self.notify("status"))
        self.assertIn("already sent", self.notify("source", "test", "ci"))
        self.assertEqual(self.log.read_text().count("ping"), 1)
        self.assertNotIn("ping", self.stop())       # texts never reach the log

    def test_broken_config_keeps_the_service_alive(self):
        self.start()
        self.notify("add", "--in", "7s", "x")
        (self.d / "cfg/config.toml").write_text("oops")
        self.wait(lambda: '"x"' in self.log.read_text(), 15)
        self.assertIn("config.toml", self.notify("list", ok=False))

    def test_usage_errors(self):
        for args, word in ((("add", "--at", "2020-01-01T10:00", "x"), "past"), (("add", "--in", "5m", " "), "empty"),
                           (("add", "--in", "5m", "--to", "mail:x", "x"), "bad address"),
                           (("quiet", "--from", "2090-01-02T10:00", "--until", "2090-01-01T10:00"), "before")):
            self.assertIn(word, self.notify(*args, ok=False))
        self.assertIn("--to", self.notify("add", "--in", "5m", "x", ok=False, BB_THREAD_ID=""))

    def test_quiet_over_midnight(self):
        out = self.notify("quiet", "--from", "2090-01-01T22:00", "--until", "07:00", "sleep")
        self.assertIn("2090-01-02 07:00", out)
        self.assertIn("quiet", self.notify("list"))
        self.assertIn("cancelled", self.notify("cancel", out.split(":")[0]))


class Units(unittest.TestCase):
    def test_systemd_escaping(self):
        with mock.patch.dict(os.environ, {"NOTIFY_STATE_DIR": '/a b/50%/"x"'}):
            u = service.systemd_unit()
        self.assertIn('Environment="NOTIFY_STATE_DIR=/a b/50%%/\\"x\\""', u)
        self.assertIn("Restart=always", u)

    def test_plist(self):
        d = plistlib.loads(service.launchd_plist().encode())
        self.assertTrue(d["KeepAlive"] and d["RunAtLoad"])
        self.assertIn("/opt/homebrew/bin", d["EnvironmentVariables"]["PATH"])


if __name__ == "__main__":
    unittest.main()
