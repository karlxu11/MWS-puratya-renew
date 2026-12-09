#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MWS (cloud.m-ws.cc) 自动续期与离线唤醒脚本
- 优先尝试 API 续期（遇到 403 自动回退）
- 彻底修复 networkidle 卡死问题 (使用 commit)
- 全元素级按钮探测 (解决只找到1个按钮的问题)
- 增强 Turnstile 轮询，确认 iframe 消失才算通过
- 修复核验逻辑，避免误报成功或失败
"""

import os
import sys
import json
import time
import random
import subprocess
from datetime import datetime
import requests

try:
    from patchright.sync_api import sync_playwright
    DRIVER_NAME = "Patchright (内核级反检测)"
except ImportError:
    from playwright.sync_api import sync_playwright
    DRIVER_NAME = "Playwright"

BASE_URL = "https://cloud.m-ws.cc"
DASH_URL = f"{BASE_URL}/dash"
API = f"{BASE_URL}/api"
COOKIE_NAME = "__Host-mrtcloud_token"
SCREENSHOT_DIR = "./screenshots"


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
    tg_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if not tg_token or not tg_chat_id:
        print("[-] 未配置 TG_BOT_TOKEN 或 TG_CHAT_ID，跳过 TG 文本推送。")
        return False

    url = f"https://api.telegram.org/bot{tg_token}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={"chat_id": tg_chat_id, "text": text, "parse_mode": "HTML"},
            timeout=30,
        )
        if resp.status_code == 200:
            print("[✓] Telegram 文本通知推送成功")
            return True
        print(f"[!] Telegram 文本推送失败: HTTP {resp.status_code} {resp.text}")
    except Exception as e:
        print(f"[!] Telegram 文本推送异常: {e}")
    return False


def send_tg_photo(photo_path, caption=""):
    tg_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if not tg_token or not tg_chat_id:
        print("[-] 未配置 TG，跳过截图推送。")
        return False

    if not os.path.exists(photo_path):
        print(f"[-] 截图文件不存在: {photo_path}")
        return send_tg_message(caption)

    url = f"https://api.telegram.org/bot{tg_token}/sendPhoto"
    try:
        with open(photo_path, "rb") as f:
            resp = requests.post(
                url,
                data={"chat_id": tg_chat_id, "caption": caption[:1024], "parse_mode": "HTML"},
                files={"photo": f},
                timeout=30,
            )
        if resp.status_code == 200:
            print(f"[✓] Telegram 截图推送成功: {os.path.basename(photo_path)}")
            return True
        print(f"[!] Telegram 截图推送失败: HTTP {resp.status_code} {resp.text}")
        return send_tg_message(caption)
    except Exception as e:
        print(f"[!] Telegram 截图推送异常: {e}")
        return send_tg_message(caption)


def extract_token_from_context(context):
    for c in context.cookies():
        if c.get("name") == COOKIE_NAME and c.get("value"):
            return c["value"]
    return None


def update_github_secret(new_token):
    pat = (os.environ.get("GH_PAT") or "").strip()
    if not pat:
        return False, "未配置 GH_PAT，跳过自动更新 Secret"

    env = os.environ.copy()
    env["GH_TOKEN"] = pat
    try:
        result = subprocess.run(
            ["gh", "secret", "set", "MWS_TOKEN", "--body", new_token],
            env=env, capture_output=True, text=True, timeout=30,
        )
        if result.returncode == 0:
            return True, "已通过 gh secret set 自动更新 MWS_TOKEN"
        err = (result.stderr or result.stdout or "").strip()
        return False, f"gh secret set 失败 (exit {result.returncode}): {err}"
    except Exception as e:
        return False, f"更新 Secret 异常: {e}"


def human_move_and_click(page, locator):
    try:
        box = locator.bounding_box()
        if box:
            target_x = box["x"] + box["width"] * random.uniform(0.3, 0.7)
            target_y = box["y"] + box["height"] * random.uniform(0.3, 0.7)
            page.mouse.move(
                target_x + random.uniform(-60, 60),
                target_y + random.uniform(-40, 40),
                steps=random.randint(8, 15),
            )
            page.wait_for_timeout(random.randint(150, 350))
            page.mouse.move(target_x, target_y, steps=random.randint(5, 10))
            page.wait_for_timeout(random.randint(100, 250))
            page.mouse.click(target_x, target_y)
        else:
            locator.click()
    except Exception as e:
        print(f"    [!] 拟真点击异常，尝试直接点击: {e}")
        try:
            locator.click(force=True)
        except:
            pass


def find_renew_buttons(page):
    """全元素级遍历，寻找所有包含续期关键词的可见按钮。"""
    keywords = ["renew", "延長", "续期", "更新", "extend"]
    candidates = page.locator("button, a, [role='button'], div[onclick], span[onclick]")
    results = []
    for i in range(candidates.count()):
        el = candidates.nth(i)
        try:
            if not el.is_visible():
                continue
            text = (el.inner_text() or "").strip().lower()
            if any(kw in text for kw in keywords):
                # 排除启动/重启按钮，防止误点
                if any(kw in text for kw in ["restart", "再起動", "重启", "start", "起動", "启动"]):
                    continue
                results.append(el)
        except Exception:
            continue
    return results


def solve_local_turnstile(page, max_attempts=5):
    """多次尝试处理 Turnstile，直到 iframe 消失或超时。"""
    for attempt in range(max_attempts):
        turnstile_frame = None
        for frame in page.frames:
            if "challenges.cloudflare.com" in frame.url:
                turnstile_frame = frame
                break
        
        if not turnstile_frame:
            print(f"[✓] Turnstile 已通过或消失 (尝试 {attempt + 1}/{max_attempts})")
            return True

        try:
            page.wait_for_timeout(2000)
            # 兼容常规勾选框或点击区域
            cb = turnstile_frame.locator("input[type='checkbox'], .cb-lb, #challenge-stage")
            if cb.count() > 0:
                print(f"[*] 检测到 Turnstile 验证框 (第 {attempt + 1} 次)，拟真点击...")
                human_move_and_click(page, cb.first)
                # 点击后给验证留出充足时间（可能包含无感验证延迟）
                page.wait_for_timeout(6000)
            else:
                page.wait_for_timeout(2000)
        except Exception as e:
            print(f"[!] Turnstile 交互提示: {e}")
    
    print("[!] Turnstile 多次尝试后仍未消失，可能未通过")
    return False


def wait_for_turnstile(page, timeout_sec=15):
    """在页面加载后，轮询等待 Turnstile iframe 出现。"""
    for _ in range(timeout_sec):
        for frame in page.frames:
            if "challenges.cloudflare.com" in frame.url:
                print("[*] 检测到 Turnstile iframe，等待稳定...")
                return True
        page.wait_for_timeout(1000)
    return False


def collect_via_context(api_context):
    items = []
    for kind, path, key in [("Bot", "/bots", "bots"), ("Site", "/sites", "sites")]:
        try:
            resp = api_context.get(API + path, timeout=30000)
            if not resp.ok:
                print(f"[!] 获取 {path} 失败: HTTP {resp.status}")
                items.append((kind, None, f"<列表获取失败 HTTP {resp.status}>", None, "unknown"))
                continue
            data = resp.json()
        except Exception as e:
            print(f"[!] 获取 {path} 异常: {e}")
            items.append((kind, None, "<列表获取异常>", None, "unknown"))
            continue

        lst = data if isinstance(data, list) else data.get(key, [])
        for obj in lst or []:
            oid = obj.get("id")
            name = obj.get("name") or obj.get("username") or f"id:{oid}"
            timer = obj.get("timer") or {}
            rem = timer.get("remaining_hours")

            raw_status = obj.get("status", obj.get("state", ""))
            if isinstance(raw_status, bool):
                status = "online" if raw_status else "offline"
            else:
                status = str(raw_status).lower() or ("online" if obj.get("is_online") else "unknown")

            items.append((kind, oid, name, rem, status))
    return items


def is_offline(status_str):
    return status_str in ["offline", "stopped", "0", "false", "suspended", "exited"]


def try_api_renew(api_context, items_before):
    """尝试通过 API 直接续期，遇到 403 视为需验证，静默返回。"""
    renewed = set()
    for kind, oid, name, _, _ in items_before:
        if oid is None:
            continue
        endpoint = f"{API}/bots/{oid}/renew" if kind == "Bot" else f"{API}/sites/{oid}/renew"
        try:
            resp = api_context.post(endpoint, timeout=30000)
            if resp.ok:
                print(f"[✓] API 直接续期成功: {kind} [{name}]")
                renewed.add((kind, oid))
            elif resp.status == 403:
                print(f"[i] API 续期需验证 (403): {kind} [{name}]，回退 UI")
            else:
                print(f"[!] API 续期返回 HTTP {resp.status}: {kind} [{name}]")
        except Exception as e:
            print(f"[!] API 续期异常: {kind} [{name}] - {e}")
    return renewed


def main():
    original_token = os.environ.get("MWS_TOKEN", "").strip()
    if not original_token:
        print("[✗] 环境变量 MWS_TOKEN 未设置")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    current_token = original_token
    print(f"[*] 浏览器引擎: {DRIVER_NAME}")

    with sync_playwright() as p:
        browser = None
        try:
            use_headless = False if os.environ.get("DISPLAY") else True
            browser = p.chromium.launch(
                headless=use_headless,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1366,900"],
            )
            context = browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="ja-JP",
            )
            context.add_cookies([{
                "name": COOKIE_NAME,
                "value": original_token,
                "domain": "cloud.m-ws.cc",
                "path": "/",
                "secure": True,
                "httpOnly": True,
                "sameSite": "Lax",
            }])

            page = context.new_page()

            # 0) Token 有效性验证
            resp = context.request.get(f"{API}/auth/me", timeout=30000)
            if resp.status == 401:
                msg = (
                    f"⚠️ <b>MWS Token 已失效</b> ({now_str()})\n\n"
                    f"请重新登录 <a href='{DASH_URL}'>cloud.m-ws.cc/dash</a>，"
                    f"F12 抓取 <code>__Host-mrtcloud_token</code> 并更新 GitHub Secret <code>MWS_TOKEN</code>。"
                )
                print(msg)
                send_tg_message(msg)
                sys.exit(1)
            if not resp.ok:
                print(f"[✗] 验证 token 异常: HTTP {resp.status}")
                sys.exit(1)
            who = resp.json().get("username", "?")
            print(f"[✓] 登录有效: {who}")

            # 1) 维护前状态
            items_before = collect_via_context(context.request)
            if not items_before:
                send_tg_message(f"<b>MWS 维护报告</b> ({now_str()})\n\n账号下暂无 Bot / Site，跳过。")
                return

            # 2) API 优先续期（403 时自动回退 UI）
            api_renewed = try_api_renew(context.request, items_before)

            # 3) 打开 Dashboard (commit 模式)
            print(f"[*] 打开控制面板 (commit): {DASH_URL}")
            try:
                page.goto(DASH_URL, wait_until="commit", timeout=45000)
            except Exception as e:
                print(f"[!] 页面导航异常（继续尝试）: {e}")

            page.wait_for_timeout(8000)  # 给前端和 Turnstile 渲染时间
            if wait_for_turnstile(page, timeout_sec=15):
                solve_local_turnstile(page)

            page.wait_for_timeout(2000)
            page.screenshot(path=f"{SCREENSHOT_DIR}/dash_before.png", full_page=True)

            # 3.1) 离线唤醒（UI + API 双保险）
            start_selector = (
                "button:has-text('Start'), button:has-text('起動'), button:has-text('启动'), "
                "a:has-text('Start'), a:has-text('起動'), a:has-text('启动')"
            )
            start_btns = page.locator(start_selector)
            for i in range(start_btns.count()):
                btn = start_btns.nth(i)
                try:
                    if not btn.is_visible():
                        continue
                    txt = btn.inner_text().strip().lower()
                    if "restart" in txt or "再起動" in txt or "重启" in txt:
                        continue
                    print(f"  ▶️ UI 启动按钮 [{btn.inner_text().strip()}]，拟真点击...")
                    human_move_and_click(page, btn)
                    page.wait_for_timeout(2000)
                except Exception as e:
                    print(f"  [!] 启动按钮提示: {e}")

            for kind, oid, name, _, status_before in items_before:
                if oid is not None and is_offline(status_before):
                    start_api = f"/bots/{oid}/start" if kind == "Bot" else f"/sites/{oid}/start"
                    try:
                        s_resp = context.request.post(API + start_api)
                        if s_resp.ok:
                            print(f"  -> [API] 已向离线实例 {kind} [{name}] 发送启动指令")
                    except Exception:
                        pass

            # 3.2) UI 续期
            renew_btns = find_renew_buttons(page)
            r_count = len(renew_btns)
            print(f"[*] Dashboard 全面扫描检测到 {r_count} 个续期按钮")

            for i in range(r_count):
                btn = renew_btns[i]
                try:
                    if not btn.is_visible():
                        continue
                    label = btn.inner_text().strip().replace("\n", " ")
                    print(f"  👆 拟真点击第 {i + 1}/{r_count} 个 [{label}]...")
                    
                    page.screenshot(path=f"{SCREENSHOT_DIR}/before_renew_{i}.png")
                    human_move_and_click(page, btn)
                    page.wait_for_timeout(2500)
                    
                    turnstile_passed = solve_local_turnstile(page)
                    if not turnstile_passed:
                        print(f"  [!] 第 {i + 1} 个按钮的 Turnstile 未通过，可能续期失败")
                    
                    confirm_btn = page.locator(
                        "[role='dialog'] button:has-text('Renew'), "
                        "[role='dialog'] button:has-text('延長'), "
                        "[role='dialog'] button:has-text('Confirm'), "
                        "[role='dialog'] button:has-text('確認'), "
                        "[role='dialog'] button:has-text('确定')"
                    )
                    if confirm_btn.count() > 0 and confirm_btn.first.is_visible():
                        print("  [*] 发现确认弹窗，等待验证后确认...")
                        page.wait_for_timeout(3000)
                        solve_local_turnstile(page)
                        human_move_and_click(page, confirm_btn.first)
                        page.wait_for_timeout(3000)
                    
                    page.screenshot(path=f"{SCREENSHOT_DIR}/after_renew_{i}.png")
                except Exception as e:
                    print(f"  [!] 第 {i + 1} 个续期按钮异常: {e}")

            # 4) 刷新截图
            page.wait_for_timeout(4000)
            try:
                page.reload(wait_until="commit", timeout=45000)
            except Exception as e:
                print(f"[!] 刷新页面异常: {e}")
            page.wait_for_timeout(6000)
            after_pic = f"{SCREENSHOT_DIR}/dash_after.png"
            page.screenshot(path=after_pic, full_page=True)
            print(f"[📸] 最新截图: {after_pic}")

            latest_cookie_token = extract_token_from_context(context)
            if latest_cookie_token and latest_cookie_token != original_token:
                current_token = latest_cookie_token
                print("[i] 捕获到刷新后的新 Token")

            # 5) 二次核验
            items_after = collect_via_context(context.request)
            after_map = {(k, oid): (rem, st) for k, oid, _, rem, st in items_after if oid is not None}

            lines = []
            failed = 0
            for kind, oid, name, rem_before, status_before in items_before:
                if oid is None:
                    lines.append(f"  · ❌ {kind} {name}：列表获取失败")
                    failed += 1
                    continue

                rem_after, status_after = after_map.get((kind, oid), (None, "unknown"))
                b_val = int(rem_before) if rem_before is not None else 0
                a_val = int(rem_after) if rem_after is not None else 0

                # 严谨的通过判定：
                # 1. 剩余时间 >= 167 小时（重置）
                # 2. 或者剩余时间相比之前增加
                # 3. 排除 0h -> 0h 的假成功
                ok = False
                if rem_after is not None:
                    if a_val >= 167 or a_val > b_val:
                        ok = True
                
                state_icon = "🔴 离线" if is_offline(status_after) else "🟢 在线"
                if is_offline(status_before) and not is_offline(status_after):
                    state_icon = "🚀 已唤醒在线"

                if ok:
                    lines.append(f"  · ✅ <b>{kind} {name}</b>：{b_val}h → <b>{a_val}h</b> | {state_icon}")
                    print(f"[✓] {kind} {name}: {b_val}h -> {a_val}h | {state_icon}")
                else:
                    lines.append(f"  · ❌ <b>{kind} {name}</b>：续期未生效（{b_val}h → {a_val}h）| {state_icon}")
                    print(f"[✗] {kind} {name}: 续期未生效（{b_val}h -> {a_val}h）")
                    failed += 1

            status_word = "全部完成" if failed == 0 else "部分失败"
            title = f"MWS 自动维护报告 ({now_str()}) · {status_word}"
            content = "\n".join(lines)

            # 6) Token 刷新回写
            if current_token != original_token:
                ok_sec, msg = update_github_secret(current_token)
                print(f"[i] Token 刷新结果: {msg}")
                if ok_sec:
                    content += "\n\n🔄 <i>检测到会话刷新，MWS_TOKEN 已自动更新</i>"
            else:
                print("[i] 本次未收到新 token，MWS_TOKEN 保持不变")

            caption = f"<b>{title}</b>\n\n{content}"
            print("\n" + title + "\n" + content.replace("<b>", "").replace("</b>", ""))
            send_tg_photo(after_pic, caption)

            if failed > 0:
                sys.exit(1)

        finally:
            if browser:
                browser.close()
                print("[*] 已释放浏览器进程。")


if __name__ == "__main__":
    main()
