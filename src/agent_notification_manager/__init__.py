"""agent-notification-manager: wakes coding agents when something is due."""
import pathlib

_root = pathlib.Path(__file__).resolve().parents[2]
try:
    __version__ = (_root / "VERSION").read_text().strip()
except OSError:
    __version__ = "unknown"
