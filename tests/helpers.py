import pathlib
import sys
import tempfile
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from agent_notification_manager.config import Config  # noqa: E402
from agent_notification_manager.engine import Engine  # noqa: E402
from agent_notification_manager.store import Store  # noqa: E402

UTC = ZoneInfo("UTC")
MIN, HOUR, DAY = 60, 3600, 86400


def at(text, tz="UTC"):
    """'2030-01-10 18:00' → epoch seconds"""
    return int(datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(tz)).timestamp())


class EngineCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = pathlib.Path(self.dir.name) / "state.db"
        self.store = Store(self.path)
        self.addCleanup(lambda: self.store.close())
        self.cfg = Config(timezone="UTC")
        self.engine = Engine(self.store, self.cfg, {})
        self.sent = []

    def tick(self, now, ok=True, error="boom"):
        """One service cycle: everything due is delivered at once. Returns the messages."""
        out = []
        for batch in self.engine.due(now, busy=set()):
            out.append(batch.message)
            self.engine.finish(batch, ok, "" if ok else error, now)
        self.sent += out
        return out

    def state(self, item_id):
        return self.store.get(item_id)["state"]
