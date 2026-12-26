"""1-Click Auto-Setup must never load nothing (Antonio live, 2026-12-25).

Clicking Auto-Setup while another action held the shared ``busy`` flag opened
the live modal and then silently returned, leaving "Waiting for setup
worker..." forever. A finished needs_action stage also said "Follow the next
action shown below" with nothing shown below. These pins keep the execution
path honest: busy clicks wait and say so, the start request times out, the
modal shows the real next step, and every terminal backend stage carries a
message + next_step.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "app" / "static" / "multiplayer.html").read_text(encoding="utf-8")
MAIN = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
MANAGER = (ROOT / "app" / "monkey_emulator_manager.py").read_text(encoding="utf-8")


def test_busy_click_is_never_silently_swallowed():
    assert "if(busy)return;busy=true" not in HTML
    assert "will start as soon as it finishes" in HTML
    # Auto-Setup waits out the current action instead of dying in the modal.
    assert "Waiting for the current action to finish, then Auto-Setup starts automatically" in HTML
    assert "Auto-Setup did not start" in HTML


def test_auto_setup_start_request_has_a_timeout():
    assert "request('api/monkey-emulator/auto-provision-all',{finalize},'POST',30000)" in HTML
    assert "async function request(path,payload,method,timeoutMs)" in HTML


def test_modal_shows_the_real_next_step():
    assert 'id="setupLiveNext"' in HTML
    assert "result.next_step||snapshot.next_step" in HTML
    assert "<b>Next step:</b> " in HTML
    # The old dead-end copy is gone from every layer.
    assert "Follow the next action shown below" not in HTML
    assert "Follow the next action shown below" not in MAIN
    assert "review the returned next step" not in MANAGER


def test_every_real_stage_maps_to_a_step():
    for stage in ("extract_kernel", "format_disk", "write_system",
                  "confirm_install", "finalize_disk", "android_base_ready",
                  "android_boot_not_verified", "game_not_verified",
                  "finalize_marker"):
        assert stage in HTML, stage


def test_backend_terminal_stages_carry_message_and_next_step():
    for source in (MAIN, MANAGER):
        for stage in ("android_base_ready", "android_boot_not_verified",
                      "game_not_verified", "ready"):
            assert stage in source, stage
        assert "next_step" in source
    assert 'message=message[:400], next_step=next_step[:400]' in MAIN


def test_finalize_state_survives_a_refresh():
    assert "monkeyAutoSetupFinalize" in HTML
    assert "Complete Auto-Setup after Android Install" in HTML


def test_no_extract_local_ui_official_store_only():
    assert "Extract Local" not in HTML
    assert "extract-local-apk" not in HTML
    assert "official Google Play Store" in HTML


def test_failure_never_shows_100_percent():
    assert "state:'failed',stage:'error',progress:100" not in HTML
    assert "lastSetupProgress" in HTML
    assert 'state="failed", stage="error", progress=100' not in MAIN


def test_needs_action_wording_counts_remaining_steps_honestly():
    # Live 2026-12-26: paused at Step 2/4 the title said "Setup needs one
    # more step", understating two remaining steps.
    assert "Setup needs one more step" not in HTML
    assert "Setup paused at step " in HTML
    assert "stage.number" in HTML
    assert "Setup needs your attention" in HTML
