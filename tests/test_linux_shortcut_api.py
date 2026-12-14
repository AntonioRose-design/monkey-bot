import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from app import main


class LinuxShortcutApiTests(unittest.TestCase):
    def test_shortcut_endpoint_is_linux_only(self):
        with patch.object(main, "LINUX_HOST", False):
            with self.assertRaises(HTTPException) as raised:
                main.create_linux_desktop_shortcut()
        self.assertEqual(raised.exception.status_code, 501)

    def test_shortcut_endpoint_executes_only_bundled_launcher_script(self):
        completed = subprocess.CompletedProcess(
            args=["bash"], returncode=0, stdout="Created MonkeyBot Desktop launcher.\n", stderr=""
        )
        with patch.object(main, "LINUX_HOST", True), patch.object(main.subprocess, "run", return_value=completed) as run:
            result = main.create_linux_desktop_shortcut()
        self.assertTrue(result["success"])
        self.assertIn("launcher", result["output"].lower())
        args = run.call_args.args[0]
        self.assertEqual(args[0], "bash")
        self.assertEqual(Path(args[1]).name, "Create-MonkeyBot-Desktop.sh")
        self.assertEqual(run.call_args.kwargs["timeout"], 45)


if __name__ == "__main__":
    unittest.main()
