from datetime import datetime

from libs.task_report import (
    append_task_report_record,
    build_task_report_path,
    make_task_report_record,
    safe_report_tag,
    scan_mode_label,
)


def test_build_task_report_path_matches_required_filename_format(tmp_path):
    path = build_task_report_path(
        tmp_path,
        "tm110",
        datetime(2026, 5, 14, 14, 25, 30),
    )

    assert path.name == "tm110---2026-05-14_14-25_上粉记录.json"


def test_make_task_report_record_matches_docs_schema():
    record = make_task_report_record(
        timestamp=datetime(2026, 5, 14, 14, 55, 50),
        tag="tm110",
        url="https://example.test/a.html",
        scan_mode="wechat",
        dwell_seconds=190,
        clicked=False,
        auto_clicked=True,
        user_agent="Mozilla/5.0 MicroMessenger/8.0",
        scan_count=1,
        outbound_ip="39.144.93.12",
        auto_captcha=True,
        device_info="",
    )

    assert list(record) == [
        "时间戳",
        "窗口标识",
        "访问地址",
        "访问模式",
        "停留时间",
        "是否点击",
        "自动点击",
        "UA",
        "扫码次数",
        "出口地址",
        "自动验证码",
        "设备信息",
    ]
    assert record == {
        "时间戳": "2026-05-14 14:55:50",
        "窗口标识": "tm110",
        "访问地址": "https://example.test/a.html",
        "访问模式": "微信",
        "停留时间": 190,
        "是否点击": False,
        "自动点击": True,
        "UA": "Mozilla/5.0 MicroMessenger/8.0",
        "扫码次数": 1,
        "出口地址": "39.144.93.12",
        "自动验证码": True,
        "设备信息": "",
    }


def test_append_task_report_record_keeps_one_json_array_file_per_task(tmp_path):
    report_path = tmp_path / "tm110---2026-05-14_14:25_上粉记录.json"
    first = make_task_report_record(
        timestamp=datetime(2026, 5, 14, 14, 55, 50),
        tag="tm110",
        url="https://example.test/1",
        scan_mode="wechat",
        dwell_seconds=2,
        clicked=False,
        auto_clicked=False,
        user_agent="ua-1",
        scan_count=1,
        outbound_ip="1.1.1.1",
        auto_captcha=False,
    )
    second = make_task_report_record(
        timestamp=datetime(2026, 5, 14, 14, 56, 50),
        tag="tm110",
        url="https://example.test/2",
        scan_mode="browser",
        dwell_seconds=3,
        clicked=True,
        auto_clicked=True,
        user_agent="ua-2",
        scan_count=2,
        outbound_ip="2.2.2.2",
        auto_captcha=True,
    )

    append_task_report_record(report_path, first)
    append_task_report_record(report_path, second)

    assert report_path.read_text(encoding="utf-8").startswith("[\n")
    assert '"访问模式": "浏览器"' in report_path.read_text(encoding="utf-8")
    import json

    assert json.loads(report_path.read_text(encoding="utf-8")) == [first, second]


def test_scan_mode_label_and_safe_report_tag():
    assert scan_mode_label("wechat") == "微信"
    assert scan_mode_label("browser") == "浏览器"
    assert scan_mode_label("qq") == "QQ"
    assert safe_report_tag('tm/110:*?"') == "tm_110_"
