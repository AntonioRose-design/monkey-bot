import pathlib
import unittest

HTML = (pathlib.Path(__file__).resolve().parents[1]
        / "app" / "static" / "index.html").read_text(encoding="utf-8")


class MembershipUiTests(unittest.TestCase):
    def test_tiers_panel_reflects_flyer(self):
        for marker in (
            'id="membershipTiers"',
            'data-tier="STANDARD"', 'data-tier="ELITE"',
            'data-tier="LEGENDARY_VIP"',
            "$50", "$100", "$150",
            "45+ premium routines", "Auto farming", "Auto train troop",
            "Smart resource management", "Event automation",
            "24/7 background operation", "Priority updates",
            "Advanced routines", "Deep resource scanning",
            "Auto shield &amp; defense", "Smart alliance support",
            "Faster execution", "Exclusive features",
            "50+ routines", "Ultimate auto farming",
            "Advanced battle support", "VIP priority support",
            "Early access", "Exclusive VIP rewards",
            'data-reserve-tier="STANDARD"', 'data-reserve-tier="ELITE"',
            'data-reserve-tier="LEGENDARY_VIP"',
        ):
            self.assertIn(marker, HTML)

    def test_coming_soon_and_founding_offers_are_explicit(self):
        for marker in (
            "MEMBERSHIP · COMING SOON",
            "Checkout is not open yet",
            "no payment is taken here",
            "$5 off first month",
            "$15 / $25 off",
            "stored on this PC only",
            "does not take payment or guarantee a paid slot",
            "/api/membership/reserve",
        ):
            self.assertIn(marker, HTML)

    def test_honest_readiness_copy(self):
        for marker in (
            "only Scan Characters and Daily Login carry a Dev Verified badge",
            "both are provisional",
            "No routine is measured-verified yet",
            "Basic shield protection is never paywalled",
            "45 of 50 runnable routines",
        ):
            self.assertIn(marker, HTML)

    def test_license_states_have_distinct_copy(self):
        for marker in (
            "BETA · ALL ACCESS",
            "GRACE PERIOD",
            "MEMBERSHIP EXPIRED",
            "LICENSE REVOKED",
            "MEMBERSHIP OFFLINE",
            "does not mean your license is invalid",
            'id="membershipState"',
        ):
            self.assertIn(marker, HTML)

    def test_no_payment_or_card_fields(self):
        lowered = HTML.lower()
        for forbidden in (
            'autocomplete="cc-number"', 'autocomplete="cc-csc"',
            'name="card', "card number", "cvv", "checkout now",
            "pay now", "buy now",
        ):
            self.assertNotIn(forbidden, lowered)


if __name__ == "__main__":
    unittest.main()
