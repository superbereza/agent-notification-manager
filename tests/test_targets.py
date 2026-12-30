import json
import os
import pathlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

import helpers  # noqa: F401
from agent_notification_manager import targets
from agent_notification_manager.a2a import send as a2a_send
from agent_notification_manager.config import A2A, Config

FAKE = """#!/bin/sh
echo "$(basename "$0") $*" >> "$LOG"
case "$(basename "$0") $1 $2" in
  "herdr agent list") echo '{"result":{"agents":[{"name":"rev","pane_id":"w1:p1"},{"name":null,"pane_id":"w1:p2"}]}}'; exit 0;;
  "agent-sessions version ") echo "agent-sessions ${AS_VERSION:-1.12.0}"; exit 0;;
  "tmux display-message "*) echo "cc—demo"; exit 0;;
  "tmux has-session "*) exit 0;;
esac
cat >> "$LOG"
[ -z "$FAIL" ] || { echo "$FAIL" >&2; exit 1; }
"""


class Commands(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.d = pathlib.Path(d.name)
        for n in ("bb", "herdr", "agent-sessions", "tmux"):
            (self.d / n).write_text(FAKE)
            (self.d / n).chmod(0o755)
        self.log = self.d / "log"
        env = {"PATH": f"{self.d}:/usr/bin:/bin", "LOG": str(self.log)}
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def send(self, to, text='hi "x" $(id)\nline'):
        return targets.deliver(to, text, "m1", Config(timezone="UTC"))

    def test_bb(self):
        self.assertEqual(self.send("bb:thr_1"), "")
        self.assertEqual(self.log.read_text(),
                         'bb thread tell thr_1 --mode steer-if-supported --message-file -\nhi "x" $(id)\nline')

    def test_old_bb_without_the_gentle_mode(self):
        (self.d / "bb").write_text("""#!/bin/sh
echo "bb $*" >> "$LOG"
case "$*" in *steer-if-supported*) echo "Error: Invalid message mode 'steer-if-supported'. Expected 'queue', 'steer', or 'auto'." >&2; exit 1;; esac
cat >> "$LOG"
""")
        self.assertEqual(self.send("bb:thr_1", "hi"), "")
        self.assertTrue(self.log.read_text().endswith("bb thread tell thr_1 --mode auto --message-file -\nhi"))

    def test_failure_is_reported(self):
        os.environ["FAIL"] = "thread not found"
        self.assertIn("thread not found", self.send("bb:thr_1"))

    def test_herdr(self):
        self.assertEqual(self.send("herdr:rev"), "")
        self.assertIn("agent-sessions send --raw --backend herdr --file - rev\nhi", self.log.read_text())

    def test_herdr_without_a_live_named_agent_is_not_typed_into(self):
        self.assertIn("gone", self.send("herdr:gone"))
        self.assertNotIn("send", self.log.read_text())

    def test_tmux(self):
        self.assertEqual(self.send("tmux:cc—demo"), "")
        self.assertIn("--backend tmux --file - cc—demo\n", self.log.read_text())

    def test_tmux_refuses_unsafe(self):
        self.assertIn("Claude", self.send("tmux:goose—demo"))
        os.environ["AS_VERSION"] = "1.11.0"
        self.assertIn("1.12.0", self.send("tmux:cc—demo"))
        self.assertNotIn("send", self.log.read_text())

    def test_missing_program(self):
        os.environ["PATH"] = "/nowhere"
        self.assertIn("bb", self.send("bb:thr_1"))

    def test_current_session(self):
        self.assertIsNone(targets.current())
        os.environ["TMUX"], os.environ["TMUX_PANE"] = "/tmp/x,1,0", "%1"
        self.assertEqual(targets.current(), "tmux:cc—demo")
        os.environ["HERDR_PANE_ID"] = "w1:p1"
        self.assertEqual(targets.current(), "herdr:rev")
        os.environ["HERDR_PANE_ID"] = "w1:p2"
        with self.assertRaisesRegex(ValueError, "--to"):
            targets.current()
        os.environ["BB_THREAD_ID"] = "thr_9"
        self.assertEqual(targets.current(), "bb:thr_9")


class Agent(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, body, code=200, **headers):
        self.send_response(code)
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def do_GET(self):
        self.server.gets.append((self.path, dict(self.headers)))
        if self.server.redirect:
            return self.reply({}, 302, Location=self.server.redirect)
        self.reply(self.server.card)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.posts.append((self.path, dict(self.headers), body))
        self.reply(*self.server.answer)


class Protocol(unittest.TestCase):
    def setUp(self):
        self.s = HTTPServer(("127.0.0.1", 0), Agent)
        self.base = f"http://127.0.0.1:{self.s.server_port}"
        self.s.gets, self.s.posts, self.s.redirect = [], [], ""
        self.s.card = {"name": "x", "supportedInterfaces": [
            {"url": self.base + "/grpc", "protocolBinding": "GRPC", "protocolVersion": "1.0"},
            {"url": self.base + "/rpc", "protocolBinding": "JSONRPC", "protocolVersion": "1.0", "tenant": "t1"}]}
        self.s.answer = ({"jsonrpc": "2.0", "id": 1, "result": {"task": {"id": "1", "status": {"state": "TASK_STATE_WORKING"}}}},)
        threading.Thread(target=self.s.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.s.server_close)
        self.addCleanup(self.s.shutdown)
        tok = tempfile.NamedTemporaryFile("w", suffix="tok")
        self.addCleanup(tok.close)
        tok.write("secret\n"), tok.flush()
        self.peer = A2A(self.base, tok.name, "ctx")

    def test_send(self):
        self.assertEqual(a2a_send(self.peer, "wake up", "m-1"), "")
        self.assertEqual(self.s.gets[0][0], "/.well-known/agent-card.json")
        path, headers, body = self.s.posts[0]
        self.assertEqual((path, headers["A2A-Version"], headers["Authorization"]), ("/rpc", "1.0", "Bearer secret"))
        self.assertEqual(body["method"], "SendMessage")
        self.assertEqual(body["params"], {"tenant": "t1", "configuration": {"returnImmediately": True}, "message": {
            "messageId": "m-1", "contextId": "ctx", "role": "ROLE_USER", "parts": [{"text": "wake up"}]}})

    def test_direct_message_answer(self):
        self.s.answer = ({"jsonrpc": "2.0", "id": 1, "result": {"message": {"role": "ROLE_AGENT", "parts": []}}},)
        self.assertEqual(a2a_send(self.peer, "x", "m"), "")

    def test_refusals(self):
        for answer, word in ((({"jsonrpc": "2.0", "id": 1, "error": {"code": -1, "message": "nope"}},), "nope"),
                             (({"result": {"task": {"status": {"state": "TASK_STATE_REJECTED"}}}},), "REJECTED"),
                             (({}, 401), "401"), (({"result": {}},), "answer"), (([1],), "answer")):
            self.s.answer = answer
            self.assertIn(word, a2a_send(self.peer, "x", "m"))

    def test_token_never_leaves_the_configured_host(self):
        self.s.card["supportedInterfaces"][1]["url"] = "https://evil.example.com/rpc"
        self.assertIn("another host", a2a_send(self.peer, "x", "m"))
        self.s.redirect = "https://evil.example.com/"
        self.assertIn("302", a2a_send(self.peer, "x", "m"))

    def test_bad_token_file_is_not_quoted(self):
        for content in ("SECRET1\nsecond", "SECRET1 x", "SECRET1\x00", ""):
            pathlib.Path(self.peer.token_file).write_text(content)
            err = a2a_send(self.peer, "x", "m")
            self.assertIn("token", err)
            self.assertNotIn("SECRET1", err)

    def test_unsupported_and_down(self):
        self.s.card = {"url": self.base, "protocolVersion": "0.3.0"}
        self.assertIn("1.x", a2a_send(self.peer, "x", "m"))
        self.assertNotEqual(a2a_send(A2A("http://127.0.0.1:1"), "x", "m"), "")


if __name__ == "__main__":
    unittest.main()
