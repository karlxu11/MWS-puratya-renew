#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MWS (cloud.m-ws.cc) 自动续期与离线唤醒脚本 (内核级反检测浏览器 + 原生 TG 图文直连版)

核心方案说明：
1. 舍弃外部通知网关：原生直连 Telegram Bot API，每次执行后直接向您的 TG 发送文字报告与 Dashboard 最新状态截图。
2. 不依赖任何打码平台：
   - MWS 面板已限制纯接口续期（返回 403 captcha_required），必须在 Dashboard 画面中完成验证。
   - 本脚本弃用易被识别的常规无头模式，改用 Patchright（Chromium 底层源码级去特征驱动）配合 Linux Xvfb 虚拟有头显示器（headed 模式）及人类拟真鼠标轨迹/延迟，使 Cloudflare Turnstile / 前端人机校验在本地无感自动通过。
3. 双重验证与离线守护：自动检测离线实例并发送启动指令；续期后通过接口二次核验剩余时间（重置回 168h）及在线状态。
"""

import os
import sys
import json
import time
import random
import subprocess
from datetime import datetime
import requests

# 优先使用内核级反检测驱动 patchright，本地调试未安装时自动回退到 playwright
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
    """本地时间（workflow 中设 TZ=Asia/Shanghai 则显示北京时间）。"""
    return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def clean_and_ensure_dir(path):
    """清理历史截图并确保目录存在。"""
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
    """原生直连 Telegram 发送纯文本消息（用于 Token 失效等无截图场景）。"""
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
    """原生直连 Telegram 发送面板截图与维护报告。"""
    tg_token = os.environ.get("TG_BOT_TOKEN", "").strip()
    tg_chat_id = os.environ.get("TG_CHAT_ID", "").strip()
    if not tg_token or not tg_chat_id:
        print("[-] 未配置 TG_BOT_TOKEN 或 TG_CHAT_ID，跳过 TG 截图推送。")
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
        # 图片发送失败时降级发送纯文本
        return send_tg_message(caption)
    except Exception as e:
        print(f"[!] Telegram 截图推送异常: {e}")
        return send_tg_message(caption)


def extract_token_from_context(context):
    """从浏览器上下文 Cookie 中提取最新的 __Host-mrtcloud_token。"""
    for c in context.cookies():
        if c.get("name") == COOKIE_NAME and c.get("value"):
            return c["value"]
    return None


def update_github_secret(new_token):
    """把刷新后的新 token 自动写回 GitHub Secret MWS_TOKEN。"""
    pat = (os.environ.get("GH_PAT") or "").strip()
    if not pat:
        return False, "未配置 GH_PAT，跳过自动更新 Secret"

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
            return True, "已通过 gh secret set 自动更新 MWS_TOKEN"
        err = (result.stderr or result.stdout or "").strip()
        return False, f"gh secret set 失败 (exit {result.returncode}): {err}"
    except Exception as e:
        return False, f"更新 Secret 异常: {e}"


def human_move_and_click(page, locator):
    """模拟人类自然轨迹移动鼠标并点击目标元素，降低人机风控拦截率。"""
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


def solve_local_turnstile(page):
    """
    本地无感处理 Cloudflare Turnstile 验证框（无需任何第三方打码平台）。
    结合 Patchright + Xvfb 虚拟显示器，大多数情况下 Turnstile 会自动通过或只需一次真实坐标点击。
    """
    for attempt in range(3):
        clicked = False
        for frame in page.frames:
            if "challenges.cloudflare.com" in frame.url:
                try:
                    # 等待 iframe 加载稳定
                    page.wait_for_timeout(2000)
                    cb = frame.locator("input[type='checkbox'], .cb-lb, #challenge-stage")
                    if cb.count() > 0:
                        print(f"[*] 检测到 Cloudflare 人机验证框 (第 {attempt + 1} 次尝试)，模拟真实点击...")
                        human_move_and_click(page, cb.first)
                        clicked = True
                        page.wait_for_timeout(4500)
                        break
                except Exception as e:
                    print(f"[!] 验证框交互提示: {e}")
        if not clicked:
            break


def collect_via_context(api_context):
    """通过浏览器共享上下文拉取所有 Bot / Site 的剩余时间和运行状态。"""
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


def main():
    original_token = os.environ.get("MWS_TOKEN", "").strip()
    if not original_token:
        print("[✗] 环境变量 MWS_TOKEN 未设置")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    current_token = original_token
    print(f"[*] 正在启动浏览器引擎: {DRIVER_NAME}")

    with sync_playwright() as p:
        browser = None
        try:
            # 在 Linux Xvfb 环境下使用 headless=False（真有头模式）可彻底规避无头指纹检测
            use_headless = False if os.environ.get("DISPLAY") else True
            browser = p.chromium.launch(
                headless=use_headless,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--window-size=1366,900",
                ],
            )
            context = browser.new_context(
                viewport={"width": 1366, "height": 900},
                locale="ja-JP",
            )

            # 注入登录态 Cookie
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

            # 0) 验证 token 有效性
            resp = context.request.get(f"{API}/auth/me", timeout=30000)
            if resp.status == 401:
                title = f"⚠️ <b>MWS Token 已失效</b> ({now_str()})"
                msg = (
                    f"{title}\n\n"
                    f"请重新登录 <a href='{DASH_URL}'>cloud.m-ws.cc/dash</a>，"
                    f"F12 抓取 <code>__Host-mrtcloud_token</code> 并更新到 GitHub Secret <code>MWS_TOKEN</code>。"
                )
                print(msg)
                send_tg_message(msg)
                sys.exit(1)
            if not resp.ok:
                print(f"[✗] 验证 token 异常: HTTP {resp.status}")
                sys.exit(1)

            try:
                who = resp.json().get("username", "?")
            except Exception:
                who = "?"
            print(f"[✓] 登录有效: {who} (运行模式: {'Xvfb 虚拟显示器' if not use_headless else 'Headless'})")

            # 1) 获取维护前状态
            items_before = collect_via_context(context.request)
            if not items_before:
                msg = f"<b>MWS 维护报告</b> ({now_str()})\n\n账号下暂无 Bot / Site，跳过本次执行。"
                print(msg)
                send_tg_message(msg)
                return

            # 2) 打开 Dashboard 真实界面 (/dash)
            print(f"[*] 正在打开控制面板: {DASH_URL}")
            page.goto(DASH_URL, wait_until="networkidle", timeout=60000)
            page.wait_for_timeout(3500)
            solve_local_turnstile(page)
            page.screenshot(path=f"{SCREENSHOT_DIR}/dash_before.png", full_page=True)

            # 2.1) 离线检查与 UI 启动唤醒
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
                    print(f"  ▶️ 发现启动按钮 [{btn.inner_text().strip()}]，模拟点击唤醒...")
                    human_move_and_click(page, btn)
                    page.wait_for_timeout(2000)
                except Exception as e:
                    print(f"  [!] 点击启动按钮提示: {e}")

            # 补充 API 唤醒检查（若状态明确离线则双保险触发 start）
            for kind, oid, name, _, status_before in items_before:
                if oid is not None and is_offline(status_before):
                    start_api = f"/bots/{oid}/start" if kind == "Bot" else f"/sites/{oid}/start"
                    try:
                        s_resp = context.request.post(API + start_api)
                        if s_resp.ok:
                            print(f"  -> [API] 已向离线实例 {kind} [{name}] 发送启动指令")
                    except Exception:
                        pass

            # 2.2) UI 模拟人类点击续期按钮（通过页面 Captcha 验证）
            renew_selector = (
                "button:has-text('Renew'), button:has-text('延長'), button:has-text('续期'), "
                "a:has-text('Renew'), a:has-text('延長'), a:has-text('续期')"
            )
            renew_btns = page.locator(renew_selector)
            r_count = renew_btns.count()
            print(f"[*] Dashboard 页面共检测到 {r_count} 个续期按钮")

            for i in range(r_count):
                btn = renew_btns.nth(i)
                try:
                    if not btn.is_visible():
                        continue
                    label = btn.inner_text().strip().replace("\n", " ")
                    print(f"  👆 模拟人类点击第 {i + 1}/{r_count} 个按钮 [{label}]...")
                    human_move_and_click(page, btn)
                    page.wait_for_timeout(2500)

                    # 处理点击后可能出现的 Turnstile 验证或二次确认弹窗
                    solve_local_turnstile(page)
                    confirm_btn = page.locator(
                        "[role='dialog'] button:has-text('Renew'), "
                        "[role='dialog'] button:has-text('延長'), "
                        "[role='dialog'] button:has-text('Confirm'), "
                        "[role='dialog'] button:has-text('確認'), "
                        "[role='dialog'] button:has-text('确定')"
                    )
                    if confirm_btn.count() > 0 and confirm_btn.first.is_visible():
                        print("  [*] 检测到确认弹窗，等待人机验证就绪后确认...")
                        page.wait_for_timeout(3000)
                        solve_local_turnstile(page)
                        human_move_and_click(page, confirm_btn.first)
                        page.wait_for_timeout(3000)

                except Exception as e:
                    print(f"  [!] 点击第 {i + 1} 个续期按钮异常: {e}")

            # 3) 刷新页面获取最新面板截图
            page.wait_for_timeout(4000)
            page.reload(wait_until="networkidle", timeout=60000)
            page.wait_for_timeout(3000)
            after_pic = f"{SCREENSHOT_DIR}/dash_after.png"
            page.screenshot(path=after_pic, full_page=True)
            print(f"[📸] 已保存最新面板截图: {after_pic}")

            # 检查是否有刷新后的新 token
            latest_cookie_token = extract_token_from_context(context)
            if latest_cookie_token and latest_cookie_token != original_token:
                current_token = latest_cookie_token
                print("[i] 捕获到会话刷新后的新 Token")

            # 4) 二次核验：通过 API 拉取最新剩余时间与运行状态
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

                # 判断是否切实续期完成
                ok = (rem_after is not None) and (rem_after > b_val or rem_after >= 167)
                state_icon = "🔴 离线" if is_offline(status_after) else "🟢 在线"
                if is_offline(status_before) and not is_offline(status_after):
                    state_icon = "🚀 已唤醒在线"

                if ok:
                    line = f"  · ✅ <b>{kind} {name}</b>：{b_val}h → <b>{a_val}h</b> | {state_icon}"
                    lines.append(line)
                    print(f"[✓] {kind} {name}: {b_val}h -> {a_val}h | {state_icon}")
                else:
                    line = f"  · ❌ <b>{kind} {name}</b>：续期未生效（{b_val}h → {a_val}h）| {state_icon}"
                    lines.append(line)
                    print(f"[✗] {kind} {name}: 续期未生效（{b_val}h -> {a_val}h）")
                    failed += 1

            status_word = "全部完成" if failed == 0 else "部分失败"
            title = f"MWS 自动维护报告 ({now_str()}) · {status_word}"
            content = "\n".join(lines)

            # 5) 若捕获到新 token，自动写回 GitHub Secret
            if current_token != original_token:
                ok_sec, msg = update_github_secret(current_token)
                print(f"[i] Token 刷新结果: {msg}")
                if ok_sec:
                    content += "\n\n🔄 <i>检测到会话刷新，MWS_TOKEN 已自动更新</i>"
            else:
                print("[i] 本次未收到新 token，MWS_TOKEN 保持不变")

            # 6) 直连 Telegram 发送截图 + 维护报告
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
