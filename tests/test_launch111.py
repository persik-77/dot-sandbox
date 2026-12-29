import unittest, subprocess, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
class Launch(unittest.TestCase):
    def test_plans(self):
        for osname, vm in [('Windows','wsl'),('Darwin','lima'),('Linux','--build')]:
            for choice in ['provider','sandbox','autopilot','full','provider,sandbox']:
                out=subprocess.check_output([sys.executable,'-I','scripts/launch111.py','--plan',osname,choice],cwd=ROOT,text=True).lower()
                self.assertEqual(vm in out, choice!='provider')
                self.assertEqual('provider' in out, choice=='full' or 'provider' in choice)
    def test_vm_plan_then_install(self):
        import importlib.util
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location('wizard', ROOT/'scripts/launch111.py')
        wizard=importlib.util.module_from_spec(spec); spec.loader.exec_module(wizard)
        with patch.object(sys,'argv',['scripts/launch111.py']), patch.object(wizard.platform,'system',return_value='Darwin'), patch.object(wizard.platform,'machine',return_value='arm64'), patch.object(wizard.os,'getuid',create=True,return_value=501), patch.object(wizard.shutil,'which',return_value='/usr/bin/limactl'), patch('builtins.input',side_effect=['2','y','y']), patch.object(wizard.sp,'run',side_effect=[subprocess.CompletedProcess([],2),subprocess.CompletedProcess([],0),subprocess.CompletedProcess([],0)]) as calls:
            wizard.main()
            self.assertFalse(calls.call_args_list[0].kwargs.get('check'))
            self.assertEqual([list(c.args[0])[1:] for c in calls.call_args_list],[['vm','setup'],['vm','setup','--yes'],['vm','status']])

    def test_cancel(self):
        r=subprocess.run([sys.executable,'-I','scripts/launch111.py'],cwd=ROOT,input='1\nn\n',text=True,capture_output=True)
        self.assertNotEqual(r.returncode,0)
        self.assertIn('Cancelled',r.stderr)
    def test_duplicates_cannot_expand_scope(self):
        import importlib.util
        from unittest.mock import patch
        spec=importlib.util.spec_from_file_location('setup',ROOT/'scripts/launch111.py')
        wizard=importlib.util.module_from_spec(spec); spec.loader.exec_module(wizard)
        with patch.object(sys,'argv',['launch']), patch.object(wizard.platform,'system',return_value='Linux'), patch.object(wizard.os,'getuid',create=True,return_value=501), patch('builtins.input',side_effect=['5','provider,provider','yes']), patch.object(wizard,'run') as actions, patch.object(wizard.sp,'run') as checks:
            wizard.main()
            checks.assert_not_called()
            self.assertEqual([c.args[1:] for c in actions.call_args_list],[('provider','up'),('provider','models')])

    def test_windows_plan_arguments(self):
        self.assertEqual((ROOT/'Install.cmd').read_text().count('scripts/launch111.py %*'),2)
