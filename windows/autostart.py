"""Per-user Task Scheduler XML. Generation and validation only unless --apply."""
from __future__ import annotations

from pathlib import Path
import xml.etree.ElementTree as ET

from .win_os import atomic_write, ensure_private_dir

NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"


def task_xml(command, arguments, workdir):
    ET.register_namespace("", NS)
    task = ET.Element(f"{{{NS}}}Task", version="1.4")
    reg = ET.SubElement(task, f"{{{NS}}}RegistrationInfo")
    ET.SubElement(reg, f"{{{NS}}}Description").text = "Dot Sandbox Provider supervisor"
    triggers = ET.SubElement(task, f"{{{NS}}}Triggers")
    logon = ET.SubElement(triggers, f"{{{NS}}}LogonTrigger")
    ET.SubElement(logon, f"{{{NS}}}Enabled").text = "true"
    principals = ET.SubElement(task, f"{{{NS}}}Principals")
    principal = ET.SubElement(principals, f"{{{NS}}}Principal", id="Author")
    ET.SubElement(principal, f"{{{NS}}}LogonType").text = "InteractiveToken"
    ET.SubElement(principal, f"{{{NS}}}RunLevel").text = "LeastPrivilege"
    settings = ET.SubElement(task, f"{{{NS}}}Settings")
    ET.SubElement(settings, f"{{{NS}}}MultipleInstancesPolicy").text = "IgnoreNew"
    ET.SubElement(settings, f"{{{NS}}}DisallowStartIfOnBatteries").text = "false"
    ET.SubElement(settings, f"{{{NS}}}StopIfGoingOnBatteries").text = "false"
    ET.SubElement(settings, f"{{{NS}}}AllowHardTerminate").text = "true"
    ET.SubElement(settings, f"{{{NS}}}StartWhenAvailable").text = "true"
    ET.SubElement(settings, f"{{{NS}}}Enabled").text = "true"
    actions = ET.SubElement(task, f"{{{NS}}}Actions", Context="Author")
    execute = ET.SubElement(actions, f"{{{NS}}}Exec")
    ET.SubElement(execute, f"{{{NS}}}Command").text = str(command)
    ET.SubElement(execute, f"{{{NS}}}Arguments").text = str(arguments)
    ET.SubElement(execute, f"{{{NS}}}WorkingDirectory").text = str(workdir)
    return ET.tostring(task, encoding="utf-8", xml_declaration=True)


def write_task(state, command, arguments, workdir):
    state = ensure_private_dir(state)
    path = Path(state) / "dot-sandbox-provider.xml"
    atomic_write(path, task_xml(command, arguments, workdir))
    validate(path)
    return path


def validate(path):
    tree = ET.parse(path)
    root = tree.getroot()
    text = Path(path).read_text(encoding="utf-8")
    if "LogonTrigger" not in text:
        raise ValueError("missing logon trigger")
    if "LeastPrivilege" not in text:
        raise ValueError("must stay least privilege")
    if "InteractiveToken" not in text:
        raise ValueError("must be per-user interactive")
    return True


def undo_files(state):
    path = Path(state) / "dot-sandbox-provider.xml"
    if path.exists():
        path.unlink()
    return {"removed_xml": True, "registered": False}
