"""
协议层绕过 kkdd.nhwkj.com 数字验证码。
流程：checkCode → getCaptcha → vision OCR → verifyCaptcha → 返回 key
完全无需 Playwright 渲染，可作为 KunKun 任务前置步骤调用。
"""

import base64
import time
import httpx

from libs.captcha_solver import _call_claude_vision, load_config

WECHAT_UA = (
    "Mozilla/5.0 (Linux; Android 13; Redmi Note 11 Pro Build/TP1A.220624.014; wv) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 Mobile Safari/537.36 "
    "MicroMessenger/8.0.43.2560(0x28002B37) NetType/WIFI Language/zh_CN ABI/arm64"
)

# 识别数字验证码的极简 prompt
_DIGIT_CAPTCHA_PROMPT = (
    "这是一张数字图片验证码。请只返回图中的数字，不要任何其他文字。"
    "例如图中是1234就只回复1234。"
)


def _kkdd_headers(d_code: str) -> dict:
    return {
        "User-Agent": WECHAT_UA,
        "Referer": f"https://kkdd.nhwkj.com/d-{d_code}.html?embed=1",
    }


def bypass_kkdd_captcha(
    d_code: str,
    e_val: str = "1",
    proxy: str = "",
    max_attempts: int = 5,
) -> dict:
    """
    协议层绕过 kkdd.nhwkj.com 数字图片验证码。

    Args:
        d_code: URL 里的 d 参数值，如 G7a37CF0
        e_val:  URL 里的 e 参数值，通常是 "1"
        proxy:  代理地址（socks5://host:port 或 http://host:port），空字符串直连
        max_attempts: OCR 识别+提交最大重试次数

    Returns:
        {"success": True, "key": "<key>", "verify_type": 0}
        或 {"success": False, "error": "<reason>"}
    """
    base_url = "https://kkdd.nhwkj.com"
    headers = _kkdd_headers(d_code)
    config = load_config()
    proxies = {"all://": proxy} if proxy else None

    client_kwargs: dict = {
        "headers": headers,
        "follow_redirects": True,
        "timeout": 15,
        "trust_env": False,
    }
    if proxies:
        client_kwargs["proxy"] = proxy
    with httpx.Client(**client_kwargs) as client:
        # Step 1: checkCode — 获取 session key
        f_param = base64.b64encode(f"{int(time.time() * 1000)}|0|0".encode()).decode()
        r = client.get(
            f"{base_url}/checkCode", params={"d": d_code, "e": e_val, "f": f_param}
        )
        data = r.json()
        if data.get("code") != 200:
            return {"success": False, "error": f"checkCode failed: {data}"}

        if not data.get("need_verify"):
            # 不需要验证码，直接返回 key
            return {
                "success": True,
                "key": data["key"],
                "verify_type": -1,
                "skipped": True,
            }

        key = data["key"]
        verify_type = data.get("verify_type", 0)
        captcha_params = {"type": "letter"} if verify_type == 1 else {}

        # Step 2~4: OCR 识别 + 提交，失败换图重试
        for attempt in range(1, max_attempts + 1):
            # Step 2: getCaptcha — 获取验证码图片
            params = {**captcha_params, "r": str(time.time())}
            r2 = client.get(f"{base_url}/getCaptcha", params=params)
            d2 = r2.json()
            if d2.get("code") != 200:
                continue
            captcha_id: str = d2["id"]
            captcha_len: int = d2["len"]
            img_bytes = base64.b64decode(d2["b64s"].split(",", 1)[1])

            # Step 3: vision OCR
            try:
                raw = _call_claude_vision(img_bytes, _DIGIT_CAPTCHA_PROMPT, config)
            except Exception as e:
                return {"success": False, "error": f"vision OCR error: {e}"}

            # 只取数字字符，截到 captcha_len 位
            digits = "".join(c for c in raw if c.isdigit())[:captcha_len]
            if len(digits) != captcha_len:
                continue  # 识别结果不对，换图重试

            # Step 4: verifyCaptcha — 提交答案
            r3 = client.get(
                f"{base_url}/verifyCaptcha",
                params={"id": captcha_id, "code": digits, "key": key},
            )
            d3 = r3.json()
            if d3.get("code") == 200:
                return {"success": True, "key": key, "verify_type": verify_type}
            # 答案错，继续换图（key 不变，同一 session 仍有效）

    return {"success": False, "error": f"exceeded {max_attempts} attempts"}


# ── 快速测试 ──────────────────────────────────────────────────────────────
if __name__ == "__main__":
    result = bypass_kkdd_captcha("G7a37CF0", "1")
    print(result)
