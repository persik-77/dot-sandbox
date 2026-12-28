"""Exercise the same first-run boundary as Provider, including elevated CI."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == 'win32', 'requires NTFS ACLs')
class PrivateCreation(unittest.TestCase):
    def test_owner_only_on_first_create(self):
        from windows import win_os
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'new parent' / 'private'
            self.assertEqual(win_os.ensure_private_dir(path), path)
            self.assertTrue(win_os.private_ok(path))
            child = path / 'child'
            child.write_bytes(b'example')
            script = r"""
$ErrorActionPreference = 'Stop'
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$sid = [Security.Principal.SecurityIdentifier]
$acl = Get-Acl -LiteralPath $env:QA_PATH
if (!$acl.AreAccessRulesProtected -or $acl.GetOwner($sid).Value -ne $me) {exit 1}
foreach ($obj in @($acl, (Get-Acl -LiteralPath (Join-Path $env:QA_PATH 'child')))) {
    $rules = @($obj.GetAccessRules($true,$true,$sid))
    if ($rules.Count -ne 1 -or $rules[0].IdentityReference.Value -ne $me) {exit 2}
}
"""
            env = {k: v for k, v in os.environ.items() if k.upper() != 'PSMODULEPATH'}
            result = subprocess.run([win_os._powershell(), '-NoProfile', '-NonInteractive',
                                     '-Command', script], env=dict(env, QA_PATH=str(path)), timeout=15)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(win_os.ensure_private_dir(path), path)
            self.assertEqual(child.read_bytes(), b'example')
