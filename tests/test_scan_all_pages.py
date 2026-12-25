"""Desktop scan-all button: MonkeyBot + MultiPlayer, one bundle."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "app/static/scan-all.js").read_text(encoding="utf-8")


def test_both_desktop_pages_load_scan_all():
    for page in ("index.html", "multiplayer.html"):
        html = (ROOT / "app/static" / page).read_text(encoding="utf-8")
        assert html.count('/static/scan-all.js') == 1, page
        assert "SCAN ALL PAGES" in JS


def test_scan_crawls_both_universes_one_bundle():
    assert "monkeybot" in JS and "multiplayer" in JS
    assert "'/?view=multiplayer'" in JS
    assert "ant-legion-all-pages-scan" in JS
    assert "Scanning " in JS  # progress


def test_delivery_honest_and_scrubbed():
    # Clean replacement 2026-12-25: delivery via the local backend route,
    # which saves to Downloads and forwards with the relay host credential.
    # The old client-side admin-session/blob-download path is deleted.
    assert "fetch('/api/scan-report'" in JS
    assert "monkeyBotSessionToken" in JS
    assert "Scan sent to Discord" in JS
    assert "saved to Downloads" in JS
    assert "No admin session" not in JS
    assert "createObjectURL" not in JS and "supabaseToken" not in JS
    assert "[scrubbed]" in JS and "[jwt]" in JS
    assert "sk_live" not in JS and "SCAN_REPORT_WEBHOOK" not in JS
