#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MWS 自动续期与唤醒脚本
- 优先 API 续期（模拟前端请求头，尝试绕过简单防护）
- UI 回退：正则匹配按钮 + 处理新标签页 + iframe 坐标点击 Turnstile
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

BASE_URL = "https://cloud.m-ws.cc"
DASH_URL = f"{BASE_URL}/dash"
API = f"{BASE_URL}/api"
COOKIE_NAME = "__Host-mrtcloud_token"
SCREENSHOT_DIR = "./screenshots"

def now_str(): return datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")

def clean_and_ensure_dir(path):
    if os.path.exists(path):
        for f in os.listdir(path):
            fp = os.path.join(path, f)
            if os.path.isfile(fp):
                try: os.unlink(fp)
                except: pass
    else: os.makedirs(path)

def send_tg_message(text):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat: return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML"}, timeout=30)
        if r.status_code == 200: print("[✓] TG 文本推送成功"); return True
        print(f"[!] TG 文本失败: {r.status_code}")
    except Exception as e: print(f"[!] TG 文本异常: {e}")
    return False

def send_tg_photo(path, caption=""):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat: return False
    if not os.path.exists(path): return send_tg_message(caption)
    try:
        with open(path, "rb") as f:
            r = requests.post(f"https://api.telegram.org/bot{token}/sendPhoto",
                              data={"chat_id": chat, "caption": caption[:1024], "parse_mode": "HTML"},
                              files={"photo": f}, timeout=30)
        if r.status_code == 200: print(f"[✓] TG 截图成功: {os.path.basename(path)}"); return True
        print(f"[!] TG 截图失败: {r.status_code}")
        return send_tg_message(caption)
    except Exception as e: print(f"[!] TG 截图异常: {e}"); return send_tg_message(caption)

def extract_token(context):
    for c in context.cookies():
        if c.get("name") == COOKIE_NAME and c.get("value"): return c["value"]
    return None

def update_github_secret(new_token):
    pat = (os.environ.get("GH_PAT") or "").strip()
    if not pat: return False, "未配置 GH_PAT"
    env = os.environ.copy(); env["GH_TOKEN"] = pat
    try:
        r = subprocess.run(["gh", "secret", "set", "MWS_TOKEN", "--body", new_token],
                           env=env, capture_output=True, text=True, timeout=30)
        if r.returncode == 0: return True, "Secret 已更新"
        return False, f"gh 失败: {(r.stderr or r.stdout).strip()}"
    except Exception as e: return False, f"更新异常: {e}"

def human_move(page, x, y, steps=None):
    steps = steps or random.randint(10, 18)
    page.mouse.move(x + random.uniform(-50, 50), y + random.uniform(-30, 30), steps=steps)
    page.wait_for_timeout(random.randint(100, 200))
    page.mouse.move(x, y, steps=random.randint(4, 8))
    page.wait_for_timeout(random.randint(80, 180))
    page.mouse.click(x, y)

def click_turnstile_iframe(page, timeout_sec=12):
    """业界共识方案：直接点击 iframe 的 bounding_box (width/9, height/2) 位置"""
    for attempt in range(3):
        frame = next((f for f in page.frames if "challenges.cloudflare.com" in f.url), None)
        if not frame:
            print(f"[✓] Turnstile iframe 未出现 (尝试 {attempt+1}/3)"); return True
        try:
            box = frame.bounding_box()
            if not box: page.wait_for_timeout(1500); continue
            print(f"[*] 坐标点击 Turnstile (第 {attempt+1} 次): ({box['x']+box['width']/9:.0f}, {box['y']+box['height']/2:.0f})")
            human_move(page, box["x"] + box["width"] / 9, box["y"] + box["height"] / 2)
            page.wait_for_timeout(5000)
        except Exception as e:
            print(f"[!] Turnstile 点击异常: {e}"); page.wait_for_timeout(1500)
    # 最后检查 iframe 是否消失
    frame = next((f for f in page.frames if "challenges.cloudflare.com" in f.url), None)
    if not frame: print("[✓] Turnstile 已消失"); return True
    print("[!] Turnstile 多次尝试后仍存在"); return False

def collect_via_context(api_context):
    items = []
    for kind, path, key in [("Bot", "/bots", "bots"), ("Site", "/sites", "sites")]:
        try:
            r = api_context.get(API + path, timeout=30000)
            if not r.ok: items.append((kind, None, f"<HTTP {r.status}>", None, "unknown")); continue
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

