import os
import subprocess
import unittest
from unittest.mock import patch

from app.process_utils import hidden_subprocess_kwargs, popen_hidden, run_hidden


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


if __name__ == "__main__":
    unittest.main()
