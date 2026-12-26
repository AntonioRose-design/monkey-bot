"""Offline browser states: human copy, a way back, no empty void.

MonkeyBot (index.html) and MultiPlayer (multiplayer.html) opened in a
browser while MonkeyBot Desktop is not running must say so in plain
words and offer Retry where the user is looking — not dev jargon over
an empty panel. MonkeyEmu boot proof must read as not-proven until the
backend says android_boot_verified.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "app/static/index.html").read_text(encoding="utf-8")
MULTI = (ROOT / "app/static/multiplayer.html").read_text(encoding="utf-8")


def test_monkeybot_offline_login_offers_retry_and_steps():
    assert 'id="offlineHelp"' in INDEX
    assert 'id="offlineRetry"' in INDEX
    assert "MonkeyBot is not running on this PC yet." in INDEX
    assert "Open <b>MonkeyBot Desktop</b> on this PC." in INDEX
    assert "byId('offlineRetry').addEventListener('click'" in INDEX
    # showLogin must not hide the offline help when the engine is down.
    assert "setConnection(localApiReady?'locked':'offline')" in INDEX
    assert "help.hidden=value!=='offline'" in INDEX


def test_monkeybot_offline_copy_has_no_dev_jargon():
    for jargon in (
        "LOCAL API OFFLINE",
        "LOCAL API STARTING",
        "local API",
        "Local API",
        "MONKEY_BOT_BETA_ACCESS_KEY",
        "Discord OAuth",
        "API bound to 127.0.0.1",
        "revoke task leases",
    ):
        assert jargon not in INDEX, jargon
    assert "MonkeyBot on this PC · not running" in INDEX
    assert "Your nests will appear here once MonkeyBot is running" in INDEX


def test_multiplayer_selector_offline_replaces_finding_void():
    # Boot failure replaces the perpetual "Finding your nests…" list with
    # an offline card + Retry inside the startup selector itself.
    assert 'id="acctRetry"' in MULTI
    assert "MonkeyBot is not running on this PC yet.</b>" in MULTI
    assert "event.target.closest('#acctRetry')" in MULTI
    assert "$('acctSelectAll').disabled=true" in MULTI
    # Select all/none start disabled until nests actually load.
    assert 'id="acctSelectAll" disabled' in MULTI
    assert 'id="acctSelectNone" disabled' in MULTI


def test_multiplayer_offline_copy_has_no_dev_jargon():
    for jargon in (
        "ENGINE ERROR",
        "LOCAL ENGINE CONNECTED",
        "GUEST LIST DEGRADED",
        "health check",
        "Local API returned",
        "local MonkeyBot engine",
        "LIVE HOST PROVISIONING",
        "provisioning logs",
        "provisioning worker",
        "com.global.antgame",
        "Host discovery",
    ):
        assert jargon not in MULTI, jargon
    assert "MonkeyBot on this PC · ready" in MULTI
    assert "Not connected" in MULTI


def test_monkeyemu_boot_proof_is_honest_until_verified():
    assert "data.android_boot_verified?'Booted ✓ — proven on this PC':'Not booted yet'" in INDEX
    assert "ANDROID BOOT VERIFIED" not in INDEX
    assert "first start — proving monkeyemu-01 boots" in MULTI.lower()
