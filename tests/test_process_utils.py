import os
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import app.process_utils as process_utils
from app.process_utils import hidden_subprocess_kwargs, popen_hidden, run_hidden, visible_subprocess_kwargs


class HiddenProcessTests(unittest.TestCase):
    def test_windows_kwargs_set_no_console_and_hidden_startup_flags(self):
        with patch("app.process_utils.os.name", "nt"), \
             patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             patch.object(subprocess, "STARTF_USESHOWWINDOW", 1, create=True), \
             patch.object(subprocess, "SW_HIDE", 0, create=True):
            options = hidden_subprocess_kwargs({"creationflags": 0x10})
        self.assertEqual(options["creationflags"], 0x08000010)
        self.assertEqual(options["startupinfo"].dwFlags & 1, 1)
        self.assertEqual(options["startupinfo"].wShowWindow, 0)

    def test_windows_global_popen_hook_remains_a_subclassable_class_and_is_idempotent(self):
        captured = {}

        class OriginalPopen:
            def __init__(self, *args, **kwargs):
                captured["args"] = args
                captured["kwargs"] = kwargs

        with patch.object(process_utils.os, "name", "nt"), \
             patch.object(subprocess, "Popen", new=OriginalPopen), \
             patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             patch.object(subprocess, "STARTF_USESHOWWINDOW", 1, create=True), \
             patch.object(subprocess, "SW_HIDE", 0, create=True), \
             patch.object(
                 subprocess,
                 "STARTUPINFO",
                 side_effect=lambda: SimpleNamespace(dwFlags=0, wShowWindow=1),
                 create=True,
             ):
            process_utils._install_windows_popen_hook()
            hooked_popen = subprocess.Popen

            # asyncio.windows_utils defines its own Popen by subclassing this class.
            class AsyncioPopen(subprocess.Popen):
                pass

            result = subprocess.Popen(["tesseract.exe", "--version"], creationflags=0x200)
            process_utils._install_windows_popen_hook()

            self.assertIs(subprocess.Popen, hooked_popen)
            self.assertTrue(issubclass(hooked_popen, OriginalPopen))
            self.assertTrue(issubclass(AsyncioPopen, hooked_popen))
            self.assertIsInstance(result, hooked_popen)
            self.assertEqual(captured["args"], (["tesseract.exe", "--version"],))
            self.assertEqual(captured["kwargs"]["creationflags"], 0x08000200)
            self.assertEqual(captured["kwargs"]["startupinfo"].dwFlags, 1)
            self.assertEqual(captured["kwargs"]["startupinfo"].wShowWindow, 0)

    def test_global_popen_hook_is_not_installed_on_non_windows(self):
        original_popen = subprocess.Popen
        with patch.object(process_utils.os, "name", "posix"):
            process_utils._install_windows_popen_hook()
        self.assertIs(subprocess.Popen, original_popen)

    def test_run_hidden_and_popen_hidden_apply_same_windows_flags(self):
        with patch("app.process_utils.os.name", "nt"), \
             patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             patch.object(subprocess, "STARTF_USESHOWWINDOW", 1, create=True), \
             patch.object(subprocess, "SW_HIDE", 0, create=True), \
             patch("app.process_utils.subprocess.run") as run, \
             patch("app.process_utils.subprocess.Popen") as popen:
            run_hidden(["child.exe"], check=False)
            popen_hidden(["child.exe"], close_fds=True)
        for mock in (run, popen):
            kwargs = mock.call_args.kwargs
            self.assertEqual(kwargs["creationflags"], 0x08000000)
            self.assertEqual(kwargs["startupinfo"].dwFlags & 1, 1)
            self.assertEqual(kwargs["startupinfo"].wShowWindow, 0)


    def test_visible_gui_kwargs_show_window_and_survive_hidden_hook(self):
        with patch("app.process_utils.os.name", "nt"), \
             patch.object(subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             patch.object(subprocess, "STARTF_USESHOWWINDOW", 1, create=True), \
             patch.object(subprocess, "SW_HIDE", 0, create=True), \
             patch.object(subprocess, "SW_SHOWNORMAL", 1, create=True), \
             patch.object(subprocess, "STARTUPINFO",
                          side_effect=lambda: SimpleNamespace(dwFlags=0, wShowWindow=1),
                          create=True):
            options = visible_subprocess_kwargs({"creationflags": 0x08000000})
            # The global hook re-runs hidden kwargs; visible must win.
            options = hidden_subprocess_kwargs(options)
        self.assertNotIn("creationflags", options)
        self.assertEqual(options["startupinfo"].wShowWindow, 1)


if __name__ == "__main__":
    unittest.main()
