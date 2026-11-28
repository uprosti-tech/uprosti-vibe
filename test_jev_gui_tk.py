"""Real Tk regression tests. Opt in with JEV_TEST_TK=1; no real clipboard reads."""
import io
import os
import sys
import tkinter as tk
import unittest
from unittest.mock import MagicMock, patch

import jev_gui


@unittest.skipUnless(os.environ.get('JEV_TEST_TK') == '1', 'requires an interactive Tk display')
class TkPasteTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.app = jev_gui.Launcher(self.root)
        self.root.update()
        self.entry = self.app.key_entry
        self.entry.focus_force()
        self.root.update()

    def test_explicit_paste_replaces_selection(self):
        self.entry.insert(0, 'old-value')
        self.entry.selection_range(0, 'end')
        with patch.object(self.root, 'clipboard_get', return_value='fake-value') as clipboard:
            self.app.paste_key()
            self.assertEqual(self.app.key.get(), 'fake-value')
            clipboard.assert_called_once_with()
        self.assertEqual(self.entry.cget('show'), '*')
        self.assertIsNone(self.app.process)

    def test_review_button_follows_process_readiness(self):
        self.app.key.set('test-key')
        self.app.auto_setup.set(False)
        self.app.review_enabled.set(True)
        process = MagicMock(stdout=io.StringIO(''))
        process.poll.return_value = None
        with patch.object(jev_gui.subprocess, 'Popen', return_value=process), \
                patch.object(jev_gui, 'Thread'), patch.object(jev_gui.webbrowser, 'open', return_value=True) as web_open:
            self.assertTrue(self.app.review_button.instate(['disabled']))
            self.app.start()
            self.assertTrue(self.app.review_button.instate(['disabled']))
            self.app.review_button.invoke()
            web_open.assert_not_called()
            self.app.events.put('ready')
            self.app.tick()
            self.assertTrue(self.app.review_button.instate(['!disabled']))
            web_open.assert_not_called()
            self.app.review_button.invoke()
            web_open.assert_called_once_with(f'{self.app.address}/jev-review')
            self.app.stop()
            self.assertTrue(self.app.review_button.instate(['disabled']))
            self.app.review_button.invoke()
            self.assertEqual(web_open.call_count, 1)
            process.poll.return_value = 0
            self.app.tick()
            self.app.review_enabled.set(True)
            process.poll.return_value = None
            self.app.start()
            self.app.events.put('ready')
            self.app.tick()
            self.assertTrue(self.app.review_button.instate(['!disabled']))
            process.poll.return_value = 1
            self.app.tick()
            self.assertTrue(self.app.review_button.instate(['disabled']))
            self.app.review_button.invoke()
            self.assertEqual(web_open.call_count, 1)

    def test_review_button_disabled_without_opt_in_and_after_exit(self):
        self.app.key.set('test-key')
        self.app.auto_setup.set(False)
        process = MagicMock(stdout=io.StringIO(''))
        process.poll.return_value = None
        with patch.object(jev_gui.subprocess, 'Popen', return_value=process), \
                patch.object(jev_gui, 'Thread'), patch.object(jev_gui.webbrowser, 'open') as web_open:
            self.app.start()
            self.app.events.put('ready')
            self.app.tick()
            self.assertTrue(self.app.review_button.instate(['disabled']))
            self.app.review_button.invoke()
            web_open.assert_not_called()
            process.poll.return_value = 1
            self.app.tick()
            self.assertTrue(self.app.review_button.instate(['disabled']))

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS shortcut regression')
    def test_command_v_in_latin_and_cyrillic_layouts(self):
        for sequence in ('<Command-KeyPress-v>', '<Command-KeyPress-Cyrillic_em>'):
            with self.subTest(sequence=sequence):
                self.entry.delete(0, 'end')
                self.entry.insert(0, 'old-value')
                self.entry.selection_range(0, 'end')
                with patch.object(self.root, 'clipboard_get', return_value='fake-value') as clipboard:
                    self.entry.event_generate(sequence)
                    self.root.update()
                    self.assertEqual(self.app.key.get(), 'fake-value')
                    clipboard.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
