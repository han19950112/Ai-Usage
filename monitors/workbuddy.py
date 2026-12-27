#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WorkBuddy Agent Monitor & Auto-Checkin Engine (Dual Edition: CN + International)
Supports both:
- China edition (workbuddy.cn / codebuddy.cn)
- International edition (workbuddy.ai / WorkBuddy AI.app)
"""

import hashlib
import json
import os
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
import uuid

_EDITIONS = {
    "cn": {
        "label": "WorkBuddy 国内版",
        "origin": "https://www.workbuddy.cn",
        "auth_origin": "https://www.codebuddy.cn",
        "summary_url": "https://www.workbuddy.cn/billing/meter/get-user-resource-summary",
        "free_pkg_url": "https://www.workbuddy.cn/billing/meter/get-user-resource-free-packages",
        "checkin_status_url": "https://www.workbuddy.cn/billing/meter/checkin-activity-status",
        "daily_checkin_url": "https://www.workbuddy.cn/billing/meter/daily-checkin",
        "streak_url": "https://www.workbuddy.cn/activity/growth/streak",
        "accept_lang": "zh-CN",
        "uid_dir": "~/.workbuddy",
        "history_filename": "checkin_history.json",
        "process_keywords": ["workbuddy.app", "codebuddy.app", "bin/workbuddy"],
    },
    "intl": {
        "label": "WorkBuddy 国际版 (AI)",
        "origin": "https://www.workbuddy.ai",
        "auth_origin": "https://www.workbuddy.ai",
        "summary_url": "https://www.workbuddy.ai/billing/meter/get-user-resource-summary",
        "free_pkg_url": "https://www.workbuddy.ai/billing/meter/get-user-resource-free-packages",
        "checkin_status_url": "https://www.workbuddy.ai/v2/billing/meter/checkin-activity-status",
        "daily_checkin_url": "https://www.workbuddy.ai/v2/billing/meter/daily-checkin",
        "streak_url": "",
        "accept_lang": "en-US,en;q=0.9,zh-CN;q=0.8",
        "uid_dir": "~/.workbuddy-ai",
        "history_filename": "checkin_history_intl.json",
        "process_keywords": ["workbuddy ai.app", "workbuddy-ai"],
    },
}

# Per-edition caches and auth flow states
_WB_LIVE_CACHE = {
    "cn": {"key": None, "ts": 0.0, "data": None},
    "intl": {"key": None, "ts": 0.0, "data": None},
}
_WB_CACHE_LOCK = threading.Lock()
_WB_AUTH_FLOW = {
    "cn": {"state": None, "auth_url": None, "status": "idle", "message": "", "started_ts": 0.0},
    "intl": {"state": None, "auth_url": None, "status": "idle", "message": "", "started_ts": 0.0},
}
_WB_AUTH_LOCK = threading.Lock()

DEFAULT_WB_USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/152.0.7977.167 Safari/537.36 Antigravity/2.35.1"


def _norm_edition(edition="cn"):
    return "intl" if str(edition or "cn").lower() in ("intl", "international", "ai", "global") else "cn"


def _ed(edition="cn"):
    return _EDITIONS[_norm_edition(edition)]


def _history_file_for(edition="cn"):
    fname = _ed(edition)["history_filename"]
    local_base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    local_path = os.path.join(local_base, fname)
    user_path = os.path.expanduser(f"~/.agent-cockpit/{fname}")
    if os.path.exists(local_path):
        return local_path
    return user_path


def _load_history(edition="cn"):
    hf = _history_file_for(edition)
    if os.path.exists(hf):
        try:
            with open(hf, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {"records": []}
    return {"records": []}


def _save_history(history, edition="cn"):
    hf = _history_file_for(edition)
    try:
        parent_dir = os.path.dirname(hf)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)
        with open(hf, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[WorkBuddy:{edition}] 保存历史失败: {e}")


# Backward-compatible aliases
HISTORY_FILE = _history_file_for("cn")


def load_history():
    return _load_history("cn")


def save_history(history):
    return _save_history(history, "cn")


def _get_ssl_context(config):
    ctx = ssl.create_default_context()
    if (config or {}).get("insecure_ssl", False):
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _detect_local_uid(edition="cn"):
    """Auto-detect local WorkBuddy UUID from ~/.workbuddy or ~/.workbuddy-ai directory."""
    wb_dir = os.path.expanduser(_ed(edition)["uid_dir"])
    if not os.path.isdir(wb_dir):
        return ""
    uuid_pat = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)
    try:
        for name in os.listdir(wb_dir):
            if re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", name.lower()):
                return name
        for name in os.listdir(wb_dir):
            m = uuid_pat.search(name)
            if m and name.lower().startswith("user-"):
                return m.group(1)
    except Exception:
        pass
    return ""


def _wb_headers(config, edition="cn"):
    meta = _ed(edition)
    ua = str((config or {}).get("user_agent", "") or "").strip() or DEFAULT_WB_USER_AGENT
    headers = {
        "User-Agent": ua,
        "Content-Type": "application/json",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": meta["accept_lang"],
        "Origin": meta["origin"],
        "Referer": f"{meta['origin']}/app",
        "x-request-id": str(uuid.uuid4()),
    }
    uid = str((config or {}).get("user_id", "") or "").strip() or _detect_local_uid(edition)
    if uid:
        headers["x-user-id"] = uid
    token = str((config or {}).get("token", "") or "").strip()
    cookie = str((config or {}).get("cookie", "") or "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}" if not token.lower().startswith("bearer ") else token
    elif cookie:
        headers["Cookie"] = cookie
    return headers


def start_workbuddy_web_login(edition="cn"):
    """Initiate WorkBuddy official plugin auth/state login (returns auth_url for user browser)."""
    ed = _norm_edition(edition)
    meta = _ed(ed)
    ctx = ssl.create_default_context()
    url = f"{meta['auth_origin']}/v2/plugin/auth/state?platform=workbuddy"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=12) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        data = payload.get("data") or {}
        state = str(data.get("state") or "").strip()
        auth_url = str(data.get("authUrl") or "").strip()
        if not state or not auth_url:
            return {"success": False, "message": f"获取授权链接失败: {payload.get('msg') or payload}"}
        with _WB_AUTH_LOCK:
            _WB_AUTH_FLOW[ed].update({
                "state": state,
                "auth_url": auth_url,
                "status": "pending",
                "message": "请在打开的网页中扫码/确认登录",
                "started_ts": time.time(),
            })
        return {"success": True, "edition": ed, "state": state, "auth_url": auth_url}
    except Exception as e:
        return {"success": False, "message": f"发起登录失败: {e}"}


def poll_workbuddy_web_login(save_callback=None, edition="cn"):
    """Poll WorkBuddy auth/token once; if authorized, save access_token + refresh_token."""
    ed = _norm_edition(edition)
    meta = _ed(ed)
    with _WB_AUTH_LOCK:
        state = _WB_AUTH_FLOW[ed].get("state")
        status = _WB_AUTH_FLOW[ed].get("status")
        if not state or status != "pending":
            return {"status": status, "edition": ed, "message": _WB_AUTH_FLOW[ed].get("message", "")}

    ctx = ssl.create_default_context()
    from urllib.parse import quote
    url = f"{meta['auth_origin']}/v2/plugin/auth/token?state={quote(state, safe='')}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        code = payload.get("code")
        if code == 11217:
            return {"status": "pending", "edition": ed, "message": "等待登录确认中..."}
        data = payload.get("data") or {}
        access_token = str(data.get("accessToken") or data.get("access_token") or "").strip()
        refresh_token = str(data.get("refreshToken") or data.get("refresh_token") or "").strip()
        if code in (0, 200, "0", "200") and access_token:
            if save_callback:
                save_callback({"token": access_token, "refresh_token": refresh_token, "cookie": ""})
            with _WB_CACHE_LOCK:
                _WB_LIVE_CACHE[ed]["ts"] = 0.0
            with _WB_AUTH_LOCK:
                _WB_AUTH_FLOW[ed].update({"status": "success", "message": f"{meta['label']} 登录成功！已启用自动续期"})
            return {"status": "success", "edition": ed, "message": f"{meta['label']} 登录成功！已自动保存凭据并开启自动续期"}
        with _WB_AUTH_LOCK:
            _WB_AUTH_FLOW[ed].update({"status": "failed", "message": f"授权返回异常 (code={code})"})
        return {"status": "failed", "edition": ed, "message": f"授权失败: {payload.get('msg') or code}"}
    except Exception as e:
        return {"status": "pending", "edition": ed, "message": f"轮询重试中: {e}"}


def refresh_workbuddy_token(config, save_callback=None, edition="cn"):
    """Attempt automatic WorkBuddy token renewal using saved refresh_token."""
    ed = _norm_edition(edition)
    meta = _ed(ed)
    rt = str((config or {}).get("refresh_token") or "").strip()
    if not rt:
        return None
    ctx = ssl.create_default_context()
    url = f"{meta['auth_origin']}/v2/plugin/auth/token/refresh"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "X-Refresh-Token": rt,
            "X-Auth-Refresh-Source": "plugin",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=10) as resp:
            payload = json.loads(resp.read().decode("utf-8", errors="replace"))
        data = payload.get("data") or {}
        new_at = str(data.get("accessToken") or data.get("access_token") or "").strip()
        new_rt = str(data.get("refreshToken") or data.get("refresh_token") or rt).strip()
        if new_at:
            if save_callback:
                save_callback({"token": new_at, "refresh_token": new_rt})
            return new_at
    except Exception:
        pass
    return None


def _fetch_workbuddy_live_data(config, edition="cn"):
    """Fetch real credits, check-in status, and growth streak from official endpoint."""
    ed = _norm_edition(edition)
    meta = _ed(ed)
    token = str((config or {}).get("token", "") or "").strip()
    cookie = str((config or {}).get("cookie", "") or "").strip()
    if (not token and not cookie) or (config or {}).get("demo_mode", False) or token == "demo" or cookie == "demo":
        return None

    cache_key = hashlib.sha256(f"{ed}|{token}|{cookie}".encode("utf-8")).hexdigest()
    now_ts = time.time()
    with _WB_CACHE_LOCK:
        cache = _WB_LIVE_CACHE[ed]
        if cache["key"] == cache_key and (now_ts - cache["ts"]) < 60.0:
            return cache["data"]

    headers = _wb_headers(config, edition=ed)
    ssl_ctx = _get_ssl_context(config)
    result = {}

    def _req(url, method="POST", body=b"{}"):
        req = urllib.request.Request(url, data=(body if method == "POST" else None), headers=headers, method=method)
        with urllib.request.urlopen(req, context=ssl_ctx, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))

    # 1. Total credits & credit groups
    try:
        r = _req(meta["summary_url"], "POST", b"{}")
        d = r.get("data") or {}
        if isinstance(d, dict) and d.get("TotalCredits") is not None:
            result["total_points"] = round(float(d.get("TotalCredits") or 0), 2)
            result["plan_name"] = d.get("SubscriptionPackageName") or ("Free Plan" if ed == "intl" else "体验版")
            groups = d.get("CreditGroups") or []
            total_cap = sum(float(g.get("CycleTotalCapacity") or 0) for g in groups)
            used_cap = sum(float(g.get("CycleUsedCapacity") or 0) for g in groups)
            if total_cap > 0:
                result["used_credits"] = round(used_cap, 2)
                result["total_credits_cap"] = round(total_cap, 2)
                result["used_percent"] = round(min(100.0, (used_cap / total_cap) * 100.0), 1)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            result["auth_expired"] = True
            result["summary_err"] = "登录态已失效 (HTTP 401)，请重新登录"
        else:
            result["summary_err"] = f"HTTP {e.code}"
    except Exception as e:
        result["summary_err"] = str(e)

    # 2. Checkin status
    try:
        r = _req(meta["checkin_status_url"], "POST", b"{}")
        d = r.get("data") or {}
        if isinstance(d, dict):
            result["checkin_active"] = bool(d.get("active", False))
            result["today_checked_in"] = bool(d.get("today_checked_in", False))
            result["checkin_streak_days"] = int(d.get("streak_days") or 0)
            result["daily_credit"] = int(d.get("daily_credit") or 100)
    except Exception:
        pass

    # 3. Growth center streak (CN only)
    if meta["streak_url"]:
        try:
            r = _req(meta["streak_url"], "GET")
            d = r.get("data") or {}
            streak = d.get("streak") or {}
            if isinstance(streak, dict):
                result["growth_streak_days"] = int(streak.get("days") or 0)
                result["month_total_days"] = int(streak.get("month_total_days") or 0)
        except Exception:
            pass

    # 4. Nearest expiring bonus credits
    try:
        r = _req(meta["free_pkg_url"], "POST", b"{}")
        accounts = (r.get("data") or {}).get("Accounts") or []
        expiring = []
        for acc in accounts:
            rem = float(acc.get("CycleCapacityRemainPrecise") or 0)
            end_t = str(acc.get("CycleEndTime") or "").strip()
            if rem > 0 and end_t:
                expiring.append((end_t, round(rem, 2)))
        if expiring:
            expiring.sort(key=lambda x: x[0])
            soon_end, soon_rem = expiring[0]
            result["nearest_expire_time"] = soon_end
            result["nearest_expire_credits"] = soon_rem
            result["nearest_expire_human"] = f"{soon_rem} 积分将于 {soon_end[:16]} 到期"
    except Exception:
        pass

    with _WB_CACHE_LOCK:
        _WB_LIVE_CACHE[ed]["key"] = cache_key
        _WB_LIVE_CACHE[ed]["ts"] = now_ts
        _WB_LIVE_CACHE[ed]["data"] = result if result else None
    return result if result else None


def run_workbuddy_checkin(config=None, force=False, edition="cn"):
    if config is None:
        config = {}
    ed = _norm_edition(edition)
    meta = _ed(ed)

    today_str = time.strftime("%Y-%m-%d")
    now_str = time.strftime("%Y-%m-%d %H:%M:%S")
    history = _load_history(ed)
    records = history.get("records", [])

    today_records = [r for r in records if r.get("date") == today_str and r.get("success")]
    if today_records and not force:
        return {
            "success": True,
            "edition": ed,
            "already_done": True,
            "message": f"{meta['label']} 今日 ({today_str}) 已签到完成",
            "last_record": today_records[-1],
        }

    token = str(config.get("token", "") or "").strip()
    cookie = str(config.get("cookie", "") or "").strip()
    api_url = str(config.get("checkin_url", "") or "").strip() or meta["daily_checkin_url"]
    if ed == "cn" and ("workbuddy.qq.com" in api_url or api_url.rstrip("/").endswith("/billing/meter/checkin")):
        api_url = meta["daily_checkin_url"]
    demo_mode = bool(config.get("demo_mode", False))

    if not token and not cookie and not demo_mode:
        record = {
            "date": today_str,
            "time": now_str,
            "success": False,
            "message": f"未配置 {meta['label']} Token 或 Cookie，请在设置中登录或填写凭据",
        }
        return {"success": False, "edition": ed, "message": record["message"], "record": record}

    # Demo mode simulation
    if demo_mode or token == "demo" or cookie == "demo":
        last_ok = next((r for r in reversed(records) if r.get("success")), None)
        prev_pts = int(last_ok.get("total_points", 1750 if ed == "cn" else 820)) if last_ok else (1750 if ed == "cn" else 820)
        prev_days = int(last_ok.get("consecutive_days", 2)) if last_ok else 2
        new_pts = prev_pts + 100
        new_days = prev_days + (0 if today_records else 1)
        record = {
            "date": today_str,
            "time": now_str,
            "success": True,
            "message": f"{meta['label']} 签到成功！获得 +100 积分 (演示模式)",
            "reward_points": 100,
            "consecutive_days": new_days,
            "total_points": new_pts,
        }
        records.append(record)
        history["records"] = records[-50:]
        _save_history(history, ed)
        return {"success": True, "edition": ed, "message": record["message"], "record": record}

    headers = _wb_headers(config, edition=ed)
    ssl_ctx = _get_ssl_context(config)
    try:
        req = urllib.request.Request(api_url, data=b"{}", headers=headers, method="POST")
        with urllib.request.urlopen(req, context=ssl_ctx, timeout=12) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            res_data = json.loads(body)

        code = res_data.get("code", res_data.get("status", 0))
        is_ok = code in (0, 200, "0", "200", "SUCCESS")
        msg = res_data.get("msg", res_data.get("message", "签到请求已处理"))
        data_field = res_data.get("data") or {}
        if not isinstance(data_field, dict):
            data_field = {}

        reward = data_field.get("credit", data_field.get("points", data_field.get("bonus", data_field.get("reward", 100))))
        total = data_field.get("total_credits", data_field.get("total_points", data_field.get("current_points", 0)))
        consec = data_field.get("streak_days", data_field.get("consecutive_days", 1))
        if is_ok and msg in ("OK", "ok", ""):
            msg = f"签到成功！获得 +{reward} 积分"

        with _WB_CACHE_LOCK:
            _WB_LIVE_CACHE[ed]["ts"] = 0.0

        record = {
            "date": today_str,
            "time": now_str,
            "success": is_ok,
            "message": msg if is_ok else f"签到返回异常: {msg}",
            "reward_points": reward if is_ok else 0,
            "consecutive_days": consec,
            "total_points": total,
        }
        records.append(record)
        history["records"] = records[-50:]
        _save_history(history, ed)
        return {"success": is_ok, "edition": ed, "message": record["message"], "record": record}
    except urllib.error.HTTPError as e:
        err_msg = f"HTTP 错误: {e.code} {e.reason}"
    except Exception as e:
        err_msg = f"请求失败: {e}"

    record = {"date": today_str, "time": now_str, "success": False, "message": err_msg}
    records.append(record)
    history["records"] = records[-50:]
    _save_history(history, ed)
    return {"success": False, "edition": ed, "message": err_msg, "record": record}


def get_workbuddy_status(config=None, edition="cn"):
    if config is None:
        config = {}
    ed = _norm_edition(edition)
    meta = _ed(ed)

    status = {
        "name": meta["label"],
        "edition": ed,
        "running": False,
        "pid": None,
        "configured": False,
        "auto_checkin_enabled": config.get("auto_checkin_enabled", True),
        "checkin_time": config.get("checkin_time", "09:00"),
        "today_checked_in": False,
        "last_checkin_time": None,
        "last_checkin_message": "暂无记录",
        "consecutive_days": 0,
        "total_points": 0,
        "auth_expired": False,
        "nearest_expire_human": "",
        "five_hour_usage": {
            "used_requests": 12 if config.get("demo_mode") else 0,
            "limit_requests": 100,
            "percent": 12.0 if config.get("demo_mode") else 0.0,
            "status": "normal",
            "reset_countdown_human": "5小时滑动重置",
            "human_used": "12 / 100 次" if config.get("demo_mode") else "0 / 100 次",
        },
        "recent_history": [],
    }

    # 1. Process check (distinguish CN vs AI/intl)
    my_pid = os.getpid()
    try:
        from monitors import get_cached_ps_output
        ps_output = get_cached_ps_output()
        for line in ps_output.splitlines():
            line_strip = line.strip()
            if "grep" in line_strip or "workbuddy.py" in line_strip:
                continue
            parts = line_strip.split(None, 1)
            if not parts:
                continue
            try:
                pid = int(parts[0])
                if pid == my_pid:
                    continue
            except ValueError:
                continue
            cmd = parts[1].lower() if len(parts) > 1 else ""
            if ed == "intl":
                if any(k in cmd for k in meta["process_keywords"]):
                    status["running"] = True
                    status["pid"] = pid
                    break
            else:
                if "workbuddy ai" in cmd or "workbuddy-ai" in cmd:
                    continue
                if any(k in cmd for k in meta["process_keywords"]):
                    status["running"] = True
                    status["pid"] = pid
                    break
    except Exception:
        pass

    # 2. Config check
    if config.get("token") or config.get("cookie") or config.get("demo_mode"):
        status["configured"] = True

    # 3. Read edition-specific history
    today_str = time.strftime("%Y-%m-%d")
    history = _load_history(ed)
    records = history.get("records", [])
    status["recent_history"] = records[-5:]

    if records:
        last = records[-1]
        status["last_checkin_time"] = last.get("time")
        status["last_checkin_message"] = last.get("message", "")
        last_success = next((r for r in reversed(records) if r.get("success")), None)
        if last_success:
            status["consecutive_days"] = last_success.get("consecutive_days", 0)
            status["total_points"] = last_success.get("total_points", 0)

    for r in reversed(records):
        if r.get("date") == today_str and r.get("success"):
            status["today_checked_in"] = True
            break

    # 4. Merge live API data when authenticated
    live = _fetch_workbuddy_live_data(config, edition=ed)
    if live:
        if live.get("auth_expired"):
            status["auth_expired"] = True
            status["last_checkin_message"] = live.get("summary_err", "登录态已失效，请重新登录")
        if live.get("nearest_expire_human"):
            status["nearest_expire_human"] = live["nearest_expire_human"]
        if "total_points" in live:
            status["total_points"] = live["total_points"]
        if live.get("checkin_streak_days", 0) > 0:
            status["consecutive_days"] = live["checkin_streak_days"]
        elif live.get("growth_streak_days", 0) > 0:
            status["consecutive_days"] = live["growth_streak_days"]
        if live.get("today_checked_in"):
            status["today_checked_in"] = True
        if "total_credits_cap" in live:
            pct = live.get("used_percent", 0.0)
            plan_name = live.get("plan_name", "Free Plan" if ed == "intl" else "体验版")
            extra = f" · 月累计活跃 {live.get('month_total_days', 0)} 天" if ed == "cn" and live.get("month_total_days") else ""
            status["five_hour_usage"] = {
                "used_requests": live.get("used_credits", 0),
                "limit_requests": live.get("total_credits_cap", 0),
                "percent": pct,
                "status": "critical" if pct >= 90 else ("warning" if pct >= 70 else "normal"),
                "reset_countdown_human": f"{plan_name}{extra}",
                "human_used": f"已用 {live.get('used_credits', 0)} / {live.get('total_credits_cap', 0)} 积分",
            }

    return status


# Convenience wrappers for International edition (workbuddy.ai)
def get_workbuddy_intl_status(config=None):
    return get_workbuddy_status(config=config, edition="intl")


def run_workbuddy_intl_checkin(config=None, force=False):
    return run_workbuddy_checkin(config=config, force=force, edition="intl")


def start_workbuddy_intl_web_login():
    return start_workbuddy_web_login(edition="intl")


def poll_workbuddy_intl_web_login(save_callback=None):
    return poll_workbuddy_web_login(save_callback=save_callback, edition="intl")


def refresh_workbuddy_intl_token(config, save_callback=None):
    return refresh_workbuddy_token(config, save_callback=save_callback, edition="intl")


if __name__ == "__main__":
    print(json.dumps({
        "cn": get_workbuddy_status({}, edition="cn"),
        "intl": get_workbuddy_status({}, edition="intl"),
    }, indent=2, ensure_ascii=False))
