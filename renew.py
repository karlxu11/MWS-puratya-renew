#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MWS 自动续期与唤醒脚本 (全异步 Turnstile 双方案穿透版)
- 修复 deflare 异步调用问题
- 增强多 Tab 遍历，解决只找到一个按钮的问题
- 完善 Turnstile sitekey 自动嗅探与外部解算
"""

import os
import sys
import re
import json
import time
import random
import subprocess
import asyncio
from datetime import datetime
import requests

try:
    from patchright.async_api import async_playwright
    DRIVER_NAME = "Patchright (Async)"
except ImportError:
    from playwright.async_api import async_playwright
    DRIVER_NAME = "Playwright (Async)"

try:
    from patchright_turnstile import solve_turnstile_sync
    HAS_SOLVER = True
except ImportError:
    HAS_SOLVER = False

try:
    from deflare import Solver
    HAS_DEFLARE = True
except ImportError:
    HAS_DEFLARE = False

BASE_URL = "https://cloud.m-ws.cc"
DASH_URL = f"{BASE_URL}/dash"
API = f"{BASE_URL}/api"
COOKIE_NAME = "__Host-mrtcloud_token"
SCREENSHOT_DIR = "./screenshots"
PROFILE_DIR = "./mws_profile"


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
    if not token or not chat: return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML"}, timeout=30)
        if r.status_code == 200: return True
    except Exception:
        pass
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
        if r.status_code == 200: return True
        return send_tg_message(caption)
    except Exception:
        return send_tg_message(caption)


def extract_token(cookies):
    for c in cookies:
        if c.get("name") == COOKIE_NAME and c.get("value"):
            return c["value"]
    return None


def update_github_secret(new_token):
    pat = (os.environ.get("GH_PAT") or "").strip()
    if not pat: return False, "未配置 GH_PAT"
    env = os.environ.copy()
    env["GH_TOKEN"] = pat
    try:
        r = subprocess.run(["gh", "secret", "set", "MWS_TOKEN", "--body", new_token],
                           env=env, capture_output=True, text=True, timeout=30)
        if r.returncode == 0: return True, "Secret 已更新"
        return False, f"gh 失败: {(r.stderr or r.stdout).strip()}"
    except Exception as e:
        return False, f"更新异常: {e}"


# ==================== Turnstile 处理 ====================

async def handle_turnstile_by_solver(page):
    peak_api_key = (os.environ.get("PEAK_API_KEY") or "").strip()
    if not HAS_SOLVER or not peak_api_key:
        return False

    sitekey = None
    # 嗅探 sitekey
    try:
        el = page.locator("[data-sitekey]").first
        if await el.count() > 0:
            sitekey = await el.get_attribute("data-sitekey")
    except Exception:
        pass
    if not sitekey:
        for frame in page.frames:
            if "challenges.cloudflare.com" in frame.url:
                m = re.search(r"sitekey=([^&]+)", frame.url)
                if m: sitekey = m.group(1)
                break

    if not sitekey:
        print("[!] 未检测到 Turnstile 或无法获取 sitekey")
        return False

    try:
        print(f"[*] 发现 sitekey={sitekey}，调用 Peak 解算...")
        # 注意：solve_turnstile_sync 是同步函数，放入线程池避免阻塞事件循环
        token = await asyncio.to_thread(
            solve_turnstile_sync, page, api_key=peak_api_key,
            sitekey=sitekey, proxy=os.environ.get("NODE_LINK"), timeout=120.0
        )
        if token:
            print("[✓] Peak Token 注入成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] Peak 解算异常: {e}")
    return False


async def handle_turnstile_local(page):
    if not HAS_DEFLARE: return False
    try:
        print("[*] deflare 本地尝试绕过 Turnstile...")
        success = await Solver.expectAndBypass(
            page, backend="patchright", wait_seconds=5, max_attempts=6
        )
        if success:
            print("[✓] deflare 本地绕过成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e:
        print(f"[!] deflare 异常: {e}")
    return False


async def handle_turnstile(page):
    if await handle_turnstile_by_solver(page):
        return True
    return await handle_turnstile_local(page)


# ==================== 业务逻辑 ====================

def is_offline(st):
    return st in ["offline", "stopped", "0", "false", "suspended", "exited"]


async def collect_via_context(ctx):
    items = []
    for kind, path, key in [("Bot", "/bots", "bots"), ("Site", "/sites", "sites")]:
        try:
            r = await ctx.request.get(API + path, timeout=30000)
            if not r.ok:
                items.append((kind, None, f"<HTTP {r.status}>", None, "unknown"))
                continue
            data = await r.json()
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


async def try_api_renew(ctx, items_before):
    headers = {"X-Requested-With": "XMLHttpRequest", "Referer": DASH_URL}
    renewed = set()
    for kind, oid, name, _, _ in items_before:
        if oid is None: continue
        ep = f"{API}/bots/{oid}/renew" if kind == "Bot" else f"{API}/sites/{oid}/renew"
        try:
            r = await ctx.request.post(ep, headers=headers, timeout=30000)
            if r.ok:
                print(f"[✓] API 续期成功: {kind} [{name}]")
                renewed.add((kind, oid))
            elif r.status == 403:
                print(f"[i] API 需验证 (403): {kind} [{name}]")
        except Exception as e:
            print(f"[!] API 异常: {kind} [{name}] - {e}")
    return renewed


async def find_and_click_renew_buttons(page):
    """遍历所有左侧菜单，寻找并点击续期按钮"""
    # 1. 尝试点击左侧菜单 (Bots, Web, 等)
    menus = page.locator("nav a, aside a, [role='menuitem']")
    menu_count = await menus.count()
    print(f"[*] 发现 {menu_count} 个左侧菜单项，准备遍历...")
    
    for i in range(menu_count):
        try:
            menu = menus.nth(i)
            if not await menu.is_visible(): continue
            txt = (await menu.inner_text()).strip().lower()
            
            # 如果进入了对应的 Tab，寻找续期按钮
            # 可以在这里加个判断，只点击 Bots/Web/Site 相关的菜单
            if any(k in txt for k in ["bot", "web", "site", "minecraft"]):
                print(f"  -> 切换到菜单: [{txt}]")
                await menu.click()
                await page.wait_for_timeout(3000)
                
                # 查找当前页面的续期按钮
                pat = re.compile(r"renew|延長|续期|更新|extend", re.I)
                exclude = re.compile(r"restart|再起動|重启|start|起動|启动", re.I)
                candidates = page.locator("button, a, [role='button']")
                
                for j in range(await candidates.count()):
                    btn = candidates.nth(j)
                    if not await btn.is_visible(): continue
                    btn_txt = (await btn.inner_text()).strip()
                    
                    if pat.search(btn_txt) and not exclude.search(btn_txt):
                        # 获取上下文，方便排查
                        ctx_txt = ""
                        try:
                            ctx_txt = (await btn.locator("xpath=../..").inner_text()).replace("\n", " ")[:50]
                        except: pass
                        
                        print(f"    👆 发现续期按钮 [{btn_txt}]，上下文: {ctx_txt}")
                        await btn.click(force=True)
                        await page.wait_for_timeout(3000)
                        await handle_turnstile(page)
                        return True # 找到一个点击后，退回到主流程刷新，避免状态混乱
        except Exception as e:
            print(f"  [!] 菜单 {i} 处理异常: {e}")
    
    return False


async def main_async():
    mws_token = os.environ.get("MWS_TOKEN", "").strip()
    if not mws_token:
        print("[✗] MWS_TOKEN 未设置")
        sys.exit(1)

    clean_and_ensure_dir(SCREENSHOT_DIR)
    print(f"[*] 引擎: {DRIVER_NAME}")

    async with async_playwright() as p:
        browser = None
        try:
            # 使用持久化上下文，保留 Cloudflare clearance cookie
            if os.environ.get("DISPLAY"):
                browser = await p.chromium.launch_persistent_context(
                    user_data_dir=PROFILE_DIR,
                    headless=False,
                    no_viewport=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
                )
                ctx = browser
            else:
                browser = await p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                ctx = await browser.new_context(viewport={"width": 1366, "height": 900}, locale="ja-JP")

            await ctx.add_cookies([{
                "name": COOKIE_NAME, "value": mws_token, "domain": "cloud.m-ws.cc",
                "path": "/", "secure": True, "httpOnly": True, "sameSite": "Lax"
            }])

            page = ctx.pages[0] if ctx.pages else await ctx.new_page()

            # 0) 验证
            r = await ctx.request.get(f"{API}/auth/me", timeout=30000)
            if r.status == 401:
                print("⚠️ Token 失效，请更新 Secret")
                sys.exit(1)
            print(f"[✓] 登录有效: {(await r.json()).get('username', '?')}")

            # 1) 维护前状态
            items_before = await collect_via_context(ctx)
            if not items_before:
                print("无实例，跳过。")
                return

            # 2) 尝试 API
            api_renewed = await try_api_renew(ctx, items_before)

            # 3) UI 兜底（仅当 API 失败且有实例未续期时）
            if len(api_renewed) < len([i for i in items_before if i[1] is not None]):
                print(f"[*] 打开 Dashboard: {DASH_URL}")
                try:
                    await page.goto(DASH_URL, wait_until="commit", timeout=45000)
                except Exception as e:
                    print(f"[!] 导航异常: {e}")
                await page.wait_for_timeout(6000)
                await page.screenshot(path=f"{SCREENSHOT_DIR}/dash_before.png", full_page=True)

                # 先处理一次可能出现的全局 Turnstile
                await handle_turnstile(page)

                # 离线唤醒
                for kind, oid, name, _, st in items_before:
                    if oid is not None and is_offline(st):
                        ep = f"/bots/{oid}/start" if kind == "Bot" else f"/sites/{oid}/start"
                        try:
                            s = await ctx.request.post(API + ep)
                            if s.ok: print(f"  -> [API] 已启动 {kind} [{name}]")
                        except: pass
                        await page.wait_for_timeout(3000)

                # 寻找并点击续期按钮
                await find_and_click_renew_buttons(page)

                # 4) 刷新截图
                await page.wait_for_timeout(4000)
                try: await page.reload(wait_until="commit", timeout=45000)
                except: pass
                await page.wait_for_timeout(6000)
                after_pic = f"{SCREENSHOT_DIR}/dash_after.png"
                await page.screenshot(path=after_pic, full_page=True)

            # 5) Token 检查
            latest = extract_token(await ctx.cookies())
            if latest and latest != mws_token:
                mws_token = latest
                print("[i] 捕获新 Token")

            # 6) 复核
            items_after = await collect_via_context(ctx)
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
                if is_offline(st_b) and not is_offline(st_a): icon = "🚀 已唤醒"
                if ok:
                    lines.append(f"  · ✅ <b>{kind} {name}</b>：{b}h → <b>{a}h</b> | {icon}")
                else:
                    lines.append(f"  · ❌ <b>{kind} {name}</b>：未生效（{b}h → {a}h）| {icon}")
                    failed += 1

            status = "全部完成" if failed == 0 else "部分失败"
            title = f"MWS 报告 ({now_str()}) · {status}"
            content = "\n".join(lines)

            if mws_token != os.environ.get("MWS_TOKEN"):
                ok, msg = update_github_secret(mws_token)
                if ok: content += "\n\n🔄 Secret 已自动更新"

            caption = f"<b>{title}</b>\n\n{content}"
            print("\n" + title + "\n" + content.replace("<b>", "").replace("</b>", ""))
            send_tg_photo(f"{SCREENSHOT_DIR}/dash_after.png", caption)

            if failed > 0: sys.exit(1)

        finally:
            if browser:
                await browser.close()
                print("[*] 浏览器已释放")

if __name__ == "__main__":
    asyncio.run(main_async())
