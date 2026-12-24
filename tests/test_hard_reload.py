"""Hard reload (F5 / Ctrl+R / Ctrl+F5 / Refresh) contracts.

The desktop shell is a webview with no browser chrome, so the reload keys
and the top-bar Refresh button must cache-bust in-page on every view
(dashboard and MultiPlayer). These tests execute hard-reload.js in Node
against a fake window/document/caches/service-worker, not just grep it.
"""
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "app" / "static"

NODE_HARNESS = r"""
const path = process.argv[2];
function fresh() {
  delete require.cache[require.resolve(path)];
  return require(path);
}
function fakeEnv(href, options = {}) {
  const calls = { replace: [], deleted: [], unregistered: 0, replacedState: [] };
  const listeners = {};
  const win = {
    location: { href, replace: url => calls.replace.push(url) },
    history: { state: null, replaceState: (s, t, url) => calls.replacedState.push(url) },
    navigator: {
      serviceWorker: {
        getRegistrations: async () => [{ unregister: async () => { calls.unregistered += 1; return true; } }],
      },
    },
    caches: {
      keys: options.cacheKeysReject
        ? async () => { throw new Error('cache storage unavailable'); }
        : async () => ['monkeybot-shell-v2', 'monkeybot-shell-v3', 'other-app-cache'],
      delete: async key => { calls.deleted.push(key); return true; },
    },
  };
  const doc = { addEventListener: (type, fn, capture) => { listeners[type] = { fn, capture }; } };
  return { win, doc, calls, listeners };
}
const tick = () => new Promise(resolve => setTimeout(resolve, 30));
async function keyScenario(href, event, options) {
  const api = fresh();
  const env = fakeEnv(href, options);
  api.wire(env.win, env.doc);
  let prevented = false;
  env.listeners.keydown.fn({ preventDefault: () => { prevented = true; }, ...event });
  await tick();
  return { prevented, capture: env.listeners.keydown.capture, ...env.calls };
}
(async () => {
  const api = fresh();
  const out = {};
  out.keyMatrix = {
    f5: api.isHardReloadKey({ key: 'F5' }),
    ctrlF5: api.isHardReloadKey({ key: 'F5', ctrlKey: true }),
    ctrlR: api.isHardReloadKey({ key: 'r', ctrlKey: true }),
    ctrlShiftR: api.isHardReloadKey({ key: 'R', ctrlKey: true, shiftKey: true }),
    cmdR: api.isHardReloadKey({ key: 'r', metaKey: true }),
    plainR: api.isHardReloadKey({ key: 'r' }),
    ctrlK: api.isHardReloadKey({ key: 'k', ctrlKey: true }),
    altF5: api.isHardReloadKey({ key: 'F5', altKey: true }),
  };
  out.multiplayerF5 = await keyScenario(
    'http://localhost:8000/?view=multiplayer#fleet', { key: 'F5' });
  out.dashboardCtrlR = await keyScenario(
    'http://localhost:8000/', { key: 'r', ctrlKey: true });
  out.ctrlF5 = await keyScenario(
    'http://localhost:8000/?view=multiplayer', { key: 'F5', ctrlKey: true });
  out.plainR = await keyScenario('http://localhost:8000/', { key: 'r' });
  out.cacheFailureStillReloads = await keyScenario(
    'http://localhost:8000/', { key: 'F5' }, { cacheKeysReject: true });
  // Refresh button click (capture phase, before the page's data-refresh).
  {
    const clickApi = fresh();
    const env = fakeEnv('http://localhost:8000/?view=multiplayer');
    clickApi.wire(env.win, env.doc);
    let prevented = false; let stopped = false;
    const button = { closest: sel => (sel === '[data-hard-reload]' ? button : null) };
    env.listeners.click.fn({
      target: button,
      preventDefault: () => { prevented = true; },
      stopPropagation: () => { stopped = true; },
    });
    await tick();
    out.refreshClick = { prevented, stopped, capture: env.listeners.click.capture, ...env.calls };
    const other = fakeEnv('http://localhost:8000/');
    fresh().wire(other.win, other.doc);
    other.listeners.click.fn({
      target: { closest: () => null }, preventDefault: () => {}, stopPropagation: () => {},
    });
    await tick();
    out.otherClick = other.calls;
  }
  // Landing from a hard reload strips the bust param, keeps the view.
  {
    const env = fakeEnv('http://localhost:8000/?view=multiplayer&_mb_reload=123#fleet');
    fresh().wire(env.win, env.doc);
    out.stripped = env.calls.replacedState;
  }
  console.log(JSON.stringify(out));
})().catch(error => { console.error(error); process.exit(1); });
"""


