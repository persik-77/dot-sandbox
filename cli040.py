"""Operator entry points."""
import argparse
import importlib
from pathlib import Path

HELP = dict(init="detect and approve a project", preview="inspect committed scope", env="select or build offline profiles",
            verify="compare baseline and candidate", project="add or list projects", start="prepare a named project",
            shell="open project shell", setup="check prerequisites", checkpoint="save or restore a task",
            compare="compare frozen variants", branch="create a confirmed branch", metrics="show MCP measurements",
            **{"build-env":"build locked wheels", "review-fix":"prepare selected review findings"})


NEW = dict(init=HELP["init"],preview=HELP["preview"],env=HELP["env"],verify=HELP["verify"],
           history="list validated snapshots",restore="recover into a new task",
           observe="observe one operator relay for protected checkpoints",
           handoff="package evidence",dashboard="interactive project monitor",
           storage="inventory local storage",clean="preview cleanup or apply explicitly",
           integrate="generate local client config",update="verify and activate a Core release (not Autopilot)",
           rollback="return to the previous Core installation")
HELP.update(NEW)


def named(value):
    from core import NAME
    import os
    if not NAME.fullmatch(value):
        return False
    home = Path(os.environ.get("DOT_HOME", Path.home()/".local/state/dot-sandbox"))
    return (home/"projects"/(value+".json")).is_file() or not Path(value).exists()


def dispatch(op, argv):
    if op in ("history","restore","observe"):
        import lifecycle
        return lifecycle.main(op,argv)
    if op in ("storage","clean"):
        import storage
        return storage.main(op,argv)
    if op in ("update","rollback"):
        import updater
        return updater.main(op,argv)
    if op in ("dashboard","handoff","integrate"):
        return importlib.import_module("integrations" if op=="integrate" else op).main(argv)
    if op in ("init","preview"):
        import init_wizard
        return init_wizard.main(op,argv)
    if op == "doctor":
        import verify
        return verify.doctor(argv[0])
    if op in ("env","verify"):
        return importlib.import_module("environments" if op == "env" else op).main(argv)
    raise ValueError("Unknown command")
