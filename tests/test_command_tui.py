import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from core import private, atomic_json


class Dashboard(unittest.TestCase):
    def test_select_quit(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            root=Path(folder)
            env=dict(os.environ,DOT_HOME=folder,XDG_CONFIG_HOME=folder,HOME=folder)
            projects=private(root/"projects")
            for key in ("first","second"):
                atomic_json(projects/(key+".json"),dict(profile="base"))
            proc=sp.run([sys.executable,"-IB",str(ROOT/"dot.py"),"dashboard"],
                        input="\nq\n",env=env,capture_output=True,text=True,timeout=8)
            self.assertEqual(proc.returncode,0,proc.stderr)
            for key in ("first","second"):
                self.assertIn("● "+key,proc.stdout)
            self.assertIn("No live stats available",proc.stdout)

    def test_relay(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            path=Path(folder)
            data=b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            proc=sp.run([sys.executable,"-IB",str(ROOT/"wire_meter.py"),str(path/"metrics.json"),"cat"],
                        input=data,capture_output=True,timeout=10)
            self.assertEqual(proc.returncode,0)
            self.assertEqual(proc.stdout,data)
            report=json.loads((path/"activity.json").read_bytes())
            self.assertEqual(report["mcp_context_bytes"],len(data))
            self.assertNotIn("initialized",json.dumps(report))