class HardReloadPageContractTests(unittest.TestCase):
    def test_both_views_load_hard_reload_and_mark_refresh(self):
        index = (STATIC / "index.html").read_text(encoding="utf-8")
        multiplayer = (STATIC / "multiplayer.html").read_text(encoding="utf-8")
        for page in (index, multiplayer):
            self.assertIn('<script defer src="/static/hard-reload.js"></script>', page)
            self.assertIn("data-hard-reload", page)
            self.assertIn("F5 / Ctrl+R", page)
        self.assertIn('id="refreshAll" data-hard-reload', index)
        self.assertIn('id="refresh" data-hard-reload', multiplayer)
        # Internal data-refresh functions stay for polling/post-action use.
        self.assertIn("async function refreshAll()", index)
        self.assertIn("async function refresh()", multiplayer)

    def test_service_worker_bypasses_cache_for_hard_reload(self):
        sw = (STATIC / "sw.js").read_text(encoding="utf-8")
        self.assertIn("monkeybot-shell-v3", sw)
        self.assertIn("'/static/hard-reload.js'", sw)
        self.assertIn("url.searchParams.has('_mb_reload')", sw)
        self.assertIn("request.cache === 'reload'", sw)
        self.assertIn("'CLEAR_CACHES'", sw)
        # MultiPlayer must never be cached as the dashboard offline fallback.
        self.assertIn("!== 'multiplayer'", sw)
        self.assertIn("url.pathname.startsWith('/api/')", sw)

    def test_pwa_registrar_never_http_caches_worker_script(self):
        registrar = (STATIC / "pwa.js").read_text(encoding="utf-8")
        self.assertIn("updateViaCache: 'none'", registrar)

    def test_desktop_update_toast_hard_reloads(self):
        launcher = (ROOT / "app" / "desktop_launcher.py").read_text(encoding="utf-8")
        self.assertIn("window.monkeybotHardReload", launcher)


class HardReloadStaticHeaderTests(unittest.TestCase):
    def test_text_assets_revalidate_so_hard_reload_gets_new_build(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.main import UTF8StaticFiles

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "index.html").write_text("<p>MonkeyBot</p>", encoding="utf-8")
            (root / "app.js").write_text("const x = 1;", encoding="utf-8")
            (root / "app.css").write_text("body { color: red; }", encoding="utf-8")
            (root / "manifest.webmanifest").write_text("{}", encoding="utf-8")
            (root / "whats-new.json").write_text("{}", encoding="utf-8")
            static_app = FastAPI()
            static_app.mount(
                "/", UTF8StaticFiles(directory=folder, html=True), name="static"
            )
            with TestClient(static_app) as client:
                for path in (
                    "/",
                    "/app.js",
                    "/app.css",
                    "/manifest.webmanifest",
                    "/whats-new.json",
                ):
                    with self.subTest(path=path):
                        response = client.get(path)
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(
                            response.headers.get("cache-control"), "no-cache"
                        )


@unittest.skipUnless(shutil.which("node"), "node is required to execute hard-reload.js")
class HardReloadExecutionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as folder:
            harness = Path(folder) / "harness.cjs"
            harness.write_text(NODE_HARNESS, encoding="utf-8")
            result = subprocess.run(
                ["node", str(harness), str(STATIC / "hard-reload.js")],
                capture_output=True,
                text=True,
                timeout=60,
            )
        if result.returncode != 0:
            raise AssertionError(f"node harness failed:\n{result.stdout}\n{result.stderr}")
        cls.out = json.loads(result.stdout.strip().splitlines()[-1])

    def test_key_matrix(self):
        self.assertEqual(
            self.out["keyMatrix"],
            {
                "f5": True,
                "ctrlF5": True,
                "ctrlR": True,
                "ctrlShiftR": True,
                "cmdR": True,
                "plainR": False,
                "ctrlK": False,
                "altF5": False,
            },
        )

    def test_f5_on_multiplayer_clears_shell_and_busts_url_keeping_view(self):
        run = self.out["multiplayerF5"]
        self.assertTrue(run["prevented"])
        self.assertTrue(run["capture"])
        self.assertEqual(
            sorted(run["deleted"]), ["monkeybot-shell-v2", "monkeybot-shell-v3"]
        )
        self.assertEqual(run["unregistered"], 1)
        self.assertEqual(len(run["replace"]), 1)
        self.assertIn("view=multiplayer", run["replace"][0])
        self.assertIn("_mb_reload=", run["replace"][0])
        self.assertTrue(run["replace"][0].endswith("#fleet"))

    def test_ctrl_r_and_ctrl_f5_reload(self):
        for name in ("dashboardCtrlR", "ctrlF5"):
            with self.subTest(name=name):
                self.assertEqual(len(self.out[name]["replace"]), 1)
                self.assertIn("_mb_reload=", self.out[name]["replace"][0])

    def test_plain_r_and_other_clicks_do_not_reload(self):
        self.assertEqual(self.out["plainR"]["replace"], [])
        self.assertFalse(self.out["plainR"]["prevented"])
        self.assertEqual(self.out["otherClick"]["replace"], [])

    def test_refresh_button_hard_reloads_in_capture_phase(self):
        run = self.out["refreshClick"]
        self.assertTrue(run["prevented"])
        self.assertTrue(run["stopped"])
        self.assertTrue(run["capture"])
        self.assertEqual(len(run["replace"]), 1)
        self.assertIn("view=multiplayer", run["replace"][0])

    def test_cache_failure_never_blocks_reload(self):
        self.assertEqual(len(self.out["cacheFailureStillReloads"]["replace"]), 1)

    def test_bust_param_stripped_on_landing_keeping_view_and_hash(self):
        self.assertEqual(
            self.out["stripped"], ["http://localhost:8000/?view=multiplayer#fleet"]
        )


if __name__ == "__main__":
    unittest.main()
