"""Execution-path tests: redacted diagnostics export, first-run health,
and the telemetry panel module (run in Node, the way the browser loads it).
"""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.diagnostics import (
    build_diagnostics_bundle, collect_failure_artifacts, first_run_health,
    redact_text, redact_value,
)

ROOT = Path(__file__).resolve().parents[1]
PANEL_JS = ROOT / "app/static/telemetry-panel.js"
INDEX = ROOT / "app/static/index.html"
README = ROOT / "README.md"

# Synthetic credential shapes only -- never real secrets.
SECRETS = [
    "supersecrettokenvalue123",
    "MB1.ELITE.abcdef1234567890payload",
    "ghp_" + "A" * 36,
    "github_pat_" + "B" * 30,
    "sk-" + "c" * 24,
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.signaturepart123",
]


class RedactionTests(unittest.TestCase):
    def test_text_patterns_scrub_every_credential_shape(self):
        text = (
            f"Authorization: Bearer {SECRETS[0]} license_key={SECRETS[1]} "
            f"gh={SECRETS[2]} pat={SECRETS[3]} key={SECRETS[4]} "
            f"jwt {SECRETS[5]} MONKEY_BOT_API_TOKEN=hunter2hunter2 "
            "password: correcthorsebatterystaple "
            r"path C:\Users\antonio\MonkeyBot\logs and /home/antonio/monkey-bot"
        )
        clean = redact_text(text)
        for secret in SECRETS + ["hunter2hunter2",
                                 "correcthorsebatterystaple", "antonio"]:
            self.assertNotIn(secret, clean)
        self.assertIn("[REDACTED]", clean)
        self.assertIn(r"C:\Users\[user]", clean)

    def test_value_redaction_is_recursive_and_key_aware(self):
        clean = redact_value({
            "api_token": SECRETS[0],
            "nested": {"license_key": SECRETS[1], "note": f"Bearer {SECRETS[0]}"},
            "rows": [{"password": "x", "routine": "daily_login"}],
            "count": 3,
        })
        dumped = json.dumps(clean)
        for secret in SECRETS[:2]:
            self.assertNotIn(secret, dumped)
        self.assertEqual(clean["api_token"], "[REDACTED]")
        self.assertEqual(clean["rows"][0]["routine"], "daily_login")
        self.assertEqual(clean["count"], 3)


class BundleTests(unittest.TestCase):
    def test_bundle_redacts_events_failures_telemetry_and_health(self):
        bundle = build_diagnostics_bundle(
            version="0.6.0", instance_id="inst-1",
            events=[{"message": f"failed with Bearer {SECRETS[0]}"}],
            failure_artifacts=[{
                "error": f"token={SECRETS[0]}",
                "traceback": f"File C:\\Users\\antonio\\app.py key {SECRETS[1]}",
                "last_logs": [f"gh {SECRETS[2]}"],
            }],
            telemetry=[{"routine_key": "daily_login", "api_key": SECRETS[4]}],
            health={"checks": [{"detail": f"jwt {SECRETS[5]}"}]},
        )
        dumped = json.dumps(bundle)
        for secret in SECRETS + ["antonio"]:
            self.assertNotIn(secret, dumped)
        self.assertEqual(bundle["bundle"], "MONKEYBOT_AI_DIAGNOSTIC")
        self.assertNotIn("failure_directory", bundle)

    def test_failure_artifacts_confined_and_redacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            failure_dir = Path(tmp)
            (failure_dir / "shot.png").write_bytes(b"\x89PNGdata")
            (failure_dir / "fail1.json").write_text(json.dumps({
                "routine": "daily_login", "timestamp": "2026-12-21T00:00:00Z",
                "error": f"Bearer {SECRETS[0]}",
                "traceback": "tb", "last_logs": [f"key={SECRETS[4]}"],
                "screenshot": "shot.png",
            }), encoding="utf-8")
            (failure_dir / "fail2.json").write_text(json.dumps({
                "routine": "x", "screenshot": "../outside.png",
            }), encoding="utf-8")
            artifacts = collect_failure_artifacts(failure_dir)
        dumped = json.dumps(artifacts)
        self.assertNotIn(SECRETS[0], dumped)
        self.assertNotIn(SECRETS[4], dumped)
        by_routine = {a["routine"]: a for a in artifacts}
        self.assertEqual(by_routine["daily_login"]["screenshot"], "shot.png")
        self.assertGreater(by_routine["daily_login"]["screenshot_bytes"], 0)
        # Traversal attempt: name is kept only if the file is inside.
        self.assertIsNone(by_routine["x"]["screenshot"])

    def test_missing_failure_dir_is_empty_not_error(self):
        self.assertEqual(
            collect_failure_artifacts(Path("/nonexistent/failures")), [])


def _health(**overrides):
    probes = {
        "db_probe": lambda: {"name": "monkey-bot.sqlite3", "tables": 20,
                             "bytes": 1024},
        "adb_probe": lambda: "/usr/bin/adb",
        "emulator_probe": lambda: {"registered": 2,
                                   "by_status": {"online": 1, "offline": 1}},
        "ocr_probe": lambda: "ready",
        "ram_probe": lambda: {"logical_cpus": 8,
                              "available_memory_mb": 8192},
    }
    probes.update(overrides)
    return first_run_health(**probes)


