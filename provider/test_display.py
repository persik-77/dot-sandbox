import unittest
from provider_display import choose_display


class DisplayTests(unittest.TestCase):
    def test_graphical_session(self):
        self.assertEqual(choose_display({'DISPLAY': ':1'}, lambda _: True), 'local')
        self.assertEqual(choose_display({'DISPLAY': ':1'}, lambda _: False), 'virtual')

    def test_headless_or_forwarded(self):
        for env in ({}, {'DISPLAY': 'localhost:10.0'}, {'DISPLAY': 'server:1'},
                    {'DISPLAY': ':0', 'SSH_CONNECTION': 'remote'}, {'DISPLAY': ':1;exit'}):
            self.assertEqual(choose_display(env, self.fail), 'virtual')

    def test_explicit_dedicated_display_over_ssh(self):
        env = {'DISPLAY': ':93', 'SSH_TTY': '/dev/pts/2'}
        self.assertEqual(choose_display(env, lambda _: True, dedicated=True), 'local')
        self.assertEqual(choose_display(env, lambda _: False, dedicated=True), 'virtual')
    def test_virtual_launch(self):
        from provider_display import browser_command
        cmd = ['/usr/bin/python3', '/a path/manage.py', 'serve']
        local = browser_command(cmd, {'DISPLAY': ':1'}, lambda _: True)
        self.assertEqual(local, cmd)
        virtual = browser_command(cmd, {}, self.fail)
        self.assertEqual(virtual[-len(cmd):], cmd)
        self.assertIn('-nolisten tcp', ' '.join(virtual))
        self.assertIn('-auto-servernum', ' '.join(virtual))
        self.assertNotIn('-ac', virtual)
        with self.assertRaises(ValueError):
            browser_command(['relative-command'], {}, self.fail)
