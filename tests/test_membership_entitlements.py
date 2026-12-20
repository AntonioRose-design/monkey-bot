import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from app.licensing import TIERS, issue_license_key, verify_license_key, ROUTINE_ENTITLEMENTS

class MembershipTests(unittest.TestCase):
    def test_tier_entitlements_are_cumulative(self):
        standard=TIERS["STANDARD"]["entitlements"]
        elite=TIERS["ELITE"]["entitlements"]
        vip=TIERS["LEGENDARY_VIP"]["entitlements"]
        self.assertTrue(standard.issubset(elite))
        self.assertTrue(elite.issubset(vip))
        self.assertEqual([TIERS[x]["monthly_usd"] for x in ("STANDARD","ELITE","LEGENDARY_VIP")],[50,100,150])

    def test_signed_license_key_round_trip_and_expiry(self):
        with patch.dict(os.environ,{"MONKEYBOT_LICENSE_SECRET":"unit-test-secret","MONKEYBOT_OWNER_MODE":"0"}):
            key=issue_license_key("ELITE",nonce="fixed")
            self.assertEqual(verify_license_key(key)["tier"],"ELITE")
            self.assertIsNone(verify_license_key(key+"x"))
            self.assertIsNone(verify_license_key(issue_license_key("STANDARD",expires_at=1)))

    def test_routine_entitlement_mapping(self):
        self.assertEqual(ROUTINE_ENTITLEMENTS["deep_tally_scan"],"deep_resource_scanning")
        self.assertEqual(ROUTINE_ENTITLEMENTS["alliance_support"],"smart_alliance_support")
        self.assertEqual(ROUTINE_ENTITLEMENTS["auto_shield_defense"],"auto_shield_defense")

if __name__=="__main__": unittest.main()
