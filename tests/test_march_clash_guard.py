"""March-clash guard: no dispatch to an occupied/contested tile (Beard)."""
import unittest

from PIL import Image, ImageDraw

from app.march_clash_guard import (
    FAILURE_CODE,
    GuardVerdict,
    not_clear_ocr_kind,
    evaluate_tile_clear,
    run_guarded_dispatch,
)

EMPTY = "Empty Food Tile Level 2 Unoccupied Gather"
SIZE = (640, 480)


def frame():
    return Image.new("RGB", SIZE, (70, 110, 60))


def verdict(frame_a, frame_b, **kwargs):
    kwargs.setdefault("text_a", EMPTY)
    kwargs.setdefault("text_b", EMPTY)
    kwargs.setdefault("resource", "Food")
    kwargs.setdefault("level", 2)
    return evaluate_tile_clear(frame_a, frame_b, **kwargs)


class EvaluateTileClearTests(unittest.TestCase):
    def test_static_empty_tile_passes(self):
        result = verdict(frame(), frame())
        self.assertTrue(result.clear)
        self.assertEqual(result.kind, "clear")
        self.assertIsNone(result.failure_code)
        self.assertEqual(result.evidence["resource"], "Food")
        self.assertEqual(result.evidence["level"], 2)
        self.assertTrue(result.evidence["frame_a_fingerprint"])

    def test_occupied_nameplate_near_target_blocks(self):
        nameplate = {"left": 280, "top": 200, "width": 90, "height": 18,
                     "owner_color": "red", "label": "red player banner"}
        result = verdict(frame(), frame(), occupied_b=[nameplate])
        self.assertFalse(result.clear)
        self.assertEqual(result.kind, "occupied_nameplate")
        self.assertEqual(result.failure_code, FAILURE_CODE)

    def test_far_nameplate_outside_tile_roi_does_not_block(self):
        far = {"left": 0, "top": 0, "width": 60, "height": 14,
               "owner_color": "blue", "label": "blue player banner"}
        self.assertTrue(verdict(frame(), frame(), occupied_a=[far]).clear)

    def test_contested_ocr_blocks(self):
        for text, kind in (
            ("Tile Occupied Gather", "ocr_occupied"),
            ("Contested tile", "ocr_contested"),
            ("Another player is marching to this tile",
             "ocr_other_player_marching"),
            ("Already gathering", "ocr_already_gathering"),
        ):
            with self.subTest(text=text):
                result = verdict(frame(), frame(), text_b=text)
                self.assertFalse(result.clear)
                self.assertEqual(result.kind, kind)

    def test_unoccupied_is_not_occupied(self):
        self.assertIsNone(not_clear_ocr_kind("Tile is Unoccupied"))
        self.assertTrue(verdict(frame(), frame()).clear)

    def test_inbound_march_line_between_frames_blocks(self):
        # March column enters from the left map edge toward the tile:
        # frame A shows it halfway in, frame B shows it reaching centre.
        frame_a, frame_b = frame(), frame()
        draw_a, draw_b = ImageDraw.Draw(frame_a), ImageDraw.Draw(frame_b)
        draw_a.line([(120, 150), (250, 225)], fill=(240, 220, 120), width=7)
        draw_b.line([(120, 150), (330, 245)], fill=(240, 220, 120), width=7)
        result = verdict(frame_a, frame_b)
        self.assertFalse(result.clear)
        self.assertEqual(result.kind, "inbound_march")
        self.assertTrue(result.evidence["motion"]["line_shaped"])

    def test_local_tile_animation_does_not_block(self):
        frame_a, frame_b = frame(), frame()
        ImageDraw.Draw(frame_a).ellipse([300, 220, 340, 255],
                                        fill=(90, 150, 200))
        ImageDraw.Draw(frame_b).ellipse([302, 218, 342, 257],
                                        fill=(100, 160, 210))
        self.assertTrue(verdict(frame_a, frame_b).clear)

    def test_ambiguous_heavy_motion_skips(self):
        frame_a, frame_b = frame(), frame()
        draw = ImageDraw.Draw(frame_b)
        for x in range(140, 520, 24):
            for y in range(120, 380, 24):
                draw.rectangle([x, y, x + 14, y + 14], fill=(230, 230, 230))
        result = verdict(frame_a, frame_b)
        self.assertFalse(result.clear)
        self.assertEqual(result.kind, "ambiguous")

    def test_missing_empty_proof_skips(self):
        result = verdict(frame(), frame(),
                         text_a="Food Tile Level 2 Gather",
                         text_b="Food Tile Level 2 Gather")
        self.assertFalse(result.clear)
        self.assertEqual(result.kind, "ambiguous")

    def test_hunt_target_needs_no_empty_proof_but_still_guards(self):
        # Hunt/rally targets are not tiles: no Empty/Unoccupied marker
        # exists, but nameplate/contested/march checks still apply.
        clear = verdict(frame(), frame(), text_a="Predator Nest Level 1",
                        text_b="Predator Nest Level 1",
                        require_empty_proof=False)
        self.assertTrue(clear.clear)
        blocked = verdict(frame(), frame(), text_a="Predator Nest",
                          text_b="Another player is marching to this tile",
                          require_empty_proof=False)
        self.assertFalse(blocked.clear)

    def test_failure_code_is_stable_in_telemetry(self):
        from app.telemetry import failure_code_for
        self.assertEqual(
            failure_code_for(
                "[gather_tile_not_clear_skip] gather tile contested on every "
                "candidate (inbound_march); no gathering march was "
                "dispatched."),
            "gather_tile_not_clear_skip")

    def test_missing_frame_skips(self):
        result = verdict(frame(), None)
        self.assertFalse(result.clear)
        self.assertEqual(result.kind, "ambiguous")


