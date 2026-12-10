"""Direct API probe for tianshengkf/eozixterzt counter behavior.

This avoids browser instability and verifies whether PortId=702860200 init itself
increments the fans.tianshengkf.com 今日新增 counter.
"""

from __future__ import annotations

import http.cookiejar
import json
import re
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib import parse, request

CARD_SECRET = "BYH-M18A5RnL2f1pDSnJkVI"
ADMIN_URL = "https://fans.tianshengkf.com/"
ADMIN_API = "https://fans.tianshengkf.com/PHP/API.php"
TARGET_API = "https://chat.eozixterzt.living/API.php"
TOKEN = "MZ-M18C4440TdF27TkUDDur0RUjgcUk9w82Qb7JGQ0z9B44J9QVjEIA65Gd3RwZF"
TARGET_URL = f"https://chat.eozixterzt.living/?t={TOKEN}"
UA = "Mozilla/5.0 (Linux; Android 11; FIO-BD00 Build/PTACFIO-BD00; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/146.0.7680.177 Mobile Safari/537.36 XWEB/1460075 MMWEBSDK/20260202 MMWEBID/650 REV/de1cccd0f4c5508db482ba76afa31a78c3186e17 MicroMessenger/8.0.71.3080(0x2800473E) WeChat/arm64 Weixin NetType/WIFI Language/zh_CN ABI/arm64"
REPORT_DIR = Path("reports/eozixterzt_counter_probe")


class HttpSession:
    def __init__(self, headers: dict[str, str] | None = None) -> None:
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = request.build_opener(request.HTTPCookieProcessor(self.cookie_jar))
        self.headers = headers or {}

    def request(self, method: str, url: str, data: dict[str, str] | None = None, headers: dict[str, str] | None = None, timeout: int = 30) -> tuple[int, str]:
        body = None if data is None else parse.urlencode(data).encode("utf-8")
        req_headers = dict(self.headers)
        if headers:
            req_headers.update(headers)
        if body is not None:
            req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        req = request.Request(url, data=body, headers=req_headers, method=method)
        with self.opener.open(req, timeout=timeout) as resp:
            raw = resp.read()
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.status, raw.decode(charset, "ignore")


def redact(text: str) -> str:
    return text.replace(CARD_SECRET, "BYH-***REDACTED***").replace(TOKEN, "[TOKEN]")


def query_count(session: HttpSession) -> dict:
    session.request("GET", ADMIN_URL, timeout=20)
    payload = {
        "pageid": 90300,
        "send": {
            "pageid": "40100",
            "cardpwds": CARD_SECRET,
            "fields": None,
            "ta": None,
            "ischeckno": None,
            "ckpwd": None,
        },
    }
    status, text = session.request("POST", ADMIN_API, data={"PortId": "702860100", "title": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))}, timeout=30)
    count = None
    try:
        obj = json.loads(text)
        htm = obj.get("return", {}).get("htm", "")
        m = re.search(r"今日新增:\s*</label><span[^>]*>(\d+)", htm)
        count = int(m.group(1)) if m else None
    except Exception:
        pass
    return {"status": status, "count": count, "body": redact(text[:6000])}


def init_visit(session: HttpSession, seq: int, device_id: str, fp: str, bfp: str) -> dict:
    usermsg = {
        "seqno": seq,
        "url": TARGET_URL,
        "referrer": "",
        "netinfotype": "蜂窝网络",
        "netinfoeffectivetype": "4g",
        "netinfodownlink": "10Mbps",
        "netinfortt": "80ms",
        "deviceid": device_id,
        "devicetype": "Mobile",
        "fingerprint": fp,
        "browserfingerprint": bfp,
        "ostype": "Android",
        "systype": "mobile",
        "sysos": "Android",
        "sysbrand": "Unknown Android",
        "connectiontype": "cellular",
        "connectioneffectiveType": "4g",
        "ua": UA,
        "isproxy": 0,
        "wechatversion": "8.0.71.3080",
        "qqversion": "",
        "isabdevice": 0,
        "issimulator": 0,
        "isvpn": 0,
    }
    title = {"action": "init", "token": TOKEN, "usermsg": usermsg}
    status, text = session.request(
        "POST",
        TARGET_API,
        data={"PortId": "702860200", "title": json.dumps(title, ensure_ascii=False, separators=(",", ":"))},
        headers={"User-Agent": UA, "Referer": TARGET_URL, "Origin": "https://chat.eozixterzt.living"},
        timeout=30,
    )
    parsed = None
    try:
        parsed = json.loads(text)
    except Exception:
        pass
    compact_return = {}
    if isinstance(parsed, dict) and isinstance(parsed.get("return"), dict):
        ret = parsed["return"]
        for key in ("errcode", "clientid", "client", "friendids", "title", "isdown", "ischecknum", "action", "openmsg"):
            compact_return[key] = ret.get(key)
    return {"status": status, "body": redact(text[:12000]), "return_summary": compact_return}


def main() -> None:
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    admin = HttpSession({"User-Agent": UA})
    target = HttpSession({"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"})
    before = query_count(admin)
    seq = int(time.time() * 1000)
    init = init_visit(target, seq, str(uuid.uuid4()), hex(seq & 0xFFFFFFFF)[2:], hex((seq * 2654435761) & 0xFFFFFFFF)[2:])
    time.sleep(3)
    after = query_count(admin)
    out = {"timestamp": datetime.now().isoformat(timespec="seconds"), "before": before, "init": init, "after": after, "delta": None if before["count"] is None or after["count"] is None else after["count"] - before["count"]}
    path = REPORT_DIR / "direct_api_probe.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"before": before["count"], "after": after["count"], "delta": out["delta"], "init_status": init["status"], "return_summary": init["return_summary"], "path": str(path)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
