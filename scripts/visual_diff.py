#!/usr/bin/env python3
"""Free Playwright screenshot-diff gate for MonkeyBot (no paid service).

Serves app/ locally (pages at /static/*.html, as the real server mounts them), screenshots the dashboard + MultiPlayer pages at
desktop and phone sizes with animations frozen and external network blocked,
then pixel-diffs against committed baselines in tests/visual-baselines/.

Bootstrap rule (honest, not a silent pass): if a baseline is missing, the
fresh screenshot is written as the baseline, printed as BOOTSTRAP, and the
run passes so CI can upload it as an artifact. Once that PNG is committed,
every later run is enforced: >1% of pixels changing by >24/255 fails.

Intentional UI change:  python scripts/visual_diff.py --update
then commit the changed PNGs in tests/visual-baselines/.
"""
from __future__ import annotations

import argparse
import functools
import http.server
import shutil
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASELINES = ROOT / "tests" / "visual-baselines"
ARTIFACTS = ROOT / "visual-artifacts"
PAGES = [
    ("monkeybot-dashboard", "app", "/static/index.html"),
    ("monkeybot-multiplayer", "app", "/static/multiplayer.html"),
]
VIEWPORTS = [("desktop", 1280, 800), ("mobile", 390, 844)]
MAX_DIFF_RATIO = 0.01
CHANNEL_THRESHOLD = 24
FREEZE_CSS = (
    "*,*::before,*::after{animation:none!important;transition:none!important;"
    "caret-color:transparent!important;scroll-behavior:auto!important}"
)


def serve(directory: Path) -> tuple[http.server.ThreadingHTTPServer, int]:
    class QuietHandler(http.server.SimpleHTTPRequestHandler):
        def log_message(self, *args):  # keep CI logs readable
            pass

    handler = functools.partial(QuietHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, server.server_address[1]


def diff_ratio(baseline: Path, actual: Path, diff_out: Path) -> float:
    from PIL import Image

    base = Image.open(baseline).convert("RGB")
    act = Image.open(actual).convert("RGB")
    if base.size != act.size:
        raise ValueError(f"size changed {base.size} -> {act.size}")
    width, height = base.size
    base_px, act_px = base.load(), act.load()
    diff = Image.new("RGB", base.size, (0, 0, 0))
    diff_px = diff.load()
    changed = 0
    for y in range(height):
        for x in range(width):
            delta = max(abs(a - b) for a, b in zip(base_px[x, y], act_px[x, y]))
            if delta > CHANNEL_THRESHOLD:
                changed += 1
                diff_px[x, y] = (255, 0, 255)
            else:
                r, g, b = act_px[x, y]
                diff_px[x, y] = (r // 4, g // 4, b // 4)
    diff.save(diff_out)
    return changed / (width * height)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--update", action="store_true",
                        help="overwrite baselines with fresh screenshots")
    args = parser.parse_args()
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("FAIL: playwright not installed. Run: pip install playwright Pillow"
              " && python -m playwright install chromium")
        return 2

    BASELINES.mkdir(parents=True, exist_ok=True)
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    servers: dict[str, int] = {}
    failures: list[str] = []
    bootstrapped: list[str] = []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        for name, serve_dir, path in PAGES:
            if serve_dir not in servers:
                _, servers[serve_dir] = serve(ROOT / serve_dir)
            port = servers[serve_dir]
            for label, width, height in VIEWPORTS:
                shot = f"{name}-{label}.png"
                context = browser.new_context(
                    viewport={"width": width, "height": height},
                    device_scale_factor=1,
                    reduced_motion="reduce",
                )
                page = context.new_page()
                # Deterministic + offline: only the local static server may load.
                page.route("**/*", lambda route: route.continue_()
                           if "127.0.0.1" in route.request.url else route.abort())
                page.goto(f"http://127.0.0.1:{port}{path}", wait_until="load",
                          timeout=30000)
                page.add_style_tag(content=FREEZE_CSS)
                page.wait_for_timeout(1200)
                actual = ARTIFACTS / shot
                page.screenshot(path=str(actual))
                context.close()

                baseline = BASELINES / shot
                if args.update or not baseline.exists():
                    shutil.copyfile(actual, baseline)
                    bootstrapped.append(shot)
                    print(f"{'UPDATED' if args.update else 'BOOTSTRAP'} {shot}"
                          " (commit tests/visual-baselines/ to enforce it)")
                    continue
                try:
                    ratio = diff_ratio(baseline, actual, ARTIFACTS / f"diff-{shot}")
                except ValueError as exc:
                    failures.append(f"{shot}: {exc}")
                    print(f"FAIL {shot}: {exc}")
                    continue
                status = "PASS" if ratio <= MAX_DIFF_RATIO else "FAIL"
                print(f"{status} {shot}: {ratio:.4%} pixels changed"
                      f" (limit {MAX_DIFF_RATIO:.0%})")
                if ratio > MAX_DIFF_RATIO:
                    failures.append(f"{shot}: {ratio:.4%} changed")
        browser.close()

    if failures:
        print("\nVisual diff FAILED:\n- " + "\n- ".join(failures))
        print("See visual-artifacts/ (actual + diff-*.png). If the change is"
              " intentional: python scripts/visual_diff.py --update")
        return 1
    if bootstrapped:
        print(f"\nBootstrap only: {len(bootstrapped)} baseline(s) created, not yet"
              " enforced. Commit them (or download the CI artifact) to turn"
              " this into a real diff gate.")
    else:
        print("\nVisual diff passed against committed baselines.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
