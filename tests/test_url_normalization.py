from libs import KunScan


def test_normalize_target_url_extracts_first_url_from_tagged_repeated_text():
    raw = (
        "None:https://c3mdpi.beer/3FQo/bMltc/mJYOdc?"
        "a8WcdiLxTSM93vP8IoXOD-CLyyRNCM8kZOZXfCiLrL0Mk_Zf"
        "https://c3mdpi.beer/3FQo/bMltc/mJYOdc?"
        "a8WcdiLxTSM93vP8IoXOD-CLyyRNCM8kZOZXfCiLrL0Mk_Zf"
    )

    assert KunScan.normalize_target_url(raw) == (
        "https://c3mdpi.beer/3FQo/bMltc/mJYOdc?"
        "a8WcdiLxTSM93vP8IoXOD-CLyyRNCM8kZOZXfCiLrL0Mk_Zf"
    )


def test_normalize_target_url_keeps_plain_clean_url():
    url = "https://example.com/a?b=1"

    assert KunScan.normalize_target_url(url) == url


def test_normalize_target_url_keeps_dot_and_comma_while_user_is_typing():
    url = "https://example.com/a,b."

    assert KunScan.normalize_target_url(url, for_input=True) == url
    assert KunScan.normalize_target_url(url) == "https://example.com/a,b"


def test_normalize_target_url_input_mode_still_removes_repeated_paste():
    raw = "None:https://example.com/a,b.https://example.com/a,b."

    assert (
        KunScan.normalize_target_url(raw, for_input=True) == "https://example.com/a,b."
    )


def test_goto_page_until_stable_normalizes_url_before_navigation():
    source = KunScan.goto_page_until_stable.__code__.co_names

    assert "normalize_target_url" in source
