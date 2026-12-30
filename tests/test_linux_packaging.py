"""Linux packaging contract: artifacts, desktop entries, version parity.

Static checks only -- these never run an installer or touch the network.
The execution proof is .github/workflows/linux-release.yml, which builds
the tarball/.deb on Ubuntu and validates the desktop entries.
"""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


class LinuxPackagingTests(unittest.TestCase):
    def test_version_comes_from_version_py_only(self):
        build = read("packaging/linux/build_linux_release.sh")
        self.assertIn("app/version.py", build)
        self.assertIn("APP_VERSION", build)
        # No hard-coded app/vision version literals in Linux entry points:
        # that is how the desktop comment drifted to a stale Vision number.
        for relative in (
            "install_linux.sh",
            "Create-MonkeyBot-Desktop.sh",
            "Create-Ant-Legion-Multiverse-Desktop.sh",
            "packaging/linux/build_linux_release.sh",
            "packaging/linux/monkeybot-launcher.sh",
        ):
            text = read(relative)
            self.assertIsNone(
                re.search(r"Vision \d", text),
                f"{relative} hard-codes a Vision version",
            )

    def test_installer_uses_runtime_deps_not_dev_toolchain(self):
        installer = read("install_linux.sh")
        self.assertIn("requirements.txt", installer)
        self.assertNotIn("requirements-dev.txt", installer)
        self.assertIn("(3, 11)", installer)  # explicit Python floor check

    def test_desktop_entries_use_theme_icons_and_unquoted_path(self):
        for relative in (
            "install_linux.sh",
            "Create-MonkeyBot-Desktop.sh",
            "Create-Ant-Legion-Multiverse-Desktop.sh",
        ):
            text = read(relative)
            self.assertNotIn('Path="', text, relative)
            self.assertNotIn('Icon="', text, relative)
            self.assertIn("icons/hicolor", text, relative)

    def test_build_produces_tar_deb_appimage_and_checksums(self):
        build = read("packaging/linux/build_linux_release.sh")
        for token in (".tar.gz", "dpkg-deb", "appimagetool", "SHA256SUMS",
                      "ant-legion-multiverse.desktop",
                      "monkeybot-desktop.desktop",
                      "monkey-multiplayer.desktop"):
            self.assertIn(token, build)

    def test_linux_ci_builds_and_validates_artifacts(self):
        # The Muse GitHub App cannot write .github/workflows (403), so
        # this workflow lands by maintainer paste; until then the rest
        # of the packaging contract above still gates the PR.
        if not (ROOT / ".github/workflows/linux-release.yml").is_file():
            self.skipTest("linux-release.yml pending maintainer paste")
        workflow = read(".github/workflows/linux-release.yml")
        self.assertIn("ubuntu-latest", workflow)
        self.assertIn("desktop-file-validate", workflow)
        self.assertIn("upload-artifact", workflow)
        self.assertIn("sha256sum -c", workflow)
        for script in ("install_linux.sh", "Create-MonkeyBot-Desktop.sh",
                       "Create-Ant-Legion-Multiverse-Desktop.sh"):
            self.assertIn(f"bash -n {script}", workflow)


if __name__ == "__main__":
    unittest.main()