class FirstRunHealthTests(unittest.TestCase):
    def test_all_ready_is_ok(self):
        health = _health()
        self.assertEqual(health["status"], "ok")
        self.assertEqual(
            [c["id"] for c in health["checks"]],
            ["database", "adb", "emulator", "ocr", "ram"])
        self.assertTrue(all(c["status"] == "ok" for c in health["checks"]))

    def test_first_run_warnings_carry_next_steps(self):
        health = _health(
            adb_probe=lambda: None,
            emulator_probe=lambda: {"registered": 0, "by_status": {}},
            ocr_probe=lambda: "tesseract_executable_not_found",
            # The live 2026-12-21 failure: host budget 0 stalls admission.
            ram_probe=lambda: {"logical_cpus": 4, "available_memory_mb": 512},
        )
        self.assertEqual(health["status"], "warn")
        by_id = {c["id"]: c for c in health["checks"]}
        for check_id in ("adb", "emulator", "ocr", "ram"):
            self.assertEqual(by_id[check_id]["status"], "warn")
            self.assertTrue(by_id[check_id]["action"], check_id)
        self.assertIn("Scan Host", by_id["emulator"]["action"])
        self.assertIn("512 MB", by_id["ram"]["detail"])

    def test_database_failure_is_fail_and_redacted(self):
        def boom():
            raise RuntimeError(f"cannot open, token={SECRETS[0]}")
        health = _health(db_probe=boom)
        self.assertEqual(health["status"], "fail")
        self.assertNotIn(SECRETS[0], json.dumps(health))

    def test_unknown_ram_warns_instead_of_crashing(self):
        health = _health(ram_probe=lambda: {"available_memory_mb": None})
        ram = [c for c in health["checks"] if c["id"] == "ram"][0]
        self.assertEqual(ram["status"], "warn")


class EndpointTests(unittest.TestCase):
    """Through the real FastAPI app, like the dashboard calls it."""

    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        import app.main as main
        cls.main = main
        cls.temp = tempfile.TemporaryDirectory()
        os.environ["MONKEY_BOT_DB"] = str(Path(cls.temp.name) / "test.sqlite3")
        os.environ["MONKEY_BOT_API_TOKEN"] = "test-only-token"
        cls.context = TestClient(
            main.app, headers={"Authorization": "Bearer test-only-token"})
        cls.client = cls.context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.context.__exit__(None, None, None)
        os.environ.pop("MONKEY_BOT_DB", None)
        os.environ.pop("MONKEY_BOT_API_TOKEN", None)
        cls.temp.cleanup()

    def test_export_downloads_redacted_bundle(self):
        event = {"id": 1, "routine": "daily_login", "level": "ERROR",
                 "message": f"Bearer {SECRETS[0]} license {SECRETS[1]}"}
        with patch.object(self.main, "get_execution_logs",
                          return_value=[event]):
            response = self.client.get("/api/diagnostics/export?limit=10")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("attachment", response.headers["content-disposition"])
        self.assertIn("monkeybot-diagnostics-",
                      response.headers["content-disposition"])
        for secret in SECRETS[:2]:
            self.assertNotIn(secret, response.text)
        payload = response.json()
        self.assertIn("telemetry_routines", payload)
        self.assertIn("first_run_health", payload)
        self.assertEqual(
            [c["id"] for c in payload["first_run_health"]["checks"]],
            ["database", "adb", "emulator", "ocr", "ram"])

    def test_bundle_endpoint_also_redacts(self):
        event = {"id": 1, "routine": "x", "level": "ERROR",
                 "message": f"token={SECRETS[0]}"}
        with patch.object(self.main, "get_execution_logs",
                          return_value=[event]):
            response = self.client.get("/api/diagnostics/bundle")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(SECRETS[0], response.text)
        self.assertNotIn("failure_directory", response.json())

    def test_first_run_health_endpoint_requires_auth(self):
        from fastapi.testclient import TestClient
        anon = TestClient(self.main.app)
        self.assertEqual(anon.get("/api/health/first-run").status_code, 401)
        self.assertEqual(anon.get("/api/diagnostics/export").status_code, 401)
        ok = self.client.get("/api/health/first-run")
        self.assertEqual(ok.status_code, 200, ok.text)
        self.assertIn(ok.json()["status"], ("ok", "warn", "fail"))


