from profile import get_nested_city


def test_present_city():
    assert get_nested_city({"address": {"city": "Pune"}}) == "Pune"


def test_missing_address():
    assert get_nested_city({}) == "Unknown"
