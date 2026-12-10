def test_get_proxy_ip_queries_outbound_ip_without_catip(monkeypatch):
    from libs import KunScan

    calls = []
    requested_urls = []

    class FakeProxyResponse:
        status_code = 200
        content = b"218.92.148.25:45117\n"

        def raise_for_status(self):
            pass

    class FakeOutboundResponse:
        status_code = 200
        text = "当前 IP：203.0.113.8  来自于：中国 江苏 南京 电信"
        content = text.encode("utf-8")

        def raise_for_status(self):
            pass

    class FakeClient:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return self is not None and exc_type is None and exc is None and tb is None

        def get(self, url, headers=None):
            requested_urls.append(url)
            if url == "http://bapi.51daili.com/getapi2":
                assert "User-Agent" in headers
                return FakeProxyResponse()
            if url == "https://myip.ipip.net":
                return FakeOutboundResponse()
            raise AssertionError(f"unexpected url: {url}")

    def detect(content):
        assert content == b"218.92.148.25:45117\n"
        return {"encoding": "ascii"}

    monkeypatch.setenv("ALL_PROXY", "socks5://127.0.0.1:10808")
    monkeypatch.setattr(KunScan.httpx, "Client", FakeClient)
    monkeypatch.setattr(KunScan.chardet, "detect", detect)

    ui = KunScan.Ui_Widget.__new__(KunScan.Ui_Widget)
    ui.wifi = False
    ui.proxySelect = False

    def fail_catip(proxy):
        raise AssertionError("catIP should not be used for outbound IP logging")

    ui.catIP = fail_catip

    proxy, real_ip, export_type, operator = ui.getProxyIP("http://bapi.51daili.com/getapi2", "")

    assert calls[0]["trust_env"] is False
    assert requested_urls == ["http://bapi.51daili.com/getapi2", "https://myip.ipip.net"]
    assert proxy == "218.92.148.25:45117"
    assert real_ip == "203.0.113.8"
    assert export_type is None
    assert operator is None
