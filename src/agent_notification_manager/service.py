"""Install the background service: systemd user unit on Linux, LaunchAgent on macOS."""
import os
import pathlib
import plistlib
import re
import shutil
import subprocess
import sys
import time

from . import __version__
from .config import APP, _zone, config_dir, load_config, state_dir

LABEL = "io.github.superbereza." + APP
VERSION = re.compile(r"\d+\.\d+")
TOOLS = ("bb", "agent-sessions", "herdr", "tmux")


class ServiceError(Exception):
    pass


def share_dir():
    return pathlib.Path(os.environ.get("NOTIFY_SHARE_DIR") or pathlib.Path.home() / ".local/share" / APP)


def unit_path():
    if sys.platform == "darwin":
        return pathlib.Path.home() / "Library/LaunchAgents" / f"{LABEL}.plist"
    return pathlib.Path(os.environ.get("XDG_CONFIG_HOME") or pathlib.Path.home() / ".config") / "systemd/user" / f"{APP}.service"


def service_env():
    """A service gets almost no PATH, and the delivery tools live in the user's own folders."""
    # bb updates itself in its own folder and keeps this launcher pointed at the current version;
    # a `bb` elsewhere on PATH may be much older than the running app
    launcher = pathlib.Path(os.environ.get("BB_DATA_DIR") or pathlib.Path.home() / ".bb") / "bin"
    dirs = [str(launcher)] if (launcher / "bb").exists() else []
    for tool in TOOLS:
        found = [d for d in os.environ.get("PATH", "").split(":") if d.startswith("/") and shutil.which(tool, path=d)]
        # a folder with a version in its name disappears with the next update; take it only if there is no other
        dirs += [d for d in found if not VERSION.search(d)] or found[:1]
    home = str(pathlib.Path.home())
    dirs += [f"{home}/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    env = {"PATH": ":".join(dict.fromkeys(dirs)), "PYTHONPATH": str(share_dir() / "current/src")}
    keep = ("NOTIFY_CONFIG_DIR", "NOTIFY_STATE_DIR", "NOTIFY_SHARE_DIR", "TMUX_TMPDIR")
    return env | {k: os.environ[k] for k in keep if os.environ.get(k)}


def command():
    # not a project's virtualenv, which may be deleted
    python = sys.executable if sys.prefix == sys.base_prefix else getattr(sys, "_base_executable", sys.executable)
    return [python, "-P", "-m", "agent_notification_manager", "service", "run"]


def systemd_unit():
    def q(s):
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
    env = "\n".join("Environment=" + q(f"{k}={v}") for k, v in service_env().items())
    return f"""[Unit]
Description=Wakes coding agents when something is due (notify)
StartLimitIntervalSec=0

[Service]
ExecStart={' '.join(q(c).replace('$', '$$') for c in command())}
{env}
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
"""


def launchd_plist():
    log = str(state_dir() / "service.log")
    return plistlib.dumps({"Label": LABEL, "ProgramArguments": command(), "EnvironmentVariables": service_env(),
                           "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 5, "ProcessType": "Background",
                           "StandardOutPath": log, "StandardErrorPath": log}).decode()


def _sh(*argv, check=True):
    try:
        r = subprocess.run(argv, capture_output=True, text=True)
    except FileNotFoundError:
        raise ServiceError(f"{argv[0]} not found: this system is not supported") from None
    if check and r.returncode:
        raise ServiceError(f"{' '.join(argv[:3])}: {(r.stderr or r.stdout).strip()}")
    return r


def _domain():
    gui = f"gui/{os.getuid()}"          # absent when nobody is logged in on the screen (ssh only)
    return gui if _sh("launchctl", "print", gui, check=False).returncode == 0 else f"user/{os.getuid()}"


def _stop():
    if sys.platform == "darwin":
        for d in (f"gui/{os.getuid()}", f"user/{os.getuid()}"):
            _sh("launchctl", "bootout", f"{d}/{LABEL}", check=False)
    else:
        _sh("systemctl", "--user", "disable", "--now", f"{APP}.service", check=False)


def _start():
    if sys.platform == "darwin":
        for attempt in range(10):       # bootout returns before the old job is really gone
            r = _sh("launchctl", "bootstrap", _domain(), str(unit_path()), check=attempt == 9)
            if r.returncode == 0:
                return
            time.sleep(0.5)
    else:
        _sh("systemctl", "--user", "daemon-reload")
        _sh("systemctl", "--user", "enable", f"{APP}.service")
        _sh("systemctl", "--user", "restart", f"{APP}.service")


def _source_root():
    return pathlib.Path(__file__).resolve().parents[2]


def _own_versions():
    share = share_dir()
    return [d for d in (share.iterdir() if share.is_dir() else ()) if not d.is_symlink() and re.fullmatch(r"\d+\.\d+\.\d+", d.name)
            and (d / "src/agent_notification_manager").is_dir()]


def _stage():
    """Copy the code next to the running one. → the copy, or None when this already is the installed one."""
    src, tmp = _source_root(), share_dir() / ".new"
    if src == (share_dir() / __version__).resolve():
        return None
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    shutil.copytree(src / "src", tmp / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(src / "bin", tmp / "bin")
    shutil.copy(src / "VERSION", tmp / "VERSION")
    return tmp


def _switch(tmp):
    share, dest = share_dir(), share_dir() / __version__
    if tmp:
        shutil.rmtree(dest, ignore_errors=True)
        tmp.rename(dest)
    link = share / ".current"
    link.unlink(missing_ok=True)
    link.symlink_to(dest.name)
    link.replace(share / "current")
    for old in _own_versions():
        if old != dest:
            shutil.rmtree(old, ignore_errors=True)


def _remove_code():
    for d in _own_versions():
        shutil.rmtree(d, ignore_errors=True)
    (share_dir() / "current").unlink(missing_ok=True)
    try:
        share_dir().rmdir()             # only if nothing else is there
    except OSError:
        pass


def _link_command():
    link, want = pathlib.Path.home() / ".local/bin/notify", share_dir() / "current/bin/notify"
    if link.is_symlink() and os.readlink(link) == str(want):
        return
    if link.exists() or link.is_symlink():
        print(f"note: {link} belongs to something else, left as it is")
        return
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(want)


def _config(timezone):
    path = config_dir() / "config.toml"
    if path.exists():
        cfg = load_config()
        if timezone and timezone != cfg.timezone:
            raise ServiceError(f"{path} already says timezone {cfg.timezone}; change it there")
        return
    if not timezone:
        raise ServiceError("say your timezone (a server often runs in another one): notify service install --timezone Europe/Berlin")
    _zone(timezone, "--timezone")
    (config_dir() / "subs").mkdir(parents=True, exist_ok=True)
    path.write_text(f'timezone = "{timezone}"\n# active = "09:00-23:00"   # reminders and source events wait outside these hours\n'
                    '# repeat_every = "15m"\n# repeats = 3\n')


def install(timezone):
    from .daemon import is_running
    _config(timezone)
    state_dir().mkdir(parents=True, exist_ok=True, mode=0o700)
    new = _stage()                      # anything that can fail for lack of space fails before the old one is stopped
    _stop()
    _switch(new)
    path = unit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(launchd_plist() if sys.platform == "darwin" else systemd_unit())
    _start()
    _link_command()
    for _ in range(100):
        if is_running():
            break
        time.sleep(0.1)
    else:
        logs = f"see {state_dir() / 'service.log'}" if sys.platform == "darwin" else f"see: journalctl --user -u {APP}"
        raise ServiceError(f"installed, but the service did not start; {logs}")
    print(f"the notify service {__version__} is running and starts "
          + ("when you log in" if sys.platform == "darwin" else "with the machine"))
    if not new:
        print("note: this was the already installed copy. To update, run bin/notify of the new version: see `notify status`")
    if sys.platform != "darwin":
        user = os.environ.get("USER") or str(os.getuid())
        if "yes" not in _sh("loginctl", "show-user", user, "-p", "Linger", check=False).stdout:
            print("note: it stops when you log out. To keep it always on: loginctl enable-linger")
    if not (shutil.which("bb") or shutil.which("agent-sessions")):
        print("note: neither bb nor agent-sessions was found; install one and run this again, so sessions can be woken")
    return 0


def uninstall():
    _stop()
    unit_path().unlink(missing_ok=True)
    if sys.platform != "darwin":
        _sh("systemctl", "--user", "daemon-reload", check=False)
    link = pathlib.Path.home() / ".local/bin/notify"
    if link.is_symlink() and os.readlink(link) == str(share_dir() / "current/bin/notify"):
        link.unlink()
    _remove_code()
    print(f"the notify service is removed; promises and settings stay in {state_dir()} and {config_dir()}")
    return 0
