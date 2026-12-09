#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os, sys, re, json, time, random, subprocess, asyncio, traceback
from datetime import datetime
import requests

print(f"[*] 脚本已启动，当前时间: {datetime.now()}")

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
                try: os.unlink(fp)
                except: pass
    else: os.makedirs(path)

def send_tg_message(text):
    token, chat = os.environ.get("TG_BOT_TOKEN", "").strip(), os.environ.get("TG_CHAT_ID", "").strip()
    if not token or not chat: return False
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": chat, "text": text, "parse_mode": "HTML"}, timeout=30)
        if r.status_code == 200: return True
    except Exception: pass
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
    except Exception: return send_tg_message(caption)

def extract_token(cookies):
    for c in cookies:
        if c.get("name") == COOKIE_NAME and c.get("value"): return c["value"]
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
    except Exception as e: return False, f"更新异常: {e}"

# ==================== Turnstile ====================
async def safe_handle_turnstile(page):
    if HAS_DEFLARE:
        try:
            present = await Solver.is_challenge_present(page, backend="patchright")
            if not present: return False
        except Exception: pass
    return await handle_turnstile(page)

async def handle_turnstile(page):
    if await handle_turnstile_by_solver(page): return True
    return await handle_turnstile_local(page)

async def handle_turnstile_by_solver(page):
    peak_api_key = (os.environ.get("PEAK_API_KEY") or "").strip()
    if not HAS_SOLVER or not peak_api_key: return False
    sitekey = None
    try:
        el = page.locator("[data-sitekey]").first
        if await el.count() > 0: sitekey = await el.get_attribute("data-sitekey")
    except Exception: pass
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
        token = await asyncio.to_thread(
            solve_turnstile_sync, page, api_key=peak_api_key,
            sitekey=sitekey, proxy=os.environ.get("NODE_LINK"), timeout=120.0
        )
        if token:
            print("[✓] Peak Token 注入成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e: print(f"[!] Peak 解算异常: {e}")
    return False

async def handle_turnstile_local(page):
    if not HAS_DEFLARE: return False
    try:
        print("[*] deflare 本地尝试绕过 Turnstile...")
        success = await Solver.expectAndBypass(page, backend="patchright", wait_seconds=5, max_attempts=6)
        if success:
            print("[✓] deflare 本地绕过成功")
            await page.wait_for_timeout(3000)
            return True
    except Exception as e: print(f"[!] deflare 异常: {e}")
    return False

# ==================== 业务逻辑 ====================
def is_offline(st): return st in ["offline", "stopped", "0", "false", "suspended", "exited"]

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
            elif r.status == 403: print(f"[i] API 需验证 (403): {kind} [{name}]")
        except Exception as e: print(f"[!] API 异常: {kind} [{name}] - {e}")
    return renewed

async def find_and_click_renew_buttons(page):
    """先切换标签页，再遍历续期按钮"""
    pat = re.compile(r"renew|延長|续期|更新|extend", re.I)
    exclude = re.compile(r"restart|再起動|重启|start|起動|启动", re.I)

    # 切换侧边栏标签
    tabs = page.locator("nav a, aside a, [role='tab'], [role='menuitem']")
    for t in range(await tabs.count()):
        tab = tabs.nth(t)
        try:
            if not await tab.is_visible(): continue
            tab_txt = (await tab.inner_text()).strip().lower()
            if any(k in tab_txt for k in ["web", "site", "minecraft"]):
                print(f"    -> 切换到标签页: [{tab_txt}]")
                await tab.click()
                await page.wait_for_timeout(3000)
        except Exception: continue

    # 遍历续期按钮
    candidates = page.locator("button, a, [role='button'], [role='menuitem']")
    for j in range(await candidates.count()):
        btn = candidates.nth(j)
        try:
            if not await btn.is_visible(): continue
            btn_txt = (await btn.inner_text()).strip()
            if pat.search(btn_txt) and not exclude.search(btn_txt):
                print(f"    👆 发现续期按钮 [{btn_txt}]")
                try:
                    async with page.context.expect_page(timeout=6000) as new_page_info:
                        await btn.click(force=True)
                    new_page = await new_page_info.value
                    await new_page.wait_for_load_state("commit", timeout=15000)
                    await new_page.wait_for_timeout(3000)
                    print(f"    [*] 新标签页: {new_page.url}")
                    await safe_handle_turnstile(new_page)
                    confirm = new_page.locator("button:has-text('Renew'), button:has-text('確認'), button:has-text('确定')")
                    if await confirm.count() > 0:
                        await confirm.first.click(force=True)
                        await new_page.wait_for_timeout(3000)
                    await new_page.close()
                except Exception:
                    print(f"    [i] 在当前页面处理")
                    await page.wait_for_timeout(3000)
                    await safe_handle_turnstile(page)
                return True
        except Exception as e: print(f"  [!] 按钮 {j} 处理异常: {e}")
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
            print("[*] 正在启动浏览器...")
            if os.environ.get("DISPLAY"):
                browser = await p.chromium.launch_persistent_context(
                    user_data_dir=PROFILE_DIR, headless=False, no_viewport=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
                )
                ctx = browser
            else:
                browser = await p.chromium.launch(
                    headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                ctx = await browser.new_context(viewport={"width": 1366, "height": 900}, locale="ja-JP")

            print("[*] 注入 Cookie 并验证...")
            await ctx.add_cookies([{
                "name": COOKIE_NAME, "value": mws_token, "domain": "cloud.m-ws.cc",
                "path": "/", "secure": True, "httpOnly": True, "sameSite": "Lax"
            }])

            page = ctx.pages[0] if ctx.pages else await ctx.new_page()

            r = await ctx.request.get(f"{API}/auth/me", timeout=30000)
            if r.status == 401:
                print("⚠️ Token 失效，请更新 Secret")
                sys.exit(1)
            print(f"[✓] 登录有效: {(await r.json()).get('username', '?')}")

            items_before = await collect_via_context(ctx)
            if not items_before:
                print("无实例，跳过。")
                return

            api_renewed = await try_api_renew(ctx, items_before)

            if len(api_renewed) < len([i for i in items_before if i[1] is not None]):
                print(f"[*] 打开 Dashboard: {DASH_URL}")
                try: await page.goto(DASH_URL, wait_until="commit", timeout=45000)
                except Exception as e: print(f"[!] 导航异常: {e}")
                await page.wait_for_timeout(6000)
                await page.screenshot(path=f"{SCREENSHOT_DIR}/dash_before.png", full_page=True)

                await safe_handle_turnstile(page)

                for kind, oid, name, _, st in items_before:
                    if oid is not None and is_offline(st):
                        ep = f"/bots/{oid}/start" if kind == "Bot" else f"/sites/{oid}/start"
                        try:
                            s = await ctx.request.post(API + ep)
                            if s.ok: print(f"  -> [API] 已启动 {kind} [{name}]")
                        except: pass
                        await page.wait_for_timeout(3000)

                await find_and_click_renew_buttons(page)

                await page.wait_for_timeout(4000)
                try: await page.reload(wait_until="commit", timeout=45000)
                except: pass
                await page.wait_for_timeout(6000)
                after_pic = f"{SCREENSHOT_DIR}/dash_after.png"
                await page.screenshot(path=after_pic, full_page=True)

            latest = extract_token(await ctx.cookies())
            if latest and latest != mws_token:
                mws_token = latest
                print("[i] 捕获新 Token")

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
            if os.path.exists(f"{SCREENSHOT_DIR}/dash_after.png"):
                send_tg_photo(f"{SCREENSHOT_DIR}/dash_after.png", caption)
            else:
                send_tg_message(caption)

            if failed > 0: sys.exit(1)

        except Exception as global_e:
            print(f"[✗] 发生全局异常: {global_e}")
            traceback.print_exc()
        finally:
            if browser:
                await browser.close()
                print("[*] 浏览器已释放")

if __name__ == "__main__":
    try:
        asyncio.run(main_async())
    except Exception as e:
        print(f"[✗] 启动失败: {e}")
        traceback.print_exc()
        sys.exit(1)
