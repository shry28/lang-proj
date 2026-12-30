from currency import format_usd


def test_format_two_decimals():
    assert format_usd(12.5) == "$12.50"
    assert format_usd(3.14159) == "$3.14"
