from users import normalize_email


def test_normalize_valid():
    assert normalize_email("  Alice@Example.COM ") == "alice@example.com"


def test_normalize_none():
    assert normalize_email(None) == ""
