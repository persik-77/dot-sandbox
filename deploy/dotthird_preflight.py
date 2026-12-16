"""Read-only, dependency-only check for the dotthird pilot. Never arms a run."""
import importlib
import json
import os
import re
import sys


_DISPLAY = re.compile(r":(?:0|[1-9][0-9]{0,4})")
_BUS = re.compile(
    r"unix:(path|abstract)=([A-Za-z0-9_./-]{1,107})(?:,guid=[0-9a-fA-F]{32})?"
)
_STATES = (
    "DEFUNCT", "SHOWING", "VISIBLE", "ACTIVE", "BUSY", "FOCUSED",
    "EDITABLE", "ENABLED", "SENSITIVE", "SELECTED", "CHECKED",
)


def _local_bus(address, uid):
    """Conservative syntax check only. This cannot identify the session."""
    match = _BUS.fullmatch(address)
    if not match:
        return False
    kind, name = match.groups()
    if kind == "path" and not name.startswith("/"):
        return False
    if any(part in ("", ".", "..") for part in name.removeprefix("/").split("/")):
        return False
    if name in ("/run/dbus/system_bus_socket", "/var/run/dbus/system_bus_socket"):
        return False
    if name.startswith(("/run/user/", "/var/run/user/")):
        runtime = name.removeprefix("/var")
        if not runtime.startswith(f"/run/user/{uid}/") or runtime == f"/run/user/{uid}/bus":
            return False
    return True


def _identity():
    # Resolve only the running UID, never trust USER or a name supplied by CLI.
    import pwd

    uid, effective, saved = os.getresuid()
    gid, egid, sgid = os.getresgid()
    if not (uid == effective == saved > 0 and gid == egid == sgid > 0):
        return None
    if 0 in os.getgroups() or pwd.getpwuid(uid).pw_name != "dotthird":
        return None
    return uid


def _runtime():
    if sys.implementation.name != "cpython" or sys.version_info[:2] < (3, 11):
        return "PYTHON_311_REQUIRED"
    if sys.platform != "linux" or os.uname().machine != "x86_64" or sys.maxsize != 2**63 - 1:
        return "PLATFORM"
    flags = sys.flags
    if not (os.path.isabs(sys.executable) and flags.isolated and flags.ignore_environment
            and flags.no_user_site and flags.dont_write_bytecode and not flags.no_site):
        return "INTERPRETER_FLAGS"
    return None


def _dependencies():
    # Like watcher.driver, but do not call Atspi.init, get_desktop or Display.
    try:
        gi = importlib.import_module("gi")
        gi.require_version("Atspi", "2.0")
        api = importlib.import_module("gi.repository.Atspi")
        if not all(callable(getattr(api, op)) for op in ("init", "set_timeout", "get_desktop")):
            return "GI_ATSPI"
        if any(getattr(api.StateType, name) is None for name in _STATES):
            return "GI_ATSPI"
    except Exception:
        return "GI_ATSPI"
    try:
        x = importlib.import_module("Xlib.X")
        atom = importlib.import_module("Xlib.Xatom")
        display = importlib.import_module("Xlib.display")
        if None in (x.IsViewable, atom.WINDOW, atom.CARDINAL) or not callable(display.Display):
            return "XLIB"
    except Exception:
        return "XLIB"
    return None


def _check(args):
    if len(args) != 2 or args[0] != "--check" or not _DISPLAY.fullmatch(args[1]):
        return "BAD_ARGUMENTS"
    issue = _runtime()
    if issue:
        return issue
    uid = _identity()
    if uid is None:
        return "IDENTITY"
    if os.environ.get("DISPLAY") != args[1]:
        return "DISPLAY"
    if not _local_bus(os.environ.get("DBUS_SESSION_BUS_ADDRESS", ""), uid):
        return "SESSION_BUS"
    atspi = os.environ.get("AT_SPI_BUS_ADDRESS")
    if atspi is not None and not _local_bus(atspi, uid):
        return "ATSPI_BUS"
    return _dependencies()


def main(argv=None):
    try:
        issue = _check(sys.argv[1:] if argv is None else argv)
    except Exception:
        issue = "RUNTIME_ERROR"
    if issue is not None:
        print(json.dumps({"status": "HOLD", "code": issue}))
        return 2
    print(json.dumps({"status": "CHECKED", "code": "RUNTIME_IMPORTS_ONLY"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
