"""config.toml and subs/*.toml."""
import os
import pathlib
import re
import tomllib
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .timeparse import HOURS, TimeError, parse_duration, system_zone

APP = "agent-notification-manager"
TARGET = re.compile(r"(bb|herdr|tmux|a2a):(\S.*)")


class ConfigError(ValueError):
    pass


def config_dir():
    return pathlib.Path(os.environ.get("NOTIFY_CONFIG_DIR") or pathlib.Path.home() / ".config" / APP)


def state_dir():
    return pathlib.Path(os.environ.get("NOTIFY_STATE_DIR") or pathlib.Path.home() / ".local/state" / APP)


@dataclass
class A2A:
    url: str
    token_file: str = ""
    context: str = ""


@dataclass
class Config:
    timezone: str = field(default_factory=system_zone)
    active: str = ""
    repeat_every: int = 900
    repeats: int = 3
    a2a: dict = field(default_factory=dict)


@dataclass
class Sub:
    name: str
    to: str
    command: list
    timezone: str
    active: str = ""
    shadow: bool = False
    cwd: str = ""
    every: int = 300
    timeout: int = 60


def _read(path):
    try:
        return tomllib.loads(path.read_text())
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path.name}: {e}") from None


def _only(d, allowed, where):
    extra = sorted(set(d) - set(allowed))
    if extra:
        raise ConfigError(f"{where}: unknown setting '{extra[0]}' (known: {', '.join(allowed)})")


def _typed(d, key, kind, default, where):
    v = d.get(key, default)
    if not isinstance(v, kind) or (kind is int and isinstance(v, bool)):
        raise ConfigError(f"{where}: '{key}' has the wrong type")
    return v


def _zone(v, where):
    try:
        ZoneInfo(v)
    except Exception:
        raise ConfigError(f"{where}: unknown timezone '{v}' (example: Europe/Berlin)") from None
    return v


def _hours(v, where):
    if v and (not HOURS.fullmatch(v) or v[:5] == v[6:]):
        raise ConfigError(f"{where}: bad active hours '{v}' (example: 09:00-23:00)")
    return v


def _duration(d, key, default, low, where):
    try:
        v = parse_duration(_typed(d, key, str, default, where))
    except TimeError as e:
        raise ConfigError(f"{where}: {key}: {e}") from None
    if v < low:
        raise ConfigError(f"{where}: {key} must be at least {low}s")
    return v


def load_config(base=None):
    path = (base or config_dir()) / "config.toml"
    if not path.exists():
        return Config()
    d, w = _read(path), "config.toml"
    _only(d, ("timezone", "active", "repeat_every", "repeats", "a2a"), w)
    c = Config(timezone=_zone(_typed(d, "timezone", str, system_zone(), w), w),
               active=_hours(_typed(d, "active", str, "", w), w),
               repeat_every=_duration(d, "repeat_every", "15m", 60, w),
               repeats=_typed(d, "repeats", int, 3, w))
    if not 0 <= c.repeats <= 100:
        raise ConfigError(f"{w}: repeats must be 0 to 100")
    for name, a in _typed(d, "a2a", dict, {}, w).items():
        w2 = f"{w} [a2a.{name}]"
        if not isinstance(a, dict):
            raise ConfigError(f"{w2}: must be a table")
        _only(a, ("url", "token_file", "context"), w2)
        try:
            u = urlsplit(_typed(a, "url", str, "", w2))
            u.port
        except ValueError as e:
            raise ConfigError(f"{w2}: bad url: {e}") from None
        if not u.hostname or not (u.scheme == "https" or (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1"))):
            raise ConfigError(f"{w2}: url must be https:// (http only for localhost)")
        if u.path not in ("", "/") and not u.path.endswith(".json"):
            raise ConfigError(f"{w2}: url must be the host (https://agent.example.com) or the full address of its card (….json)")
        c.a2a[name] = A2A(a["url"], _typed(a, "token_file", str, "", w2), _typed(a, "context", str, "", w2))
    return c


def check_target(to, cfg, where="target"):
    m = TARGET.fullmatch(to or "")
    if not m:
        raise ConfigError(f"{where}: bad address '{to}' (bb:<thread id>, herdr:<session>, tmux:<session>, a2a:<name>)")
    if m[1] == "a2a" and m[2] not in cfg.a2a:
        raise ConfigError(f"{where}: no [a2a.{m[2]}] in config.toml")
    return to


def _sub(path, cfg):
    d, w = _read(path), path.name
    _only(d, ("to", "timezone", "active", "shadow", "source"), w)
    s = _typed(d, "source", dict, {}, w)
    if not s:
        raise ConfigError(f"{w}: [source] with a command is required")
    _only(s, ("command", "cwd", "every", "timeout"), f"{w} [source]")
    cmd = s.get("command")
    if not (isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd)):
        raise ConfigError(f'{w}: command must be a list: ["python3", "/path/due.py"]')
    return Sub(name=path.stem, to=check_target(_typed(d, "to", str, "", w), cfg, w), command=cmd,
               timezone=_zone(_typed(d, "timezone", str, cfg.timezone, w), w),
               active=_hours(_typed(d, "active", str, cfg.active, w), w),
               shadow=_typed(d, "shadow", bool, False, w),
               cwd=os.path.expanduser(_typed(s, "cwd", str, str(path.parent), w)),
               every=_duration(s, "every", "5m", 10, w), timeout=_duration(s, "timeout", "60s", 1, w))


def load_subs(base, cfg):
    """→ ({name: Sub}, {name: error}); a broken file never affects the others."""
    subs, errors = {}, {}
    for path in sorted(((base or config_dir()) / "subs").glob("*.toml")):
        try:
            subs[path.stem] = _sub(path, cfg)
        except Exception as e:          # whatever is wrong with one file, the others work
            errors[path.stem] = str(e)
    return subs, errors
