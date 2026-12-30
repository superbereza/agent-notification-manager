import os
import pathlib
import sys
import time
import unittest

from helpers import at, EngineCase, DAY
from agent_notification_manager.config import Sub
from agent_notification_manager.sources import ingest, run_source, source_failed, source_ok

NOW = at("2030-01-10 14:20")


def sub(code, **kw):
    return Sub(**{**dict(name="ci", to="bb:thr_1", command=[sys.executable, "-c", code], timezone="Europe/Moscow",
                         cwd="/", timeout=5), **kw})


class Run(unittest.TestCase):
    def test_events_and_environment(self):
        code = ('import os,json;print(json.dumps({"key":"k","text":os.environ["NOTIFY_NOW"]+os.environ["NOTIFY_SUB"]}));print();'
                'print(\'{"key":"p","text":"t","urgent":true,"promise":true}\')')
        events, err = run_source(sub(code), NOW)
        self.assertEqual(err, "")
        self.assertEqual(events, [dict(key="k", text="2030-01-10T17:20:00+03:00ci", urgent=False, promise=False),
                                  dict(key="p", text="t", urgent=True, promise=True)])

    def test_silence(self):
        self.assertEqual(run_source(sub("pass"), NOW), ([], ""))

    def test_errors_take_nothing(self):
        ok = 'print(\'{"key":"k","text":"t"}\');'
        for code, word in ((ok + "import sys;sys.stderr.write('oops');sys.exit(3)", "exit code 3.*oops"),
                           (ok + "print('nope')", "line 2"), (ok + "print('[1]')", "line 2"),
                           ("print('{\"key\":\"k\"}')", "text"), ("print('{\"key\":\"\",\"text\":\"t\"}')", "key"),
                           ("print('{\"key\":\"k\",\"text\":\"t\",\"urgent\":\"yes\"}')", "urgent"),
                           ("print('{\"key\":\"k\",\"text\":\"t\",\"Urgent\":true}')", "Urgent"),
                           ("print('x'*2000000)", "too much")):
            events, err = run_source(sub(code), NOW)
            self.assertEqual(events, [], code)
            self.assertRegex(err, word)

    def test_text_is_made_safe_for_storage_and_terminals(self):
        events, err = run_source(sub(r"""print('{"key":"k\\ud83d","text":"a \\ud83d\\u001b[201~\\u0003\\rb\\n\\tc"}')"""), NOW)
        self.assertEqual(err, "")
        self.assertEqual((events[0]["key"], events[0]["text"]), ("k\ufffd", "a \ufffd[201~\nb\n\tc"))

    def test_endless_output_is_stopped_early(self):
        t = time.monotonic()
        self.assertIn("too much", run_source(sub("", command=["yes"], timeout=20), NOW)[1])
        self.assertLess(time.monotonic() - t, 5)

    def test_own_python_path_is_not_passed_on(self):
        with __import__("unittest.mock").mock.patch.dict(os.environ, {"PYTHONPATH": "/x"}):
            self.assertEqual(run_source(sub("import os;assert 'PYTHONPATH' not in os.environ"), NOW), ([], ""))

    def test_slow_program_start_does_not_block_others(self):
        import subprocess, threading
        from unittest import mock
        real = subprocess.Popen
        def popen(argv, **kw):
            if argv == ["slow"]:
                time.sleep(2)
                raise OSError("x")
            return real(argv, **kw)
        with mock.patch("subprocess.Popen", popen):
            th = threading.Thread(target=run_source, args=(sub("", command=["slow"]), NOW))
            th.start(), time.sleep(0.1)
            t = time.monotonic()
            run_source(sub("", command=["true"]), NOW)
            self.assertLess(time.monotonic() - t, 1)
            th.join()

    def test_missing_program_and_folder(self):
        self.assertIn("/no/such", run_source(sub("", command=["/no/such"]), NOW)[1])
        self.assertIn("/no/dir", run_source(sub("", cwd="/no/dir"), NOW)[1])

    def test_timeout_kills_the_whole_group(self):
        flag = pathlib.Path(self.enterContext(__import__("tempfile").TemporaryDirectory())) / "pid"
        code = f"import subprocess;p=subprocess.Popen(['sleep','60']);open({str(flag)!r},'w').write(str(p.pid));p.wait()"
        t = time.monotonic()
        _, err = run_source(sub(code, timeout=1), NOW)
        self.assertLess(time.monotonic() - t, 4)
        self.assertIn("1s", err)
        time.sleep(0.3)
        pid = int(flag.read_text())
        alive = os.popen(f"ps -o stat= -p {pid}").read().strip()
        self.assertTrue(alive == "" or alive.startswith("Z"), alive)

    def test_child_holding_output_open_does_not_hang(self):
        t = time.monotonic()
        self.assertEqual(run_source(sub("import subprocess;subprocess.Popen(['sleep','4'])"), NOW), ([], ""))
        self.assertLess(time.monotonic() - t, 3)


class Ingest(EngineCase):
    ev = dict(key="k", text="deploy failed", urgent=False, promise=False)

    def setUp(self):
        super().setUp()
        self.shadow = []

    def put(self, events, now=NOW, **kw):
        return ingest(self.store, sub("", **kw), events, now, self.shadow.append)

    def test_a_key_is_delivered_once(self):
        self.put([self.ev, self.ev])
        self.put([self.ev], NOW + 300)
        [m] = self.tick(NOW + 300)
        self.assertEqual(m.count("deploy failed"), 1)
        self.assertIn("(from source ci)", m)
        self.put([self.ev], NOW + 600)
        self.assertEqual(self.tick(NOW + 600), [])

    def test_key_that_is_still_reported_is_never_forgotten(self):
        for d in range(0, 200, 10):
            self.put([self.ev], NOW + d * DAY)
            self.store.purge(NOW + d * DAY)
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM seen").fetchone()[0], 1)
        self.assertEqual(len(self.store.open_items()), 1)

    def test_promise_event_repeats(self):
        self.put([{**self.ev, "promise": True}])
        [m] = self.tick(NOW)
        self.assertIn("notify done", m)
        self.assertEqual(len(self.tick(NOW + 900)), 1)

    def test_shadow_uses_up_keys(self):
        self.put([self.ev], shadow=True)
        self.assertEqual((len(self.shadow), self.store.open_items()), (1, []))
        self.put([self.ev])
        self.assertEqual(self.store.open_items(), [])

    def test_subscription_hours(self):
        s = sub("", active="09:00-17:00")          # Moscow; NOW is 17:20 there
        self.engine.subs = {"ci": s}
        ingest(self.store, s, [self.ev], NOW, None)
        self.assertEqual(self.tick(NOW), [])
        self.assertEqual(len(self.tick(at("2030-01-11 06:00"))), 1)

    def test_three_failures_give_one_message(self):
        s = sub("")
        for k in range(6):
            source_failed(self.store, s, "exit code 1", NOW + k, self.shadow.append)
        msgs = self.tick(NOW + 10)
        self.assertEqual(len(msgs), 1)
        self.assertIn("exit code 1", msgs[0])
        source_ok(self.store, s)
        for k in range(3):
            source_failed(self.store, s, "again", NOW + 20 + k, self.shadow.append)
        self.assertEqual(len(self.tick(NOW + 30)), 1)


if __name__ == "__main__":
    unittest.main()
