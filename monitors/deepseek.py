#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DeepSeek Official API Monitor Module
Queries official DeepSeek balance endpoint (GET https://api.deepseek.com/user/balance)
to track account availability, total/granted/topped-up balances, latency, and default model.
Zero external dependencies (Python standard library only).
"""

import json
import ssl
import time
import urllib.error
import urllib.request

ssl_context = ssl.create_default_context()
ssl_context.check_hostname = False
ssl_context.verify_mode = ssl.CERT_NONE


def _pick_primary_balance(balance_infos):
    if not balance_infos:
        return None
    for item in balance_infos:
        if str(item.get("currency", "")).upper() == "CNY":
            return item
    return balance_infos[0]


def _currency_symbol(currency):
    c = str(currency or "CNY").upper()
    if c == "CNY":
        return "¥"
    if c == "USD":
        return "$"
    return f"{c} "


def get_deepseek_status(config=None):
    if config is None:
        config = {}

    model_name = (config.get("model") or "deepseek-chat").strip() or "deepseek-chat"
    base_url = (config.get("base_url") or "https://api.deepseek.com").strip().rstrip("/")
    api_key = (config.get("api_key") or "").strip()
    demo_mode = bool(config.get("demo_mode", False))

    status = {
        "name": "DeepSeek API",
        "configured": False,
        "healthy": False,
        "is_available": False,
        "latency_ms": None,
        "base_url": base_url,
        "model_name": model_name,
        "currency": "CNY",
        "currency_symbol": "¥",
        "total_balance": "0.00",
        "granted_balance": "0.00",
        "topped_up_balance": "0.00",
        "balance_infos": [],
        "last_check_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "message": "未配置 DeepSeek API Key",
    }

    if demo_mode and not api_key:
        status.update({
            "configured": True,
            "healthy": True,
            "is_available": True,
            "latency_ms": 62,
            "currency": "CNY",
            "currency_symbol": "¥",
            "total_balance": "128.50",
            "granted_balance": "10.00",
            "topped_up_balance": "118.50",
            "balance_infos": [
                {
                    "currency": "CNY",
                    "total_balance": "128.50",
                    "granted_balance": "10.00",
                    "topped_up_balance": "118.50",
                }
            ],
            "message": "演示模式已开启 (模拟官方余额)",
        })
        return status

    if not api_key:
        return status

    status["configured"] = True
    url = f"{base_url}/user/balance"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "User-Agent": "AgentCockpit/1.0",
    }

    start_time = time.time()
    try:
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, context=ssl_context, timeout=10) as resp:
            latency_ms = int((time.time() - start_time) * 1000)
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw)

        balance_infos = data.get("balance_infos") or []
        is_available = bool(data.get("is_available", False))
        primary = _pick_primary_balance(balance_infos)

        status["latency_ms"] = latency_ms
        status["is_available"] = is_available
        status["balance_infos"] = balance_infos
        status["healthy"] = is_available

        if primary:
            currency = str(primary.get("currency", "CNY")).upper()
            status["currency"] = currency
            status["currency_symbol"] = _currency_symbol(currency)
            status["total_balance"] = str(primary.get("total_balance", "0.00"))
            status["granted_balance"] = str(primary.get("granted_balance", "0.00"))
            status["topped_up_balance"] = str(primary.get("topped_up_balance", "0.00"))

        if is_available:
            status["message"] = f"余额充足，官方 API 正常 ({status['currency_symbol']}{status['total_balance']})"
        else:
            status["message"] = "账户余额不足，请前往 DeepSeek 开放平台充值"

    except urllib.error.HTTPError as e:
        status["latency_ms"] = int((time.time() - start_time) * 1000)
        if e.code == 401:
            status["message"] = "API Key 无效或已过期 (HTTP 401)"
        elif e.code == 402:
            status["message"] = "账户余额不足 (HTTP 402)"
        elif e.code == 429:
            status["message"] = "请求过于频繁，触发限流 (HTTP 429)"
        else:
            status["message"] = f"官方接口异常 (HTTP {e.code})"
    except Exception as e:
        status["latency_ms"] = int((time.time() - start_time) * 1000)
        status["message"] = f"连接官方接口失败: {e}"

    return status


if __name__ == "__main__":
    print(json.dumps(get_deepseek_status({}), indent=2, ensure_ascii=False))
