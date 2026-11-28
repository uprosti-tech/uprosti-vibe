"""Real Tk regression tests. Opt in with JEV_TEST_TK=1; no real clipboard reads."""
import os
import sys
import tkinter as tk
import unittest
from unittest.mock import patch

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