def is_offline(st): return st in ["offline", "stopped", "0", "false", "suspended", "exited"]

def try_api_renew(api_context, items_before):
    """使用前端 fetch 风格请求头尝试 API 续期"""
    renewed = set()
    headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Referer": DASH_URL,
        "Accept": "application/json, text/plain, */*",
    }
    for kind, oid, name, _, _ in items_before:
        if oid is None: continue
        ep = f"{API}/bots/{oid}/renew" if kind == "Bot" else f"{API}/sites/{oid}/renew"
        try:
            r = api_context.post(ep, headers=headers, timeout=30000)
            if r.ok: print(f"[✓] API 续期成功: {kind} [{name}]"); renewed.add((kind, oid))
            elif r.status == 403: print(f"[i] API 需验证 (403): {kind} [{name}]，回退 UI")
            else: print(f"[!] API HTTP {r.status}: {kind} [{name}]")
        except Exception as e: print(f"[!] API 异常: {kind} [{name}] - {e}")
    return renewed

def find_renew_elements(page):
    """正则匹配所有可交互元素，兼容自定义组件"""
    pat = re.compile(r"renew|延長|续期|更新|extend", re.I)
    exclude = re.compile(r"restart|再起動|重启|start|起動|启动", re.I)
    candidates = page.locator("button, a, [role='button'], div[onclick], span[onclick]")
    found = []
    for i in range(candidates.count()):
        el = candidates.nth(i)
        try:
            if not el.is_visible(): continue
            txt = (el.inner_text() or "").strip()
            if pat.search(txt) and not exclude.search(txt):
                found.append((el, txt))
        except: continue
    return found

