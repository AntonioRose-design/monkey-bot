"""Release train stamp: same stamp desktop/browser/mobile (Beard)."""
import unittest

from app.build_info import resolve_build_info
from app.release_train import (
    MANIFEST_COMMITS,
    RELEASE_TRAIN,
    STAMP,
    chip_text,
    compare_key,
    needs_relaunch,
    train_target_commit,
)


class ReleaseTrainStampTests(unittest.TestCase):
    def test_stamp_format_and_manifest(self):
        assert RELEASE_TRAIN == "2026.12.25.1"
        assert STAMP == f"ALU-{RELEASE_TRAIN}"
        assert MANIFEST_COMMITS["monkeybot"] == MANIFEST_COMMITS["multiplayer"]
        for commit in MANIFEST_COMMITS.values():
            assert len(commit) == 40
            int(commit, 16)  # hex or raises


    def test_build_info_carries_stamp_for_both_universes(self):
        for universe in ("monkeybot", "multiplayer"):
            info = resolve_build_info(universe=universe, env={})
            assert info["releaseTrain"] == RELEASE_TRAIN
            assert info["stamp"] == STAMP
            assert info["universe"] == universe


    def test_chip_and_compare_key(self):
        assert chip_text("monkeybot", "0.6.0+e106ef9e") == \
            "ALU-2026.12.25.1 · monkeybot 0.6.0+e106ef9e"
        assert chip_text("multiplayer", "0.6.0+e106ef9e") == \
            "ALU-2026.12.25.1 · multiplayer 0.6.0+e106ef9e"
        assert chip_text("monkeybot", "0.6.0+e106ef9e", stamp="unknown") == \
            "Build 0.6.0+e106ef9e"
        assert compare_key(STAMP, "0.6.0+e106ef9e") == \
            "ALU-2026.12.25.1+0.6.0+e106ef9e"
        assert compare_key(STAMP, "0.6.0+unknown") == ""
        assert compare_key(None, "0.6.0+e106ef9e") == "unknown+0.6.0+e106ef9e"


    def test_relaunch_only_off_manifest_commit(self):
        target = train_target_commit("monkeybot")
        assert needs_relaunch(target) is False
        assert needs_relaunch(target[:8]) is False
        assert needs_relaunch("77e1afa1" + "0" * 32) is True
        assert needs_relaunch("unknown") is None
        assert needs_relaunch(None) is None


if __name__ == "__main__":
    unittest.main()
