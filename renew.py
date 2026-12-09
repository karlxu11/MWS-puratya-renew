#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MWS 自动续期与唤醒脚本 (Turnstile 双方案版)
- 方案一：patchright-turnstile 外部解算 (需 PEAK_API_KEY)
- 方案二：deflare 本地坐标点击 (无需外部 API)
- 使用持久化上下文保存 Turnstile clearance cookie
"""

import os, sys, re, json, time, random, subprocess
from datetime import datetime
import requests

try:
    from patchright.sync_api import sync_playwright
    DRIVER_NAME = "Patchright"
except ImportError:
    from playwright.sync_api import sync_playwright
    DRIVER_NAME = "Playwright"

try:
    from patchright_turnstile import solve_turnstile_sync
    HAS_SOLVER = True
except ImportError:
    HAS_SOLVER = False
    print("[!] patchright_turnstile 未安装，外部解算不可用")

try:
    from deflare import Solver
    HAS_DEFLARE = True
except ImportError:
    HAS_DEFLARE = False
    print("[!] deflare 未安装，本地点击不可用")

BASE_URL = "https://cloud.m-ws.cc"
DASH_URL = f"{BASE_URL}/dash"
API = f"{BASE_URL}/api"
COOKIE_NAME = "__Host-mrtcloud_token"
SCREENSHOT_DIR = "./screenshots"
PROFILE_DIR = "./mws_profile"  # 持久化目录，保存 Turnstile clearance cookie


def now_str():
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def clean_and_ensure_dir(path):
    if os.path.exists(path):
        for f in os.listdir(path):
            fp = os.path.join(path, f)
            if os.path.isfile(fp):
                try:
                    os.unlink(fp)
                except Exception:
                    pass
    else:
        os.makedirs(path)


def send_tg_message(text):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat:
        return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML"}, timeout=30)
        if r.status_code == 200:
            print("[✓] TG 文本推送成功")
            return True
    except Exception as e:
        print(f"[!] TG 文本异常: {e}")
    return False


def send_tg_photo(path, caption=""):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat:
        return False
    if not os.path.exists(path):
        return send_tg_message(caption)
    try:
        with open(path, "rb") as f:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto",
                              data={"chat_id": chat, "caption": caption[:1024], "parse_mode": "HTML"},
                              files={"photo": f}, timeout=30)
        if r.status_code == 200:
            print(f"[✓] TG 截图成功: {os.path.basename(path)}")
            return True
        return send_tg_message(caption)
    except Exception as e:
        print(f"[!] TG 截图异常: {e}")
        return send_tg_message(caption)


def extract_token(context):
    for c in context.cookies():
        if c.get("name") == COOKIE_NAME and c.get("value"):
            return c["value"]
    return None


def update_github_secret(new_token):
    pat = (os.environ.get("GH_PAT") or "").strip()
    if not pat:
        return False, "未配置 GH_PAT"
    env = os.environ.copy()
    env["GH_TOKEN"] = pat
    try:
        r = subprocess.run(["gh", "secret", "set", "MWS_TOKEN", "--body", new_token],
                           env=env, capture_output=True, text=True, timeout=30)
        if r.returncode == 0:
            return True, "Secret 已更新"
        return False, f"gh 失败: {(r.stderr or r.stdout).strip()}"
    except Exception as e:
        return False, f"更新异常: {e}"


# ==================== Turnstile 双方案处理 ====================

def handle_turnstile_by_solver(page):
    """方案一：patchright-turnstile 外部解算 (需 PEAK_API_KEY)"""
    peak_api_key = (os.environ.get("PEAK_API_KEY") or "").strip()
    if not HAS_SOLVER or not peak_api_key:
        print("[!] 外部解算不可用 (未安装 patchright_turnstile 或未配置 PEAK_API_KEY)")
        return False

    has_turnstile = any("challenges.cloudflare.com" in f.url for f in page.frames)
    if not has_turnstile:
        print("[✓] 未检测到 Turnstile")
        return True

    proxy = os.environ.get("NODE_LINK") or os.environ.get("PROXY_URL")
    try:
        print("[*] 调用 Peak 解算 Turnstile...")
        token = solve_turnstile_sync(
            page,
            api_key=peak_api_key,
            proxy=proxy,
            timeout=120.0
        )
        if token:
            print("[✓] Peak Token 注入成功")
            page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] Peak 解算异常: {e}")
    return False


def handle_turnstile_local(page):
    """方案二：deflare 本地穿透 Shadow DOM 点击"""
    if not HAS_DEFLARE:
        print("[!] deflare 未安装")
        return False
    try:
        print("[*] deflare 本地尝试绕过 Turnstile...")
        success = Solver.expectAndBypass(
            page, backend="patchright",
            wait_seconds=5, max_attempts=10
        )
        if success:
            print("[✓] deflare 本地绕过成功")
            page.wait_for_timeout(3000)
            return True
        print("[!] deflare 本地绕过失败")
    except Exception as e:
        print(f"[!] deflare 异常: {e}")
    return False


def handle_turnstile(page):
    """双方案：优先外部解算，失败则本地点击"""
    if handle_turnstile_by_solver(page):
        return True
    return handle_turnstile_local(page)


# ==================== 状态采集与续期 ====================

def collect_via_context(api_context):
    items = []
    for kind, path, key in [("Bot", "/bots", "bots"), ("Site", "/sites", "sites")]:
        try:
            r = api_context.get(API + path, timeout=30000)
            if not r.ok:
                items.append((kind, None, f"<HTTP {r.status}>", None, "unknown"))
                continue
            data = r.json()
            lst = data if isinstance(data, list) else data.get(key, [])
            for obj in (lst or []):
                oid = obj.get("id")
                name = obj.get("name") or obj.get("username") or f"id:{oid}"
                rem = (obj.get("timer") or {}).get("remaining_hours")
                raw = obj.get("status", obj.get("state", ""))
                st = ("online" if raw else "offline") if isinstance(raw, bool) else (str(raw).lower() or ("online" if obj.get("is_online") else "unknown"))
                items.append((kind, oid, name, rem, st))
        except Exception as e:
            items.append((kind, None, f"<异常 {e}>", None, "unknown"))
    return items


def is_offline(st):
    return st in ["offline", "stopped", "0", "false", "suspended", "exited"]


def try_api_renew(api_context, items_before):
    headers = {"X-Requested-With": "XMLHttpRequest", "Referer": DASH_URL}
    renewed = set()
    for kind, oid, name, _, _ in items_before:
        if oid is None:
            continue
        ep = f"{API}/bots/{oid}/renew" if kind == "Bot" else f"{API}/sites/{oid}/renew"
        try:
            r = api_context.post(ep, headers=headers, timeout=30000)
            if r.ok:
                print(f"[✓] API 续期成功: {kind} [{name}]")
                renewed.add((kind, oid))
            elif r.status == 403:
                print(f"[i] API 需验证 (403): {kind} [{name}]")
        except Exception as e:
            print(f"[!] API 异常: {kind} [{name}] - {e}")
    return renewed


def find_renew_elements(page):
    """正则匹配所有可交互元素，扩大候选范围"""
    pat = re.compile(r"renew|延長|续期|更新|extend", re.I)
    exclude = re.compile(r"restart|再起動|重启|start|起動|启动", re.I)
    candidates = page.locator("button, a, [role='button'], div[onclick], span[onclick], li[onclick], div[class*='btn'], span[class*='btn']")
    found = []
    for i in range(candidates.count()):
        el = candidates.nth(i)
        try:
            if not el.is_visible():
                continue
            txt = (el.inner_text() or "").strip()
            if pat.search(txt) and not exclude.search(txt):
                found.append((el, txt))
        except Exception:
            continue
    return found


# ==================== 主流程 ====================

def main():
    mws_token = os.environ.get("MWS_TOKEN", "").strip()
    if not mws_token:
        print("[✗] MWS_TOKEN 未设置")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    print(f"[*] 引擎: {DRIVER_NAME}")

    with sync_playwright() as p:
        browser = None
        try:
            # 使用持久化上下文，保留 Turnstile clearance cookie
            # 关键：headless=False + no_viewport=True + persistent context
            if os.environ.get("DISPLAY"):
                browser = p.chromium.launch_persistent_context(
                    user_data_dir=PROFILE_DIR,
                    headless=False,
                    no_viewport=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
                )
                ctx = browser
            else:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                ctx = browser.new_context(viewport={"width": 1366, "height": 900}, locale="ja-JP")

            # 注入 Cookie
            ctx.add_cookies([{
                "name": COOKIE_NAME, "value": mws_token, "domain": "cloud.m-ws.cc",
                "path": "/", "secure": True, "httpOnly": True, "sameSite": "Lax"
            }])

            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            # 0) Token 验证
            r = ctx.request.get(f"{API}/auth/me", timeout=30000)
            if r.status == 401:
                msg = f"⚠️ <b>Token 失效</b> ({now_str()})\n请更新 Secret MWS_TOKEN"
                send_tg_message(msg)
                print(msg)
                sys.exit(1)
            print(f"[✓] 登录有效: {r.json().get('username', '?')}")

            # 1) 维护前状态
            items_before = collect_via_context(ctx.request)
            if not items_before:
                send_tg_message(f"<b>MWS 报告</b> ({now_str()})\n无实例，跳过。")
                return

            # 2) API 直连续期尝试
            api_renewed = try_api_renew(ctx.request, items_before)

            # 3) 打开 Dashboard
            print(f"[*] 打开 Dashboard: {DASH_URL}")
            try:
                page.goto(DASH_URL, wait_until="commit", timeout=45000)
            except Exception as e:
                print(f"[!] 导航异常: {e}")
            page.wait_for_timeout(6000)

            # 4) Turnstile 双方案处理
            handle_turnstile(page)
            page.screenshot(path=f"{SCREENSHOT_DIR}/dash_before.png", full_page=True)

            # 5) 离线唤醒（API + UI 双保险）
            for kind, oid, name, _, st in items_before:
                if oid is not None and is_offline(st):
                    ep = f"/bots/{oid}/start" if kind == "Bot" else f"/sites/{oid}/start"
                    try:
                        s = ctx.request.post(API + ep)
                        if s.ok:
                            print(f"  -> [API] 已启动 {kind} [{name}]")
                    except Exception:
                        pass
                    # Site 启动后额外等待
                    if kind == "Site":
                        page.wait_for_timeout(8000)

            # 6) UI 续期
            renew_els = find_renew_elements(page)
            print(f"[*] UI 检测到 {len(renew_els)} 个续期元素")
            for idx, (el, label) in enumerate(renew_els):
                print(f"  👆 [{idx+1}/{len(renew_els)}] {label[:40]}")
                page.screenshot(path=f"{SCREENSHOT_DIR}/before_{idx}.png")
                try:
                    el.click(force=True)
                    page.wait_for_timeout(3000)
                    # 点击后再次处理可能出现的 Turnstile
                    handle_turnstile(page)
                    page.screenshot(path=f"{SCREENSHOT_DIR}/after_{idx}.png")
                except Exception as e:
                    print(f"  [!] 元素 {idx} 处理异常: {e}")

            # 7) 刷新并截图
            page.wait_for_timeout(3000)
            try:
                page.reload(wait_until="commit", timeout=45000)
            except Exception as e:
                print(f"[!] 刷新异常: {e}")
            page.wait_for_timeout(6000)
            after_pic = f"{SCREENSHOT_DIR}/dash_after.png"
            page.screenshot(path=after_pic, full_page=True)
            print(f"[📸] 最终截图: {after_pic}")

            # 8) Token 刷新检查
            latest = extract_token(ctx)
            if latest and latest != mws_token:
                mws_token = latest
                print("[i] 捕获新 Token")

            # 9) 二次核验
            items_after = collect_via_context(ctx.request)
            after_map = {(k, oid): (rem, st) for k, oid, _, rem, st in items_after if oid is not None}
            lines, failed = [], 0
            for kind, oid, name, rem_b, st_b in items_before:
                if oid is None:
                    lines.append(f"  · ❌ {kind} {name}：列表失败")
                    failed += 1
                    continue
                rem_a, st_a = after_map.get((kind, oid), (None, "unknown"))
                b = int(rem_b) if rem_b is not None else 0
                a = int(rem_a) if rem_a is not None else 0
                ok = (rem_a is not None) and (a >= 167 or a > b)
                icon = "🔴 离线" if is_offline(st_a) else "🟢 在线"
                if is_offline(st_b) and not is_offline(st_a):
                    icon = "🚀 已唤醒"
                if ok:
                    lines.append(f"  · ✅ <b>{kind} {name}</b>：{b}h → <b>{a}h</b> | {icon}")
                else:
                    lines.append(f"  · ❌ <b>{kind} {name}</b>：未生效（{b}h → {a}h）| {icon}")
                    failed += 1

            status = "全部完成" if failed == 0 else "部分失败"
            title = f"MWS 报告 ({now_str()}) · {status}"
            content = "\n".join(lines)

            # 10) Token 回写
            if mws_token != os.environ.get("MWS_TOKEN"):
                ok, msg = update_github_secret(mws_token)
                print(f"[i] {msg}")

            caption = f"<b>{title}</b>\n\n{content}"
            print("\n" + title + "\n" + content.replace("<b>", "").replace("</b>", ""))
            send_tg_photo(after_pic, caption)
            if failed > 0:
                sys.exit(1)

        finally:
            if browser:
                try:
                    browser.close()
                except Exception:
                    pass
                print("[*] 浏览器已释放")


if __name__ == "__main__":
    main()
