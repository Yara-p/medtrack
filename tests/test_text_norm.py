from app.services.text_norm import normalize_alias


def test_fullwidth_and_case():
    assert normalize_alias("ＡＬＴ") == normalize_alias("alt") == "alt"


def test_parentheses_and_spaces():
    assert normalize_alias("谷丙转氨酶 (ALT)") == normalize_alias("谷丙转氨酶（ALT）")


def test_hyphen_variants():
    assert normalize_alias("HDL-C") == normalize_alias("HDL C") == "hdlc"
