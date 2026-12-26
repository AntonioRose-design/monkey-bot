from PIL import Image, ImageDraw
from types import SimpleNamespace

from app.automation import CATALOG
from app.runtime_worker import DAILY_LOGIN_ENTRY_LABELS, DAILY_LOGIN_DESTINATION_LABELS, DAILY_LOGIN_CLAIM_LABELS
from app.vision_verifier import (
    nest_hud_gift_center_ladybug_anchor,
    daily_login_region_is_safe,
    daily_login_gold_claim_button,
    daily_login_back_anchor,
)


def _ladybug_frame(scene="nest_hud"):
    image = Image.new("RGB", (1000, 1000), "black")
    draw = ImageDraw.Draw(image)
    # Synthetic red body + gold shell in the bounded Ladybug detection window.
    draw.ellipse((830, 320, 845, 335), fill=(225, 35, 45))
    draw.ellipse((847, 318, 864, 338), fill=(235, 165, 35))
    return {"image": image, "vision_intelligence_v4": {"scene": scene}, "regions": []}


def test_daily_login_only_exposes_ladybug_entry_and_login_gift_destination():
    assert set(DAILY_LOGIN_ENTRY_LABELS) == {"Gift Center", "Ladybug"}
    assert DAILY_LOGIN_DESTINATION_LABELS == ("Login Gift",)
    assert set(DAILY_LOGIN_CLAIM_LABELS) == {"Claim All", "Claim"}


def test_daily_login_catalog_is_marked_developer_verified():
    assert CATALOG["daily_login_rewards"][3] is True


def test_gift_center_ladybug_anchor_is_at_the_verified_nest_hud_position():
    inspection = _ladybug_frame()
    anchor = nest_hud_gift_center_ladybug_anchor(inspection)
    assert anchor is not None
    assert anchor["label"] == "Gift Center Ladybug"
    assert anchor["anchor_id"] == "ant_legion.nest_hud.gift_center.ladybug"
    assert abs((anchor["left"] + anchor["width"] / 2) / 1000 - 0.85) < 0.01
    # Tap follows the detected badge centroid (~0.328), not a fixed box.
    assert abs((anchor["top"] + anchor["height"] / 2) / 1000 - 0.328) < 0.01


def test_ladybug_anchor_refuses_non_nest_screens_and_forbidden_icon_overlap():
    assert nest_hud_gift_center_ladybug_anchor(_ladybug_frame("gift_center")) is None
    inspection = _ladybug_frame()
    inspection["regions"] = [{
        "label": "1st Top-up Rebate", "left": 840, "top": 325,
        "width": 45, "height": 25, "confidence": 98,
    }]
    assert nest_hud_gift_center_ladybug_anchor(inspection) is None


def test_daily_login_target_rejects_paid_price_or_pass_control_overlap():
    image = Image.new("RGB", (1000, 1000), "black")
    claim = {"label": "Claim All", "left": 470, "top": 930, "width": 60, "height": 25, "confidence": 98}
    inspection = {"image": image, "regions": [
        claim,
        {"label": "$4.99", "left": 525, "top": 928, "width": 45, "height": 24, "confidence": 98},
    ]}
    assert not daily_login_region_is_safe(
        inspection, claim, expected_label="Claim All",
        x_bounds=(0.35, 0.65), y_bounds=(0.80, 0.995),
    )


def test_daily_login_target_accepts_exact_label_in_expected_position():
    image = Image.new("RGB", (1000, 1000), "black")
    claim = {"label": "Claim All", "left": 470, "top": 930, "width": 60, "height": 25, "confidence": 98}
    inspection = {"image": image, "regions": [claim]}
    assert daily_login_region_is_safe(
        inspection, claim, expected_label="Claim All",
        x_bounds=(0.35, 0.65), y_bounds=(0.80, 0.995),
    )


def test_daily_login_claim_requires_a_gold_button_not_just_claim_ocr():
    image = Image.new("RGB", (1000, 1000), "black")
    claim = {"label": "Claim", "left": 480, "top": 930, "width": 40, "height": 20, "confidence": 98}
    assert not daily_login_gold_claim_button(image, claim)
    ImageDraw.Draw(image).rounded_rectangle((450, 900, 550, 970), radius=12, fill=(230, 165, 35))
    assert daily_login_gold_claim_button(image, claim)


def test_back_anchor_is_only_available_on_recognized_gift_center_child_pages():
    image = Image.new("RGB", (1000, 1000), "black")
    child = {"image": image, "vision_intelligence_v4": {"scene": "gift_center"},
             "text": "Login Gift", "regions": []}
    anchor = daily_login_back_anchor(child)
    assert anchor is not None
    assert abs((anchor["left"] + anchor["width"] / 2) / 1000 - 0.08) < 0.01
    assert abs((anchor["top"] + anchor["height"] / 2) / 1000 - 0.04) < 0.01
    assert daily_login_back_anchor({
        "image": image, "vision_intelligence_v4": {"scene": "nest_hud"},
        "text": "Login Gift", "regions": [],
    }) is None