def _blocked(kind="inbound_march"):
    return GuardVerdict(False, kind, "contested", {"resource": "Food"})


def _clear():
    return GuardVerdict(True, "clear", "empty", {"resource": "Food"})


class RunGuardedDispatchTests(unittest.TestCase):
    def test_clear_first_tile_dispatches_once(self):
        dispatched = []
        outcome = run_guarded_dispatch(
            capture_pair=lambda attempt: (_clear(), "tile-1"),
            dispatch=lambda attempt, ctx: dispatched.append(ctx) or "sent",
        )
        self.assertTrue(outcome["dispatched"])
        self.assertEqual(outcome["dispatch_taps"], 1)
        self.assertEqual(dispatched, ["tile-1"])

    def test_retarget_succeeds_on_second_tile(self):
        verdicts = [_blocked(), _clear()]
        dispatched, closed_views, retargeted, logged = [], [], [], []
        outcome = run_guarded_dispatch(
            capture_pair=lambda attempt: (verdicts[attempt], f"tile-{attempt}"),
            dispatch=lambda attempt, ctx: dispatched.append(ctx) or "sent",
            retarget=lambda attempt, v: retargeted.append(attempt) or True,
            close_tile_view=lambda attempt, v: closed_views.append(attempt),
            log_evidence=lambda attempt, v: logged.append(v.kind),
        )
        self.assertTrue(outcome["dispatched"])
        self.assertEqual(outcome["attempts"], 2)
        self.assertEqual(outcome["retargets"], 1)
        # Only the clear tile was ever dispatched to.
        self.assertEqual(dispatched, ["tile-1"])
        self.assertEqual(closed_views, [0])
        self.assertEqual(retargeted, [0])
        self.assertEqual(logged, ["inbound_march", "clear"])

    def test_retarget_exhausted_never_dispatches(self):
        dispatched = []
        outcome = run_guarded_dispatch(
            capture_pair=lambda attempt: (_blocked(), f"tile-{attempt}"),
            dispatch=lambda attempt, ctx: dispatched.append(ctx),
            retarget=lambda attempt, v: True,
            close_tile_view=lambda attempt, v: None,
        )
        self.assertFalse(outcome["dispatched"])
        self.assertEqual(outcome["dispatch_taps"], 0)
        self.assertEqual(dispatched, [])
        self.assertTrue(outcome["blocked"])
        self.assertTrue(outcome["verified_noop"])
        self.assertEqual(outcome["failure_code"], "gather_tile_not_clear_skip")
        # Initial tile + exactly two retargets, each re-guarded.
        self.assertEqual(outcome["attempts"], 3)
        self.assertEqual(outcome["verdicts"], ["inbound_march"] * 3)

    def test_no_retarget_available_blocks_without_dispatch(self):
        outcome = run_guarded_dispatch(
            capture_pair=lambda attempt: (_blocked("occupied_nameplate"), None),
            dispatch=lambda attempt, ctx: self.fail("must not dispatch"),
            retarget=lambda attempt, v: False,
        )
        self.assertFalse(outcome["dispatched"])
        self.assertEqual(outcome["attempts"], 1)
        self.assertEqual(outcome["failure_code"], FAILURE_CODE)


if __name__ == "__main__":
    unittest.main()