@unittest.skipUnless(shutil.which("node"), "node required for panel JS")
class TelemetryPanelJsTests(unittest.TestCase):
    """Execute the panel module in Node: populated, empty, and error states."""

    def _run_node(self, script):
        # Node writes UTF-8 to a pipe; text mode without an explicit
        # encoding decodes with the Windows locale codec (cp1252),
        # mangling the panel's × / · / emoji output into mojibake.
        # The panel path rides in argv so backslashes in a Windows
        # checkout path never need JS string escaping.
        result = subprocess.run(
            ["node", "-e", script, str(PANEL_JS)],
            capture_output=True, text=True, encoding="utf-8",
            timeout=30, cwd=str(ROOT))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_render_helpers_execute(self):
        out = self._run_node("""
const p = require(process.argv[1]);
const rows = p.telemetryRowsHtml([{
  routine_key: 'daily_login', runs_7d: 60, success_rate_7d: 0.983,
  failure_code_breakdown_30d: {ocr_miss: 2, popup_blocked: 1},
  popup_count_30d: 10, popup_survival_rate_30d: 0.9,
  median_duration_ms: 45000, p95_duration_ms: 130000,
  last_outcome: 'success', last_failure_code: null
}, {
  routine_key: '<script>x</script>', runs_7d: 0, success_rate_7d: null,
  failure_code_breakdown_30d: {}, popup_count_30d: 0,
  median_duration_ms: null, p95_duration_ms: null, last_outcome: null
}]);
console.log(rows);
console.log('EMPTY:' + p.telemetryRowsHtml([]));
console.log('ERR:' + p.errorHtml('boom <b>'));
console.log('HEALTH:' + p.healthRowsHtml({checks: [
  {id:'ram', label:'Memory headroom', status:'warn',
    detail:'Only 512 MB available', action:'Close heavy apps.'},
  {id:'database', label:'Local database', status:'ok', detail:'reachable'}
]}));
console.log('HEALTH_EMPTY:' + p.healthRowsHtml(null));
console.log('SUMMARY:' + p.summaryText([{routine_key:'base_rewards',
  runs_7d:2, success_rate_7d:0}], {checks:[{status:'warn'}]}));
console.log('EARLY:' + p.telemetryRowsHtml([{routine_key:'base_rewards',
  runs_7d:2, success_rate_7d:0, failure_code_breakdown_30d:{unknown:1},
  last_outcome:'transient_failure', last_failure_code:'unknown'}]));
""")
        self.assertIn("Daily Login", out)  # human label, not snake_case
        self.assertIn('title="daily_login"', out)  # raw key kept in tooltip
        self.assertIn("98.3%", out)
        self.assertIn("Couldn&#39;t read the screen ×2", out)
        self.assertIn('title="Code: ocr_miss"', out)  # raw code in tooltip
        self.assertNotIn(">ocr_miss", out)
        self.assertIn("10 seen · 90% survived", out)
        self.assertIn("45s", out)
        self.assertIn("2m 10s", out)
        self.assertIn("Needs first runs", out)
        self.assertNotIn("<script>x</script>", out)  # escaped
        self.assertIn("No routine runs recorded yet", out)
        self.assertIn('role="alert"', out)
        self.assertIn('data-health-status="warn"', out)
        self.assertIn("Close heavy apps.", out)
        self.assertIn("Health check has not run yet", out)
        self.assertIn("1 routine tracked · 2 runs this week"
                      " · tap Show results for the numbers"
                      " · ⚠️ 1 health warning", out)
        self.assertIn("Base Rewards", out)
        self.assertIn("0% so far", out)
        self.assertIn("too early to judge", out)
        self.assertIn("No clear reason recorded ×1", out)

    def test_panel_wired_in_index(self):
        html = INDEX.read_text(encoding="utf-8")
        # Antonio 2026-12-24: telemetry collapsed by default under the
        # hero (no raw % wall as front door); tap Show results to expand.
        # Full table + health list in nested Details, also collapsed
        # (see tests/test_top_page_telemetry.py for the full contract).
        self.assertIn('<details id="telemetryPanel" class="panel"', html)
        self.assertNotIn('<details id="telemetryPanel" class="panel" open', html)
        self.assertIn('<details id="telemetryDetails">', html)
        self.assertNotIn('<details id="telemetryDetails" open', html)
        self.assertIn('id="telemetryTopPage"', html)
        self.assertIn('id="telemetrySummary"', html)
        for marker in ('id="telemetryPanel"', 'id="telemetryRows"',
                       'id="firstRunHealthList"', 'id="exportDiagnostics"',
                       'id="telemetryRefresh"', 'aria-live="polite"',
                       '<script src="/static/telemetry-panel.js" defer></script>'):
            self.assertIn(marker, html)
        js = PANEL_JS.read_text(encoding="utf-8")
        for endpoint in ("/api/telemetry/routines", "/api/health/first-run",
                         "/api/diagnostics/export"):
            self.assertIn(endpoint, js)


class ReadmeTests(unittest.TestCase):
    def test_top_is_simple_mode_first_and_honest(self):
        readme = README.read_text(encoding="utf-8")
        top = readme[:readme.index("## Install")]
        self.assertIn("Simple Mode", top)
        self.assertLess(top.index("Simple Mode"),
                        top.index("## Honest status"))
        self.assertIn("Shield protection is never gated", top)
        self.assertIn("Download diagnostics", top)
        self.assertNotIn("BeardAI", readme)
        self.assertNotRegex(top, r"\$\d")


if __name__ == "__main__":
    unittest.main()
