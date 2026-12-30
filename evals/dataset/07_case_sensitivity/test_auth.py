from auth import is_admin_role


def test_lowercase_admin():
    assert is_admin_role("admin") is True


def test_uppercase_admin():
    assert is_admin_role("ADMIN") is True
