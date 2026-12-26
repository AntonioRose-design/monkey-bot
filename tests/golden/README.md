# Golden screens

Regression fixtures for perception + popup decisions. Each case is an
inspection (scene + OCR regions) with the expected decision, so a vision
change that would tap the wrong thing fails in CI instead of in the fleet.

## Adding a real captured screen (Antonio)

1. When a routine hits a popup/scene MonkeyBot mishandles, save the
   screenshot plus the inspection JSON from the run/telemetry evidence.
2. Add a case to `cases.json`: name it after the popup/scene, paste the
   inspection (scene, text, regions with confidences), and set
   `expected` to the *correct* decision (`popup_class`, `popup_action`,
   `safe_control` label or `null`).
3. Run `python -m unittest tests.test_perception_golden`. If it fails,
   the fixture just proved a real bug — fix perception/policy until the
   golden decision passes, never edit the expectation to match a wrong tap.
4. Screenshots themselves can live beside the JSON for human reference;
   the harness asserts on the inspection data so CI needs no emulator.

Synthetic cases ship first so the harness is proven before real captures
arrive; replace/extend them with live evidence over time.
