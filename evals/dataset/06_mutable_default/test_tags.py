from tags import append_tag


def test_isolated_calls():
    assert append_tag("a") == ["a"]
    assert append_tag("b") == ["b"]
