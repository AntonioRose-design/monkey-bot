import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from engine import bootstrap


class BootstrapTests(unittest.TestCase):
    def test_windows_qemu_standard_install_path_detected(self):
        with tempfile.TemporaryDirectory() as d:
            binary = Path(d) / "qemu-system-x86_64.exe"
            binary.touch()
            with patch.object(bootstrap, "_host_system", return_value="Windows"), patch.object(bootstrap, "shutil") as shutil_mock:
                shutil_mock.which.return_value = None
                with patch.object(Path, "is_file", autospec=True, side_effect=lambda p: str(p) == str(binary)):
                    with patch.dict("os.environ", {"MONKEY_EMULATOR_QEMU": str(binary)}):
                        self.assertEqual(bootstrap.locate_qemu(), str(binary))

    def test_import_requires_sha256_and_creates_qcow2_base(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "android.qcow2"
            source.write_bytes(b"x" * (1024 * 1024))
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            base = Path(d) / "base" / "base-android-antlegion.qcow2"
            with patch.object(bootstrap, "BASE_DIR", base.parent), patch.object(bootstrap, "BASE_IMAGE", base):
                result = bootstrap.import_base(str(source), digest)
                self.assertTrue(result["verified"])
                self.assertEqual(base.read_bytes(), source.read_bytes())
                self.assertEqual((base.parent / "base-android-antlegion.qcow2.sha256").read_text().strip(), digest)

    def test_iso_is_not_misrepresented_as_bootable_disk(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "android.iso"
            source.write_bytes(b"installer")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "installation media"):
                bootstrap.import_base(str(source), digest)

    def test_bootstrap_run_and_popen_hide_windows_console_windows_only(self):
        with patch.object(bootstrap, "_host_system", return_value="Windows"), \
             patch.object(bootstrap.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True), \
             patch.object(bootstrap.subprocess, "run") as run_mock, \
             patch.object(bootstrap.subprocess, "Popen") as popen_mock:
            bootstrap._run_hidden(["qemu-img", "check", "guest.qcow2"])
            bootstrap._popen_hidden(["qemu-system-x86_64", "-version"])
        self.assertEqual(run_mock.call_args.kwargs["creationflags"], 0x08000000)
        self.assertEqual(popen_mock.call_args.kwargs["creationflags"], 0x08000000)

    def test_bootstrap_run_does_not_add_windows_flags_on_linux(self):
        with patch.object(bootstrap, "_host_system", return_value="Linux"), \
             patch.object(bootstrap.subprocess, "run") as run_mock:
            bootstrap._run_hidden(["qemu-img", "--version"])
        self.assertNotIn("creationflags", run_mock.call_args.kwargs)

    def test_qemu_install_is_idempotent_when_both_tools_are_present(self):
        with patch.object(bootstrap, "locate_qemu", return_value="/usr/bin/qemu-system-x86_64"), \
             patch.object(bootstrap, "locate_qemu_img", return_value="/usr/bin/qemu-img"), \
             patch.object(bootstrap.subprocess, "run") as run:
            result = bootstrap.install_qemu()
        self.assertTrue(result["already_present"])
        self.assertEqual(result["command"], [])
        run.assert_not_called()

    def test_official_android_x86_iso_resolver_pins_and_verifies_sha256(self):
        import io
        payload = b"official android-x86 installer fixture"
        digest = hashlib.sha256(payload).hexdigest()
        response = type("Response", (), {
            "__enter__": lambda self: self,
            "__exit__": lambda self, *args: None,
            "read": lambda self, limit: self.stream.read(limit),
            "geturl": lambda self: "https://downloads.sourceforge.net/project/android-x86/release.iso",
            "stream": io.BytesIO(payload),
        })()
        with tempfile.TemporaryDirectory() as folder:
            iso = Path(folder) / "android-x86_64-9.0-r2.iso"
            with patch.object(bootstrap, "BASE_DIR", Path(folder)), \
                 patch.object(bootstrap, "INSTALLER_ISO", iso), \
                 patch.object(bootstrap, "ANDROID_X86_9R2_ISO_SHA256", digest), \
                 patch.object(bootstrap.urllib.request, "urlopen", return_value=response):
                result = bootstrap.download_official_android_x86_iso()
            self.assertEqual(result["sha256"], digest)
            self.assertEqual(iso.read_bytes(), payload)
            self.assertFalse(result["cached"])

    def test_official_android_x86_iso_download_rejects_insecure_redirect(self):
        response = type("Response", (), {
            "__enter__": lambda self: self,
            "__exit__": lambda self, *args: None,
            "geturl": lambda self: "http://downloads.sourceforge.net/release.iso",
            "read": lambda self, limit: b"not downloaded",
        })()
        with tempfile.TemporaryDirectory() as folder:
            iso = Path(folder) / "android-x86_64-9.0-r2.iso"
            with patch.object(bootstrap, "BASE_DIR", Path(folder)), \
                 patch.object(bootstrap, "INSTALLER_ISO", iso), \
                 patch.object(bootstrap.urllib.request, "urlopen", return_value=response):
                with self.assertRaisesRegex(ValueError, "redirected away from HTTPS"):
                    bootstrap.download_official_android_x86_iso()
            self.assertFalse(iso.exists())

    def test_android_installer_runs_unattended_on_managed_base_disk(self):
        from engine import unattended_install
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            iso = root / "android-x86_64-9.0-r2.iso"
            host = {"qemu": "/usr/bin/qemu-system-x86_64", "qemu_img": "/usr/bin/qemu-img"}
            with patch.object(bootstrap, "BASE_DIR", root), \
                 patch.object(bootstrap, "install_qemu", return_value=host), \
                 patch.object(bootstrap, "download_official_android_x86_iso", return_value={
                     "path": str(iso), "sha256": "a" * 64
                 }), \
                 patch.object(unattended_install, "install_android_x86", return_value={
                     "installed": True, "path": str(root / "base-android-antlegion.qcow2"),
                     "sha256": "b" * 64, "marker_pending_boot_verification": True,
                 }) as install:
                result = bootstrap.launch_android_x86_installer()
            self.assertEqual(result["stage"], "android_install_complete")
            self.assertEqual(result["image"]["path"], str(root / "base-android-antlegion.qcow2"))
            self.assertFalse(result.get("requires_interactive_install", False))
            install.assert_called_once()

    def test_auto_provision_uses_unattended_installer_and_defers_marker_until_boot(self):
        from engine import unattended_install, ant_legion_runtime as runtime
        host = {"installed": True, "qemu": "/usr/bin/qemu", "qemu_img": "/usr/bin/qemu-img"}
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            image = base / "base-android-antlegion.qcow2"
            def install_disk(**kwargs):
                image.write_bytes(b"android-system" * 100000)
                return {
                    "installed": True, "path": str(image),
                    "sha256": bootstrap.sha256(image), "iso_sha256": "d" * 64,
                    "marker_pending_boot_verification": True,
                }
            instance = {
                "id": "emu-1", "name": "MonkeyEmu-01", "running": False,
                "boot_verified": False, "adb_port": 5555,
            }
            with patch.object(bootstrap, "BASE_DIR", base), \
                 patch.object(bootstrap, "BASE_IMAGE", image), \
                 patch.object(bootstrap, "install_qemu", return_value=host), \
                 patch.object(bootstrap, "download_official_android_x86_iso", return_value={
                     "path": str(base / "android.iso"), "sha256": "d" * 64
                 }), \
                 patch.object(unattended_install, "install_android_x86", side_effect=install_disk) as install, \
                 patch.object(runtime, "verify_base"), \
                 patch.object(runtime, "list_instances", return_value=[instance]), \
                 patch.object(runtime, "_find", side_effect=[instance, {**instance, "running": True, "boot_verified": True}]), \
                 patch.object(runtime, "start", return_value={"boot_verified": True}) as start, \
                 patch.object(runtime, "extract_local_apk", side_effect=FileNotFoundError("no source")), \
                 patch.object(runtime, "status", return_value={"runtime_verified": False}):
                result = bootstrap.auto_provision_all()
            self.assertEqual(result["stage"], "android_base_ready")
            self.assertTrue(install.called)
            self.assertTrue(start.called)
            self.assertTrue(unattended_install.marker_is_valid(image))
    def test_bootstrap_installs_and_foreground_verifies_locally_sourced_ant_legion(self):
        from engine import ant_legion_runtime as runtime, unattended_install

        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "base"
            base.mkdir()
            image = base / unattended_install.DISK_NAME
            image.write_bytes(b"verified-android-system" * 100000)
            unattended_install.write_installed_marker(
                image, "a" * 64, verified_boot=True
            )
            guest = {
                "id": "emu-01",
                "name": "MonkeyEmu-01",
                "running": True,
                "boot_verified": True,
                "adb_port": 5555,
            }
            local_package = {
                "source_serial": "127.0.0.1:5555",
                "apk_paths": ["/licensed-source/base.apk", "/licensed-source/split_config.arm64_v8a.apk"],
                "obb_paths": ["/licensed-source/main.obb"],
                "version_code": 12345,
                "version_name": "test-source-version",
            }
            installed = {
                "installed": True,
                "package": runtime.PACKAGE,
                "version_code": 12345,
                "version_name": "test-source-version",
            }
            game = {
                "launched": True,
                "verified": True,
                "foreground": True,
            }
            with patch.object(bootstrap, "BASE_DIR", base), \
                 patch.object(bootstrap, "BASE_IMAGE", image), \
                 patch.object(bootstrap, "install_qemu", return_value={
                     "installed": True,
                     "qemu": "/usr/bin/qemu-system-x86_64",
                     "qemu_img": "/usr/bin/qemu-img",
                 }), \
                 patch.object(bootstrap, "download_official_android_x86_iso") as download, \
                 patch.object(runtime, "verify_base"), \
                 patch.object(runtime, "list_instances", return_value=[guest]), \
                 patch.object(runtime, "_find", return_value=guest), \
                 patch.object(runtime, "extract_local_apk", return_value=local_package), \
                 patch.object(runtime, "_install_multiple", return_value=installed) as install, \
                 patch.object(runtime, "launch_ant_legion", return_value=game) as launch, \
                 patch.object(runtime, "status", return_value={
                     "runtime_verified": True,
                     "ant_legion_installed": True,
                     "ant_legion_foreground_verified": True,
                 }):
                result = bootstrap.auto_provision_all()

            download.assert_not_called()
            install.assert_called_once_with(
                "127.0.0.1:5555",
                local_package["apk_paths"],
                local_package["obb_paths"],
            )
            launch.assert_called_once_with("emu-01", timeout=90)
            self.assertEqual(result["stage"], "ready")
            self.assertTrue(result["runtime_verified"])
            self.assertEqual(result["source_serial"], local_package["source_serial"])
            self.assertEqual(result["install"], installed)
            self.assertEqual(result["game"], game)

    def test_wrong_digest_rejects_import(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "android.qcow2"
            source.write_bytes(b"x" * 1024)
            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                bootstrap.import_base(str(source), "0" * 64)

    def test_local_import_computes_sha256_when_expected_digest_is_omitted(self):
        with tempfile.TemporaryDirectory() as d:
            source = Path(d) / "android.qcow2"
            payload = b"q" * (1024 * 1024)
            source.write_bytes(payload)
            base = Path(d) / "base" / "base-android-antlegion.qcow2"
            with patch.object(bootstrap, "BASE_DIR", base.parent), patch.object(bootstrap, "BASE_IMAGE", base):
                result = bootstrap.import_base(str(source))
            expected = hashlib.sha256(payload).hexdigest()
            self.assertTrue(result["verified"])
            self.assertEqual(result["sha256"], expected)
            self.assertEqual(result["source_sha256"], expected)
            self.assertEqual(result["checksum_source"], "computed-local")
            self.assertEqual((base.parent / "base-android-antlegion.qcow2.sha256").read_text().strip(), expected)

    def test_remote_disk_manifest_parsing_accepts_plain_sha256_sidecar(self):
        digest = "a" * 64
        response = type("Response", (), {
            "__enter__": lambda self: self,
            "__exit__": lambda self, *args: None,
            "read": lambda self, limit: (digest + "  android.qcow2\\n").encode("ascii"),
            "geturl": lambda self: "https://cdn.example/android.qcow2.sha256",
        })()
        with patch.object(bootstrap.urllib.request, "urlopen", return_value=response):
            self.assertEqual(bootstrap._manifest_digest("https://cdn.example/android.qcow2"), digest)

    def test_remote_disk_manifest_rejects_https_to_http_redirect(self):
        response = type("Response", (), {
            "__enter__": lambda self: self,
            "__exit__": lambda self, *args: None,
            "geturl": lambda self: "http://cdn.example/android.qcow2.sha256",
            "read": lambda self, limit: ("a" * 64).encode("ascii"),
        })()
        with patch.object(bootstrap.urllib.request, "urlopen", return_value=response):
            with self.assertRaisesRegex(ValueError, "redirected away from HTTPS"):
                bootstrap._manifest_digest(
                    "https://cdn.example/android.qcow2",
                    "https://cdn.example/manifest.json",
                )

    def test_remote_disk_download_rejects_https_to_http_redirect(self):
        with tempfile.TemporaryDirectory() as folder:
            response = type("Response", (), {
                "__enter__": lambda self: self,
                "__exit__": lambda self, *args: None,
                "geturl": lambda self: "http://cdn.example/android.qcow2",
                "read": lambda self, limit: b"",
            })()
            with patch.object(bootstrap, "BASE_DIR", Path(folder)), \
                 patch.object(bootstrap.urllib.request, "urlopen", return_value=response):
                with self.assertRaisesRegex(ValueError, "redirected away from HTTPS"):
                    bootstrap.fetch_base(
                        "https://cdn.example/android.qcow2",
                        "a" * 64,
                    )

    def test_remote_disk_without_digest_or_manifest_fails_closed(self):
        with patch.object(bootstrap.urllib.request, "urlopen", side_effect=OSError("missing sidecar")):
            with self.assertRaisesRegex(ValueError, "no HTTPS"):
                bootstrap._manifest_digest("https://cdn.example/android.qcow2")

    def test_remote_download_requires_https_and_supported_disk_suffix(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            bootstrap.fetch_base("http://example.com/base.qcow2", "0" * 64)
        with self.assertRaisesRegex(ValueError, "must end"):
            bootstrap.fetch_base("https://example.com/android.iso", "0" * 64)


if __name__ == "__main__":
    unittest.main()
