#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MWS (cloud.m-ws.cc) 自动续期脚本

原理（2026-12 新版）：
  Bot/Site 有 7 天倒计时，到期自动停止。
  续期 = POST /api/bots|{sites}/{id}/renew
  请求体必须带 Cloudflare Turnstile token：
      {"turnstile_token": "<cf-turnstile-response>"}
  否则返回 403 captcha_required：
      延長には画面での確認が必要です。ダッシュボードから延長してください。

  前端流程：
    1. GET /api/auth/me → turnstile_site_key
    2. 用 sitekey + action=renew 解 Turnstile
    3. POST renew 带 turnstile_token

  本脚本用打码平台（2captcha / CapMonster / CapSolver）解 Turnstile，
  每周一、三、五跑一次，把所有 Bot/Site 全部续期。

登录态：__Host-mrtcloud_token（JWT，约 26 天有效）。
  每次成功请求若服务端通过 Set-Cookie 下发新 token，脚本会自动捕获，
  并在续期成功后用 GitHub CLI 把新 token 写回仓库 Secret MWS_TOKEN
  （需额外配置 GH_PAT）。

通知：走 notify-gateway（notify.py 上报结构化结果，网关统一发邮件 + Telegram）。
  仓库只需配 NOTIFY_URL / NOTIFY_TOKEN，不内置 SMTP / TG。

依赖：requests（pip install requests）；更新 Secret 需要 gh CLI（GitHub Actions 自带）

Secrets：
  MWS_TOKEN          必填  登录 cookie 值
  CAPTCHA_API_KEY    必填  打码平台 API Key（2captcha / CapMonster / CapSolver）
  CAPTCHA_PROVIDER   可选  2captcha | capmonster | capsolver  默认 2captcha
  NOTIFY_URL         可选  通知网关
  NOTIFY_TOKEN       可选  通知网关 token
  GH_PAT             可选  用于自动刷新 MWS_TOKEN Secret
