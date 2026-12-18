import pytest

from app.universal_game_signals import (
    button_cost_safe, detect_action_buttons, detect_notification_badges,
)

cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")


def test_button_cost_safety_is_scoped_to_button_text():
    assert button_cost_safe("Claim")
    assert button_cost_safe("Collect")
    assert not button_cost_safe("$4.99")
    assert not button_cost_safe("USD 5")
    assert not button_cost_safe("Buy")
    assert not button_cost_safe("Top-up")
    assert not button_cost_safe("💎 50")


def test_badge_detector_finds_red_dot_and_excludes_avatar_corner():
    image = np.zeros((400, 700, 3), dtype=np.uint8)
    cv2.circle(image, (30, 30), 9, (0, 0, 255), -1)  # player/VIP corner: excluded
    cv2.circle(image, (350, 100), 9, (0, 0, 255), -1)
    rows = detect_notification_badges(image)
    assert len(rows) == 1
    assert rows[0]["kind"] == "red_dot"
    assert rows[0]["center_x"] == 350


def test_action_detector_ocr_is_limited_to_button_crop_and_rejects_price():
    image = np.zeros((360, 640, 3), dtype=np.uint8)
    cv2.rectangle(image, (230, 260), (410, 310), (0, 190, 0), -1)
    seen = []
    def ocr(crop):
        seen.append(crop.shape[:2])
        return "Claim $4.99"
    buttons = detect_action_buttons(image, ocr=ocr)
    assert buttons
    assert seen
    assert all(button["tap_approved"] is False for button in buttons)


def test_action_detector_fails_closed_when_button_ocr_is_unavailable():
    image = np.zeros((360, 640, 3), dtype=np.uint8)
    cv2.rectangle(image, (230, 260), (410, 310), (0, 190, 0), -1)
    buttons = detect_action_buttons(image)
    assert buttons
    assert all(button["tap_approved"] is False for button in buttons)
