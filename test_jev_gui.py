"""Offline, headless tests for the desktop launcher's core behavior."""
import io
import json
import os
from pathlib import Path
import queue
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

import jev_gui as gui


class Var:
    def __init__(self, value):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class GuiTests(unittest.TestCase):
    def launcher(self):
        obj = gui.Launcher.__new__(gui.Launcher)
        obj.process = None
        obj.levels = {name: Var(name in ('mini', 'flash')) for name in gui.ORDER}
        obj.port = Var('8787')
        obj.key = Var('test-key')
        obj.status = Var('')
        obj.setup_status = Var('')
        obj.auto_setup = Var(True)
        obj.make_default = Var(False)
        obj.review_enabled = Var(False)
        obj.review_token = Var('')
        obj.review_address = Var('')
        obj.update_controls = MagicMock()
        return obj

    def test_paste_key_is_explicit_and_replaces_selection(self):
        obj = self.launcher()
        obj.state = 'idle'
        obj.root = MagicMock()
        obj.root.clipboard_get.return_value = 'fake-clipboard-value'
        obj.key_entry = MagicMock()
        obj.key_entry.instate.return_value = False
        obj.key_entry.selection_present.return_value = True
        obj.paste_key()
        obj.root.clipboard_get.assert_called_once_with()
        obj.key_entry.delete.assert_called_once_with('sel.first', 'sel.last')
        obj.key_entry.insert.assert_called_once_with('insert', 'fake-clipboard-value')
        obj.state = 'running'
        obj.root.clipboard_get.reset_mock()
        obj.paste_key()
        obj.root.clipboard_get.assert_not_called()

    def test_paste_key_handles_clipboard_failure(self):
        obj = self.launcher()
        obj.state = 'idle'
        obj.root = MagicMock()
        obj.root.clipboard_get.side_effect = gui.tk.TclError('unavailable')
        obj.key_entry = MagicMock()
        obj.key_entry.instate.return_value = False
        obj.paste_key()
        obj.key_entry.insert.assert_not_called()
        self.assertIn('буфер', obj.status.get())

    def test_macos_shortcut_respects_keyboard_layout(self):
        obj = self.launcher()
        obj.paste_key = MagicMock()
        for keysym, char in [('v', 'v'), ('Cyrillic_em', 'м'), ('Cyrillic_EM', 'М')]:
            self.assertEqual(obj.paste_key_shortcut(MagicMock(keysym=keysym, char=char)), 'break')
        self.assertEqual(obj.paste_key.call_count, 3)
        self.assertIsNone(obj.paste_key_shortcut(MagicMock(keysym='c', char='c')))
        self.assertEqual(obj.paste_key.call_count, 3)

    def test_preferences_save_only_tier_names(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'gui.json'
            gui.save_selection(path, ['mini', 'flash'])
            self.assertEqual(json.loads(path.read_text()), {'enabled_tiers': ['mini', 'flash']})
            self.assertEqual(gui.load_selection(path), {'mini', 'flash'})
            path.write_text('{invalid')
            self.assertIsNone(gui.load_selection(path))

    def test_router_command_for_packaged_and_source_modes(self):
        with patch.object(sys, 'frozen', True, create=True):
            self.assertEqual(gui.router_command(['mini']), [sys.executable, gui.WORKER_FLAG, '--disable', 'mini'])
        with patch.object(sys, 'frozen', False, create=True):
            command = gui.router_command(['mini'])
            self.assertEqual(Path(command[2]).name, 'jev_router.py')
            self.assertEqual(command[-2:], ['--disable', 'mini'])

    def test_start_passes_only_selected_levels_and_does_not_configure_early(self):
        obj = self.launcher()
        process = MagicMock()
        process.stdout = io.StringIO('')
        with patch.dict(os.environ, {'JEV_DISABLE_TIERS': 'mini', 'POLZA_API_KEY': 'other'}, clear=True), \
                patch.object(gui.subprocess, 'Popen', return_value=process) as popen, \
                patch.object(gui, 'Thread') as thread, patch.object(gui, 'configure') as configure:
            obj.start()
        args, kwargs = popen.call_args
        self.assertNotIn('JEV_DISABLE_TIERS', kwargs['env'])
        self.assertEqual(kwargs['env']['POLZA_API_KEY'], 'test-key')
        self.assertNotIn('test-key', args[0])
        disabled = args[0][-1].split(',')
        self.assertNotIn('mini', disabled)
        self.assertNotIn('flash', disabled)
        self.assertIn('opus', disabled)
        self.assertEqual(obj.state, 'starting')
        thread.return_value.start.assert_called_once()
        configure.assert_not_called()

    def test_review_requires_opt_in_even_with_inherited_token(self):
        obj = self.launcher()
        process = MagicMock(stdout=io.StringIO(''))
        with patch.dict(os.environ, {'JEV_REVIEW_TOKEN': 'inherited-secret', 'OTHER': 'preserved'}, clear=True), \
                patch.object(gui.subprocess, 'Popen', return_value=process) as popen, \
                patch.object(gui, 'Thread'), patch.object(gui.secrets, 'token_urlsafe') as generate:
            obj.start()
            self.assertEqual(os.environ['JEV_REVIEW_TOKEN'], 'inherited-secret')
        env = popen.call_args.kwargs['env']
        self.assertNotIn('JEV_REVIEW_TOKEN', env)
        self.assertEqual(env['OTHER'], 'preserved')
        self.assertEqual(obj.review_token.get(), '')
        generate.assert_not_called()

    def test_review_token_is_fresh_private_and_address_shown_only_on_ready(self):
        obj = self.launcher()
        obj.review_enabled.set(True)
        obj.auto_setup.set(False)
        obj.closing = False
        obj.root = MagicMock()
        tokens = ['a' * 43, 'b' * 43]
        processes = [MagicMock(stdout=io.StringIO('')), MagicMock(stdout=io.StringIO(''))]
        with patch.dict(os.environ, {'JEV_REVIEW_TOKEN': 'old', 'OTHER': 'preserved'}, clear=True), \
                patch.object(gui.secrets, 'token_urlsafe', side_effect=tokens) as generate, \
                patch.object(gui.subprocess, 'Popen', side_effect=processes) as popen, \
                patch.object(gui, 'Thread'):
            obj.start()
            args, kwargs = popen.call_args
            self.assertEqual(kwargs['env']['JEV_REVIEW_TOKEN'], tokens[0])
            self.assertEqual(kwargs['env']['OTHER'], 'preserved')
            self.assertEqual(os.environ['JEV_REVIEW_TOKEN'], 'old')
            self.assertNotIn(tokens[0], str(args))
            self.assertEqual(obj.review_token.get(), tokens[0])
            self.assertEqual(obj.review_address.get(), '')
            processes[0].poll.return_value = None
            obj.events.put('ready')
            obj.tick()
            self.assertEqual(obj.review_token.get(), tokens[0])
            self.assertEqual(obj.review_address.get(), 'Локальная страница: http://127.0.0.1:8787/jev-review')
            obj.stop()
            self.assertEqual(obj.review_token.get(), '')
            self.assertEqual(obj.review_address.get(), '')
            self.assertFalse(obj.review_enabled.get())
            processes[0].poll.return_value = 0
            obj.tick()
            obj.review_enabled.set(True)
            obj.start()
            self.assertEqual(popen.call_args.kwargs['env']['JEV_REVIEW_TOKEN'], tokens[1])
            self.assertNotEqual(tokens[0], tokens[1])
            self.assertEqual(generate.call_args_list, [unittest.mock.call(32), unittest.mock.call(32)])

    def test_open_review_only_on_explicit_action_while_ready(self):
        obj = self.launcher()
        obj.review_enabled.set(True)
        obj.auto_setup.set(False)
        obj.closing = False
        obj.root = MagicMock()
        process = MagicMock(stdout=io.StringIO(''))
        process.poll.return_value = None
        with patch.object(gui.subprocess, 'Popen', return_value=process), \
                patch.object(gui, 'Thread'), patch.object(gui.webbrowser, 'open', return_value=True) as web_open:
            obj.start()
            obj.open_review()
            web_open.assert_not_called()
            obj.events.put('ready')
            obj.tick()
            web_open.assert_not_called()
            obj.open_review()
            web_open.assert_called_once_with('http://127.0.0.1:8787/jev-review')
            web_open.reset_mock()
            process.poll.return_value = 0
            obj.open_review()
            web_open.assert_not_called()
            process.poll.return_value = None
            obj.stop()
            obj.open_review()
            web_open.assert_not_called()

    def test_open_review_requires_enabled_access_and_reports_browser_failure(self):
        obj = self.launcher()
        obj.state = 'running'
        obj.closing = False
        obj.process = MagicMock()
        obj.process.poll.return_value = None
        obj.address = 'http://127.0.0.1:8787'
        obj.review_address.set('Локальная страница: http://127.0.0.1:8787/jev-review')
        obj.review_token.set('secret')
        with patch.object(gui.webbrowser, 'open', return_value=False) as web_open:
            obj.open_review()
            web_open.assert_not_called()
            obj.review_enabled.set(True)
            obj.open_review()
            web_open.assert_called_once_with('http://127.0.0.1:8787/jev-review')
            self.assertIn('Не удалось открыть браузер', obj.status.get())
            obj.closing = True
            obj.open_review()
            self.assertEqual(web_open.call_count, 1)

    def test_review_token_cleared_on_exit_and_failed_start(self):
        obj = self.launcher()
        obj.review_enabled.set(True)
        obj.closing = False
        obj.root = MagicMock()
        process = MagicMock(stdout=io.StringIO(''))
        with patch.object(gui.subprocess, 'Popen', return_value=process), patch.object(gui, 'Thread'):
            obj.start()
        process.poll.return_value = 1
        obj.tick()
        self.assertEqual(obj.state, 'idle')
        self.assertEqual(obj.review_token.get(), '')
        with patch.object(gui.subprocess, 'Popen', side_effect=OSError):
            obj.start()
        self.assertEqual(obj.review_address.get(), '')

    def test_close_clears_review_access_and_stops_owned_process(self):
        obj = self.launcher()
        obj.review_enabled.set(True)
        obj.review_token.set('secret')
        obj.review_address.set('http://127.0.0.1:8787/jev-review')
        obj.process = MagicMock()
        obj.state = 'running'
        obj.close()
        self.assertTrue(obj.closing)
        self.assertFalse(obj.review_enabled.get())
        self.assertEqual(obj.review_token.get(), '')
        self.assertEqual(obj.review_address.get(), '')
        obj.process.terminate.assert_called_once_with()

    def test_review_enabled_with_frozen_worker_inherits_environment(self):
        obj = self.launcher()
        obj.review_enabled.set(True)
        process = MagicMock(stdout=io.StringIO(''))
        with patch.dict(os.environ, {'JEV_REVIEW_TOKEN': 'old', 'OTHER': 'preserved'}, clear=True), \
                patch.object(sys, 'frozen', True, create=True), \
                patch.object(gui.secrets, 'token_urlsafe', return_value='t' * 43), \
                patch.object(gui.subprocess, 'Popen', return_value=process) as popen, \
                patch.object(gui, 'Thread'):
            obj.start()
        args, kwargs = popen.call_args
        self.assertEqual(args[0][1], gui.WORKER_FLAG)
        self.assertEqual(kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT'], '1')
        self.assertEqual(kwargs['env']['JEV_REVIEW_TOKEN'], 't' * 43)
        self.assertEqual(kwargs['env']['OTHER'], 'preserved')
        self.assertNotIn('t' * 43, str(args))

    def test_review_token_cleared_when_startup_times_out(self):
        obj = self.launcher()
        obj.review_enabled.set(True)
        obj.closing = False
        obj.root = MagicMock()
        process = MagicMock(stdout=io.StringIO(''))
        process.poll.return_value = None
        with patch.object(gui.subprocess, 'Popen', return_value=process), patch.object(gui, 'Thread'):
            obj.start()
        obj.deadline = 0
        obj.tick()
        self.assertEqual(obj.state, 'stopping')
        self.assertEqual(obj.review_token.get(), '')
        process.terminate.assert_called_once_with()

    def test_review_token_generation_has_sufficient_entropy_and_ascii(self):
        token = gui.secrets.token_urlsafe(32)
        self.assertGreaterEqual(len(token), 32)
        self.assertTrue(token.isascii())
        self.assertNotEqual(token, gui.secrets.token_urlsafe(32))

    def test_missing_key_and_empty_selection_do_not_spawn(self):
        obj = self.launcher()
        obj.key.set('')
        with patch.dict(os.environ, {}, clear=True), patch.object(gui.subprocess, 'Popen') as popen:
            obj.start()
            popen.assert_not_called()
            obj.levels = {name: Var(False) for name in gui.ORDER}
            obj.key.set('test-key')
            obj.start()
            popen.assert_not_called()

    def test_stop_terminates_only_owned_process(self):
        obj = self.launcher()
        obj.process = MagicMock()
        obj.state = 'running'
        obj.stop()
        obj.process.terminate.assert_called_once_with()
        obj.process.kill.assert_not_called()
        self.assertEqual(obj.state, 'stopping')

    def test_ready_event_configures_opencode_after_start(self):
        obj = self.launcher()
        obj.process = MagicMock()
        obj.process.poll.return_value = None
        obj.state = 'starting'
        obj.address = 'http://127.0.0.1:8787'
        obj.events = queue.SimpleQueue()
        obj.events.put('ready')
        obj.closing = False
        obj.root = MagicMock()
        obj.setup_opencode = MagicMock()
        obj.tick()
        self.assertEqual(obj.state, 'running')
        obj.setup_opencode.assert_called_once_with()

    def test_setup_keeps_default_model_unless_selected(self):
        obj = self.launcher()
        with patch.dict(os.environ, {'XDG_CONFIG_HOME': '/tmp/gui-test'}, clear=True), \
                patch.object(gui, 'configure', return_value=(Path('/tmp/gui-test/opencode/opencode.json'), None)) as configure:
            obj.setup_opencode()
        configure.assert_called_once_with(Path('/tmp/gui-test/opencode'), 8787, make_default=False)


    def test_update_status_and_prompt_on_tick(self):
        obj = self.launcher()
        obj.update_events = queue.SimpleQueue()
        obj.update_checking = True
        obj.update_button = MagicMock()
        obj.update_status = Var('')
        obj.closing = False
        obj.root = MagicMock()
        res = gui.jev_updates.UpdateResult('update_available', 'Доступно обновление', 'v0.2.0', 'v0.3.0',
                                           'https://github.com/uprosti-tech/uprosti-vibe/releases/tag/v0.3.0')
        obj.update_events.put(res)
        with patch.object(gui.messagebox, 'askyesno', return_value=True), patch.object(gui.webbrowser, 'open') as web_open:
            obj.tick()
            web_open.assert_called_once_with('https://github.com/uprosti-tech/uprosti-vibe/releases/tag/v0.3.0')
        self.assertFalse(obj.update_checking)
        self.assertIn('v0.3.0', obj.update_status.get())


if __name__ == '__main__':
    unittest.main()