"""
import os
import sys
import json
import time
import subprocess
import urllib.error
from datetime import datetime
import requests
from notify import notify

API = "https://cloud.m-ws.cc/api"
PAGE_URL = "https://cloud.m-ws.cc/dash"
# Cloudflare 对 Python 默认 UA 返回 403 (error 1010)，需伪装成浏览器
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
COOKIE_NAME = "__Host-mrtcloud_token"

# 打码平台配置
CAPTCHA_PROVIDER = (os.environ.get("CAPTCHA_PROVIDER") or "2captcha").strip().lower()
CAPTCHA_API_KEY = (os.environ.get("CAPTCHA_API_KEY")
                   or os.environ.get("TWOCAPTCHA_API_KEY")
                   or os.environ.get("CAPMONSTER_API_KEY")
                   or os.environ.get("CAPSOLVER_API_KEY")
                   or "").strip()

# 各平台 createTask / getResult 端点
_CAPTCHA_ENDPOINTS = {
    "2captcha": {
        "create": "https://api.2captcha.com/createTask",
        "result": "https://api.2captcha.com/getTaskResult",
        "task_type": "TurnstileTaskProxyless",
    },
    "capmonster": {
        "create": "https://api.capmonster.cloud/createTask",
        "result": "https://api.capmonster.cloud/getTaskResult",
        "task_type": "TurnstileTaskProxyless",
    },
    "capsolver": {
        "create": "https://api.capsolver.com/createTask",
        "result": "https://api.capsolver.com/getTaskResult",
        "task_type": "AntiTurnstileTaskProxyLess",
    },
}


def http(path, method="GET", token=None, json_body=None):
    """请求 API，返回 (status_code, body, new_token)。

    new_token：若响应 Set-Cookie 中带有刷新后的 __Host-mrtcloud_token 则返回该值，
    否则返回 None。网络异常返回 (0, 错误信息, None)。
    """
    headers = {"User-Agent": UA}
    if token:
        headers["Cookie"] = COOKIE_NAME + "=" + token
    if method != "GET":
        headers["Content-Type"] = "application/json"
    try:
        kwargs = {"headers": headers, "timeout": 30}
        if json_body is not None:
            kwargs["json"] = json_body
        resp = requests.request(method, API + path, **kwargs)
        new_token = None
        if COOKIE_NAME in resp.cookies:
            new_token = resp.cookies.get(COOKIE_NAME)
        if not new_token:
            set_cookie = resp.headers.get("Set-Cookie") or ""
            for part in set_cookie.split(","):
                if COOKIE_NAME + "=" in part:
                    val = part.split(COOKIE_NAME + "=", 1)[1].split(";")[0].strip()
                    if val:
                        new_token = val
                        break
        return resp.status_code, resp.text, new_token
    except requests.RequestException as e:
        return 0, str(e), None


def now_str():
    """本地时间（workflow 里设 TZ=Asia/Shanghai 则显示北京时间）。"""
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")


def solve_turnstile(sitekey, action="renew"):
    """用打码平台解 Cloudflare Turnstile，返回 token 字符串。

    失败抛 RuntimeError。
    """
    if not CAPTCHA_API_KEY:
        raise RuntimeError(
            "未配置 CAPTCHA_API_KEY（或 TWOCAPTCHA_API_KEY / CAPMONSTER_API_KEY / CAPSOLVER_API_KEY）。"
            "平台已强制 Turnstile，无打码 Key 无法自动续期。"
        )
    ep = _CAPTCHA_ENDPOINTS.get(CAPTCHA_PROVIDER)
    if not ep:
        raise RuntimeError(
            "不支持的 CAPTCHA_PROVIDER={!r}，可选: 2captcha / capmonster / capsolver".format(
                CAPTCHA_PROVIDER
            )
        )

    task = {
        "type": ep["task_type"],
        "websiteURL": PAGE_URL,
        "websiteKey": sitekey,
    }
    # 2captcha / CapMonster 支持 action；CapSolver 用 metadata
    if CAPTCHA_PROVIDER in ("2captcha", "capmonster"):
        task["action"] = action
    elif CAPTCHA_PROVIDER == "capsolver":
        task["metadata"] = {"action": action}

    create_payload = {
        "clientKey": CAPTCHA_API_KEY,
        "task": task,
    }
    print("[i] 向 {} 提交 Turnstile 任务 (sitekey={}… action={})".format(
        CAPTCHA_PROVIDER, sitekey[:12], action))
    try:
        r = requests.post(ep["create"], json=create_payload, timeout=30, headers={"User-Agent": UA})
        data = r.json()
    except Exception as e:
        raise RuntimeError("打码 createTask 网络异常: {}".format(e))

    # 统一错误码：errorId != 0 或 status error
    err_id = data.get("errorId", 0)
    if err_id:
        raise RuntimeError("打码 createTask 失败: {} {}".format(
            data.get("errorCode") or err_id, data.get("errorDescription") or data))

    task_id = data.get("taskId")
    if not task_id:
        raise RuntimeError("打码 createTask 未返回 taskId: {}".format(data))

    # 轮询结果，最长约 120s
    result_payload = {"clientKey": CAPTCHA_API_KEY, "taskId": task_id}
    for attempt in range(40):
        time.sleep(3)
        try:
            r = requests.post(ep["result"], json=result_payload, timeout=30, headers={"User-Agent": UA})
            data = r.json()
        except Exception as e:
            print("[!] 打码 getTaskResult 网络异常 (#{})：{}".format(attempt + 1, e))
            continue

        if data.get("errorId"):
            raise RuntimeError("打码 getTaskResult 失败: {} {}".format(
                data.get("errorCode") or data.get("errorId"),
                data.get("errorDescription") or data))

        status = data.get("status")
        if status == "ready":
            sol = data.get("solution") or {}
            token = sol.get("token") or sol.get("gRecaptchaResponse")
            if not token:
                raise RuntimeError("打码返回 ready 但无 token: {}".format(data))
            print("[✓] Turnstile 已解出 (taskId={}, 耗时约 {}s)".format(
                task_id, (attempt + 1) * 3))
            return token
        if status == "processing":
            continue
        # 未知状态
        print("[!] 打码状态={!r} raw={}".format(status, data))

    raise RuntimeError("打码超时未解出 Turnstile (taskId={})".format(task_id))


def collect(token):
    """拉取所有 Bot / Site，返回 [(kind, id, name, remaining_hours), ...] 以及最新 token。"""
    items = []
    current = token
    for kind, path, key in [("Bot", "/bots", "bots"), ("Site", "/sites", "sites")]:
        status, body, new_token = http(path, token=current)
        if new_token:
            current = new_token
        if status != 200:
            print("[!] 获取 {} 失败: HTTP {} {}".format(path, status, body))
            items.append((kind, None, "<列表获取失败 HTTP {}>".format(status), None))
            continue
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            data = []
        lst = data if isinstance(data, list) else data.get(key, [])
        for obj in lst or []:
            oid = obj.get("id")
            name = obj.get("name") or obj.get("username") or "id:{}".format(oid)
            timer = obj.get("timer") or {}
            rem = timer.get("remaining_hours")
            items.append((kind, oid, name, rem))
    return items, current


def renew_one(token, kind, oid, turnstile_token):
    """续期单个对象，返回 (ok, status, body, new_token)。

    请求体必须带 turnstile_token，否则 403 captcha_required。
    """
    path = "/bots/{}/renew".format(oid) if kind == "Bot" else "/sites/{}/renew".format(oid)
    status, body, new_token = http(
        path, method="POST", token=token,
        json_body={"turnstile_token": turnstile_token},
    )
    return (status == 200), status, body, new_token


def update_github_secret(new_token):
    """把新 token 写回 GitHub Secret MWS_TOKEN。

    需要环境变量 GH_PAT（具有 repo 或 Secrets: Write 权限的 Personal Access Token）。
    GitHub Actions 的 GITHUB_TOKEN 无法更新 repository secrets，因此必须使用 PAT。
    返回 (success: bool, message: str)
    """
    pat = (os.environ.get("GH_PAT") or "").strip()
    if not pat:
        return False, "未配置 GH_PAT，跳过自动更新 Secret（请添加具有 secrets 写权限的 PAT）"

    env = os.environ.copy()
    env["GH_TOKEN"] = pat
    try:
        result = subprocess.run(
            ["gh", "secret", "set", "MWS_TOKEN", "--body", new_token],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0:
            return True, "已通过 gh secret set 更新 MWS_TOKEN"
        err = (result.stderr or result.stdout or "").strip()
        return False, "gh secret set 失败 (exit {}): {}".format(result.returncode, err)
    except FileNotFoundError:
        return False, "未找到 gh 命令（GitHub Actions 环境应自带）"
    except subprocess.TimeoutExpired:
        return False, "gh secret set 超时"
    except Exception as e:
        return False, "更新 Secret 异常: {}".format(e)


def _report(level, title, content, details):
    """上报 notify-gateway；失败只打日志，不阻断续期主流程。"""
    try:
        notify(title, content, level=level, details=details)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        print("::warning::通知上报失败 HTTP {}: {}".format(e.code, body))
    except Exception as e:
        print("::warning::通知上报失败: {}".format(e))


def main():
    original_token = os.environ.get("MWS_TOKEN", "").strip()
    if not original_token:
        print("[✗] 环境变量 MWS_TOKEN 未设置")
        sys.exit(1)

    if not CAPTCHA_API_KEY:
        print("[✗] 环境变量 CAPTCHA_API_KEY 未设置")
        print("    平台已强制 Cloudflare Turnstile 人机验证，")
        print("    自动续期必须配置打码平台 Key（2captcha / CapMonster / CapSolver）。")
        print("    详见 README。")
        sys.exit(1)

    current_token = original_token

    # 0) 验证 token + 拿 turnstile_site_key
    status, body, new_token = http("/auth/me", token=current_token)
    if new_token:
        current_token = new_token
        print("[i] /auth/me 返回了新 token，已捕获")

    if status == 401:
        title = "⚠️ MWS token 已失效 ({})".format(now_str())
        content = ("请重新登录 cloud.m-ws.cc，F12 抓取 __Host-mrtcloud_token，"
                   "更新到 GitHub Secret MWS_TOKEN")
        print(title)
        print(content)
        _report("failed", title, content, None)
        sys.exit(1)
    if status != 200:
        print("[✗] 验证 token 异常: HTTP {} {}".format(status, body))
        sys.exit(1)

    try:
        me = json.loads(body)
    except (json.JSONDecodeError, AttributeError):
        me = {}
    who = me.get("username") or "?"
    sitekey = (me.get("turnstile_site_key") or "").strip()
    print("[✓] 登录有效: {}".format(who))
    if not sitekey:
        print("[✗] /auth/me 未返回 turnstile_site_key，无法解验证码")
        print("    响应片段: {}".format(body[:300]))
        sys.exit(1)
    print("[i] turnstile_site_key = {}…".format(sitekey[:16]))
    print("[i] 打码平台 = {} (key={}…)".format(CAPTCHA_PROVIDER, CAPTCHA_API_KEY[:6]))

    # 1) 拉取列表
    items, current_token = collect(current_token)
    if not items:
        title = "MWS 续期报告 ({}) · 无对象".format(now_str())
        print(title)
        _report("success", title, "账号下没有 Bot / Site，跳过。", None)
        return

    lines = []
    failed = 0
    detail_items = []

    for kind, oid, name, rem in items:
        if oid is None:
            lines.append("  · {} {}：列表获取失败".format(kind, name))
            detail_items.append({"id": "unknown", "name": name, "status": "failed",
                                 "error": "列表获取失败"})
            failed += 1
            continue

        # 每个对象单独解一次 Turnstile（token 单次有效）
        try:
            ts_token = solve_turnstile(sitekey, action="renew")
        except Exception as e:
            err = "Turnstile 求解失败: {}".format(e)
            lines.append("  · {} {}：{}".format(kind, name, err))
            detail_items.append({"id": str(oid), "name": name, "status": "failed",
                                 "error": err})
            failed += 1
            print("[✗] {} {} (id:{}) {}".format(kind, name, oid, err))
            continue

        ok, status, body, new_token = renew_one(current_token, kind, oid, ts_token)
        if new_token:
            current_token = new_token
            print("[i] 续期 {} 时捕获到新 token".format(name))

        rem_txt = "，续期前剩 {}h".format(int(rem)) if rem is not None else ""
        if ok:
            lines.append("  · {} {}：续期成功{}".format(kind, name, rem_txt))
            msg = rem_txt.strip().lstrip("，") if rem is not None else ""
            detail_items.append({"id": str(oid), "name": name, "status": "success",
                                 "message": msg})
            print("[✓] {} {} (id:{}) 续期成功{}".format(kind, name, oid, rem_txt))
        else:
            # 若仍报 captcha_required，可能是 token 被拒或过期
            lines.append("  · {} {}：续期失败 HTTP {} {}".format(
                kind, name, status, body.strip()[:200]))
            detail_items.append({"id": str(oid), "name": name, "status": "failed",
                                 "error": "HTTP {} {}".format(status, body.strip()[:200])})
            failed += 1
            print("[✗] {} {} (id:{}) 续期失败 HTTP {} {}".format(
                kind, name, oid, status, body.strip()[:120]))

    # 2) 汇总 + 通知
    total = len(items)
    success = total - failed
    level = "success" if failed == 0 else "partial"
    status_word = "完成" if failed == 0 else "部分失败"
    title = "MWS 续期报告 ({}) · {}".format(now_str(), status_word)
    content = "\n".join(lines)
    print("\n" + title + "\n" + content)

    # 3) 若捕获到新 token，自动写回 GitHub Secret
    token_updated = False
    token_update_msg = ""
    if current_token != original_token:
        ok, msg = update_github_secret(current_token)
        token_updated = ok
        token_update_msg = msg
        if ok:
            print("[✓] {}".format(msg))
            content += "\n\n[自动更新] MWS_TOKEN 已刷新并写回 GitHub Secret"
        else:
            print("[!] {}".format(msg))
            content += "\n\n[自动更新] 捕获到新 token，但写回 Secret 失败: {}".format(msg)
    else:
        print("[i] 本次未收到新 token（服务端可能未刷新 cookie），MWS_TOKEN 保持不变")

    _report(
        level,
        title,
        content,
        {
            "total": total,
            "success": success,
            "failed": failed,
            "details": detail_items,
            "token_refreshed": current_token != original_token,
            "token_secret_updated": token_updated,
            "token_update_message": token_update_msg,
            "captcha_provider": CAPTCHA_PROVIDER,
        },
    )
    if failed:
        sys.exit(1)


if __name__ == "__main__":
    main()