def main():
    token = os.environ.get("MWS_TOKEN", "").strip()
    if not token: print("[✗] MWS_TOKEN 未设置"); sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    current_token = token
    print(f"[*] 引擎: {DRIVER_NAME}")

    with sync_playwright() as p:
        browser = None
        try:
            use_headless = False if os.environ.get("DISPLAY") else True
            browser = p.chromium.launch(headless=use_headless,
                                        args=["--no-sandbox", "--disable-dev-shm-usage", "--window-size=1366,900"])
            ctx = browser.new_context(viewport={"width": 1366, "height": 900}, locale="ja-JP")
            ctx.add_cookies([{"name": COOKIE_NAME, "value": token, "domain": "cloud.m-ws.cc",
                              "path": "/", "secure": True, "httpOnly": True, "sameSite": "Lax"}])
            page = ctx.new_page()

            # 0) Token 验证
            r = ctx.request.get(f"{API}/auth/me", timeout=30000)
            if r.status == 401:
                msg = f"⚠️ <b>Token 失效</b> ({now_str()})\n请更新 Secret MWS_TOKEN"
                send_tg_message(msg); print(msg); sys.exit(1)
            if not r.ok: print(f"[✗] 验证异常: HTTP {r.status}"); sys.exit(1)
            print(f"[✓] 登录有效: {r.json().get('username', '?')}")

            # 1) 维护前状态
            items_before = collect_via_context(ctx.request)
            if not items_before:
                send_tg_message(f"<b>MWS 报告</b> ({now_str()})\n无实例，跳过。"); return

            # 2) API 续期尝试（快速路径）
            api_renewed = try_api_renew(ctx.request, items_before)

            # 3) 打开 Dashboard (commit 模式)
            print(f"[*] 打开 Dashboard (commit): {DASH_URL}")
            try: page.goto(DASH_URL, wait_until="commit", timeout=45000)
            except Exception as e: print(f"[!] 导航异常: {e}")
            page.wait_for_timeout(8000)
            # 初始 Turnstile 处理
            click_turnstile_iframe(page, timeout_sec=10)
            page.wait_for_timeout(2000)
            page.screenshot(path=f"{SCREENSHOT_DIR}/dash_before.png", full_page=True)

            # 3.1) 离线唤醒（API + UI 双保险）
            for kind, oid, name, _, st in items_before:
                if oid is not None and is_offline(st):
                    ep = f"/bots/{oid}/start" if kind == "Bot" else f"/sites/{oid}/start"
                    try:
                        s = ctx.request.post(API + ep)
                        if s.ok: print(f"  -> [API] 已启动 {kind} [{name}]")
                    except: pass

            # 3.2) UI 续期循环
            renew_els = find_renew_elements(page)
            print(f"[*] UI 检测到 {len(renew_els)} 个续期元素")
            for idx, (el, label) in enumerate(renew_els):
                print(f"  👆 [{idx+1}/{len(renew_els)}] {label[:30]}")
                page.screenshot(path=f"{SCREENSHOT_DIR}/before_{idx}.png")
                try:
                    # 判断是否打开新标签页
                    is_new_tab = False
                    try:
                        with ctx.expect_page(timeout=4000) as pinfo:
                            human_move(page, el.bounding_box()["x"] + 10, el.bounding_box()["y"] + 10)
                        new_page = pinfo.value
                        new_page.wait_for_load_state("commit", timeout=15000)
                        new_page.wait_for_timeout(4000)
                        click_turnstile_iframe(new_page, timeout_sec=8)
                        # 新标签页上的确认（如有）
                        confirm = new_page.locator("[role='dialog'] button:has-text('Renew'), button:has-text('確認'), button:has-text('确定')")
                        if confirm.count() > 0 and confirm.first.is_visible():
                            box = confirm.first.bounding_box()
                            if box: human_move(new_page, box["x"] + box["width"]/2, box["y"] + box["height"]/2)
                            new_page.wait_for_timeout(3000)
                        new_page.screenshot(path=f"{SCREENSHOT_DIR}/after_newtab_{idx}.png")
                        new_page.close()
                        is_new_tab = True
                    except Exception:
                        pass  # 不是新标签页，继续当前页逻辑

                    if not is_new_tab:
                        page.wait_for_timeout(2000)
                        click_turnstile_iframe(page, timeout_sec=8)
                        confirm = page.locator("[role='dialog'] button:has-text('Renew'), button:has-text('確認'), button:has-text('确定')")
                        if confirm.count() > 0 and confirm.first.is_visible():
                            box = confirm.first.bounding_box()
                            if box: human_move(page, box["x"] + box["width"]/2, box["y"] + box["height"]/2)
                            page.wait_for_timeout(3000)
                        page.screenshot(path=f"{SCREENSHOT_DIR}/after_{idx}.png")
                except Exception as e:
                    print(f"  [!] 元素 {idx} 处理异常: {e}")

            # 4) 刷新并截图
            page.wait_for_timeout(3000)
            try: page.reload(wait_until="commit", timeout=45000)
            except Exception as e: print(f"[!] 刷新异常: {e}")
            page.wait_for_timeout(6000)
            after_pic = f"{SCREENSHOT_DIR}/dash_after.png"
            page.screenshot(path=after_pic, full_page=True)
            print(f"[📸] 最终截图: {after_pic}")

            # 5) Token 刷新检查
            latest = extract_token(ctx)
            if latest and latest != token:
                current_token = latest
                print("[i] 捕获新 Token")

            # 6) 二次核验
            items_after = collect_via_context(ctx.request)
            after_map = {(k, oid): (rem, st) for k, oid, _, rem, st in items_after if oid is not None}
            lines, failed = [], 0
            for kind, oid, name, rem_b, st_b in items_before:
                if oid is None:
                    lines.append(f"  · ❌ {kind} {name}：列表失败"); failed += 1; continue
                rem_a, st_a = after_map.get((kind, oid), (None, "unknown"))
                b = int(rem_b) if rem_b is not None else 0
                a = int(rem_a) if rem_a is not None else 0
                ok = (rem_a is not None) and (a >= 167 or a > b)
                icon = "🔴 离线" if is_offline(st_a) else "🟢 在线"
                if is_offline(st_b) and not is_offline(st_a): icon = "🚀 已唤醒"
                if ok:
                    lines.append(f"  · ✅ <b>{kind} {name}</b>：{b}h → <b>{a}h</b> | {icon}")
                else:
                    lines.append(f"  · ❌ <b>{kind} {name}</b>：未生效（{b}h → {a}h）| {icon}"); failed += 1

            status = "全部完成" if failed == 0 else "部分失败"
            title = f"MWS 报告 ({now_str()}) · {status}"
            content = "\n".join(lines)

            # 7) Token 回写
            if current_token != token:
                ok, msg = update_github_secret(current_token)
                print(f"[i] {msg}")
                if ok: content += "\n\n🔄 MWS_TOKEN 已自动更新"

            caption = f"<b>{title}</b>\n\n{content}"
            print("\n" + title + "\n" + content.replace("<b>", "").replace("</b>", ""))
            send_tg_photo(after_pic, caption)
            if failed > 0: sys.exit(1)

        finally:
            if browser: browser.close(); print("[*] 浏览器已关闭")

if __name__ == "__main__":
    main()
