from types import SimpleNamespace

from app.runtime_worker import DAILY_LOGIN_ENTRY_LABELS, DAILY_LOGIN_DESTINATION_LABELS, DAILY_LOGIN_CLAIM_LABELS
from app.vision_verifier import nest_hud_events_anchor


def test_daily_login_uses_live_entrance_ocr_aliases():
    assert {"Entrance", "Entra", "Anniversary", "Annivers", "Commander", "Comma", "VIP"} <= set(DAILY_LOGIN_ENTRY_LABELS)
    assert {"Events", "Benefit", "Bonus", "Sign-In", "Welfare"} <= set(DAILY_LOGIN_ENTRY_LABELS)


def test_daily_login_targets_ladybug_gift_center_before_login_gift():
    assert {"Gift Center", "Ladybug"} <= set(DAILY_LOGIN_ENTRY_LABELS)
    assert DAILY_LOGIN_DESTINATION_LABELS[0] == "Login Gift"


def test_daily_login_destination_and_claim_labels_cover_live_controls():
    assert {"Daily Sign-In", "Sign-In", "Check-In"} <= set(DAILY_LOGIN_DESTINATION_LABELS)
    assert {"Free", "Claim", "Collect"} <= set(DAILY_LOGIN_CLAIM_LABELS)


def test_nest_hud_events_anchor_uses_live_entrance_coordinates():
    image = SimpleNamespace(width=1000, height=1000)
    inspection = {"image": image, "vision_intelligence_v4": {"scene": "nest_hud"}}
    anchor = nest_hud_events_anchor(inspection)
    assert anchor is not None
    center_x = (anchor["left"] + anchor["width"] / 2) / image.width
    center_y = (anchor["top"] + anchor["height"] / 2) / image.height
    assert abs(center_x - 0.73) < 0.01
    assert abs(center_y - 0.10) < 0.01
    assert anchor["spatial_memory_fallback"] is True
    assert anchor["source_scene"] == "nest_hud"


def test_nest_hud_events_anchor_refuses_non_nest_scenes():
    image = SimpleNamespace(width=1000, height=1000)
    inspection = {"image": image, "vision_intelligence_v4": {"scene": "event_center"}}
    assert nest_hud_events_anchor(inspection) is None
