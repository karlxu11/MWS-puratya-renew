#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
MWS 自动续期与唤醒脚本 (新标签页监听 + 稳健 Turnstile 版)
"""

import os, sys, re, json, time, random, subprocess, asyncio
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

# ... (clean_and_ensure_dir, send_tg_message, send_tg_photo, extract_token, update_github_secret 保持不变)


# ==================== Turnstile 处理 ====================

async def safe_handle_turnstile(page):
    """更稳健的Turnstile处理：先探测，再执行"""
    if HAS_DEFLARE:
        try:
            present = await Solver.is_challenge_present(page, backend="patchright")
            if not present:
                print("[i] 当前页面未检测到 Turnstile 挑战")
                return False
        except Exception:
            pass
    return await handle_turnstile(page)


async def handle_turnstile(page):
    """双方案：优先外部解算，失败则本地点击"""
    if await handle_turnstile_by_solver(page):
        return True
    return await handle_turnstile_local(page)


async def handle_turnstile_by_solver(page):
    peak_api_key = (os.environ.get("PEAK_API_KEY") or "").strip()
    if not HAS_SOLVER or not peak_api_key:
        return False
    sitekey = None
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


# ==================== 业务逻辑 ====================

def is_offline(st):
    return st in ["offline", "stopped", "0", "false", "suspended", "exited"]


async def collect_via_context(ctx):
    # ... (保持不变)
    pass


async def try_api_renew(ctx, items_before):
    # ... (保持不变)
    pass


async def find_and_click_renew_buttons(page):
    """遍历所有可点击元素，寻找并点击续期按钮（含新标签页监听）"""
    pat = re.compile(r"renew|延長|续期|更新|extend", re.I)
    exclude = re.compile(r"restart|再起動|重启|start|起動|启动", re.I)
    candidates = page.locator("button, a, [role='button'], [role='menuitem']")
    
    for j in range(await candidates.count()):
        btn = candidates.nth(j)
        try:
            if not await btn.is_visible(): continue
            btn_txt = (await btn.inner_text()).strip()
            if pat.search(btn_txt) and not exclude.search(btn_txt):
                print(f"    👆 发现续期按钮 [{btn_txt}]")
                # 关键修改：监听可能打开的新标签页
                try:
                    async with page.context.expect_page(timeout=8000) as new_page_info:
                        await btn.click(force=True)
                    new_page = await new_page_info.value
                    await new_page.wait_for_load_state("commit", timeout=15000)
                    await new_page.wait_for_timeout(3000)
                    print(f"    [*] 新标签页已打开: {new_page.url}")
                    await safe_handle_turnstile(new_page)
                    # 在新页面上查找确认按钮
                    confirm = new_page.locator("button:has-text('Renew'), button:has-text('確認'), button:has-text('确定')")
                    if await confirm.count() > 0:
                        await confirm.first.click(force=True)
                        await new_page.wait_for_timeout(3000)
                    await new_page.close()
                except Exception as e:
                    # 超时可能代表没有新标签页，在当前页面处理
                    print(f"    [i] 未检测到新标签页，在当前页面处理")
                    await page.wait_for_timeout(3000)
                    await safe_handle_turnstile(page)
                return True
        except Exception as e:
            print(f"  [!] 按钮 {j} 处理异常: {e}")
    
    # 如果上述遍历无果，尝试使用已知的续期相关选择器
    fallback_selectors = ["#btnExtend", "#extendDiv .btnOK", ".renewal_List li", "[data-action='grant-renew']"]
    for sel in fallback_selectors:
        try:
            el = page.locator(sel).first
            if await el.count() > 0 and await el.is_visible():
                print(f"    👆 使用回退选择器 [{sel}] 找到续期元素")
                await el.click(force=True)
                await page.wait_for_timeout(3000)
                await safe_handle_turnstile(page)
                return True
        except Exception:
            continue
    
    return False


async def main_async():
    # ... (与上一版相同，仅调用 find_and_click_renew_buttons 的部分不变)
    pass


if __name__ == "__main__":
    asyncio.run(main_async())
