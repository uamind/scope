from libs.KunScan import should_use_wifi_net_type


def test_auto_network_type_with_second_proxy_uses_mobile_net_type():
    assert (
        should_use_wifi_net_type(
            wifi=True,
            proxy_select=True,
            en_net_type=True,
        )
        is False
    )


def test_manual_network_type_keeps_wifi_checkbox_value_with_second_proxy():
    assert (
        should_use_wifi_net_type(
            wifi=True,
            proxy_select=True,
            en_net_type=False,
        )
        is True
    )
