from app.screen_inspector import parse_top_nest_hud_resources


def test_parse_comma_grouped_and_abbreviated_nest_hud_values():
    parsed = parse_top_nest_hud_resources(
        "Food 2,482 Leaf 3,471 Water 178K Fungus 136K Diamonds 62.2K"
    )
    assert parsed == {
        "food": 2482,
        "leaf": 3471,
        "water": 178000,
        "fungus": 136000,
        "diamonds": 62200,
    }


def test_parse_hud_values_with_colons_and_missing_resources():
    parsed = parse_top_nest_hud_resources("Food: 1.2M; Diamonds: 4,500")
    assert parsed["food"] == 1_200_000
    assert parsed["diamonds"] == 4_500
    assert parsed["leaf"] is None

