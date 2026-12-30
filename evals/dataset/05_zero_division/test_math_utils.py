from math_utils import safe_ratio


def test_normal_ratio():
    assert safe_ratio(10.0, 2.0) == 5.0


def test_zero_denominator():
    assert safe_ratio(10.0, 0.0) == 0.0
