# 🚀 MWS 自动续期与离线唤醒 (Auto-Renew for MWS)

基于 **GitHub Actions** + **Patchright** (内核级反检测) + **Xvfb** (虚拟有头模式) 的 MWS (cloud.m-ws.cc) 自动化续期脚本。

彻底解决 Cloudflare Turnstile 人机验证导致的续期失败问题，支持智能跳过不可续期实例，并通过 Telegram 实时推送图文报告。

## ✨ 核心特性

- **🛡️ 内核级反检测**：使用 `Patchright` 替代常规 Playwright，配合 `Xvfb` 虚拟显示器和人类拟真鼠标轨迹，大幅降低被风控拦截的概率。
- **🧩 双重验证码解算**：
  - 优先使用本地 `Deflare` 穿透 Shadow DOM 进行真实点击（零成本）。
  - 备用 `Peak` 外部打码服务（需配置 API Key）进行无感注入。
- **🔄 API 优先，UI 兜底**：优先尝试直接调用 API 续期，遇到 403 拦截时自动回退到浏览器 UI 模拟点击。
- **🧠 智能状态判断**：准确判断实例续期状态；对于处于 `0h` 且不可续期的特殊实例（如冻结的 Site），自动标记为 `⏭️ 已跳过` 且不计入失败，确保工作流稳定运行。
- **📱 TG 图文通知**：运行结束后自动通过 Telegram Bot 发送完整的维护报告和 Dashboard 截图。
- **🔄 Token 自动更新**：若续期过程中触发了 Session 刷新，自动写回最新的 Cookie 到 GitHub Secrets。

---

## 🛠️ 前置准备工作

在使用本脚本前，你需要准备以下凭据并配置到 GitHub 仓库的 **Secrets** 中。

进入 GitHub 仓库 -> `Settings` -> `Secrets and variables` -> `Actions` -> `New repository secret`。

### 1. 必填 Secrets

| Secret 名称 | 说明 | 获取方式 |
| :--- | :--- | :--- |
| `MWS_TOKEN` | MWS 的登录 Cookie | 登录 MWS Dashboard，按 `F12` 打开开发者工具，在 `Application` -> `Cookies` 中找到 `__Host-mrtcloud_token` 的值。 |
| `GH_PAT` | GitHub 个人访问令牌 | 去 GitHub Settings -> Developer settings -> Personal access tokens 生成，需勾选 `repo` 权限。用于自动回写刷新后的 Token。 |

### 2. 可选 Secrets (强烈建议配置)

| Secret 名称 | 说明 | 获取方式 |
| :--- | :--- | :--- |
| `TG_BOT_TOKEN` | Telegram 机器人 Token | 找 [@BotFather](https://t.me/BotFather) 创建机器人获取。 |
| `TG_CHAT_ID` | 接收通知的 Chat ID | 找 [@userinfobot](https://t.me/userinfobot) 获取你的 ID。 |
| `PEAK_API_KEY` | 外部验证码解算 API | 访问 [peak.fo](https://peak.fo) 注册获取（当本地 Deflare 失效时作为兜底）。 |
| `NODE_LINK` | 代理链接 | 用于解决 GitHub Actions IP 被 Cloudflare 严格风控的问题，支持 `vless://`、`socks5://` 等格式。 |

---

## 📦 部署与运行

1. **Fork 或新建仓库**：将本项目的 `renew.py` 和 `.github/workflows/renew.yml` 放入你的 GitHub 仓库中。
2. **配置 Secrets**：按照上方表格，配置好必需的 Secrets。
3. **手动触发测试**：进入仓库的 `Actions` 选项卡，选择 `🚀 MWS 自动续期与离线唤醒`，点击 `Run workflow` 手动运行一次。
4. **查看结果**：等待约 1 分钟，查看运行日志和 Telegram 报告，确认是否成功。

---

## ⚙️ 运行机制说明

1. **初始化**：脚本启动，注入 `MWS_TOKEN`，验证账号有效性。
2. **状态采集**：通过 API 获取当前所有 Bot 和 Site 的剩余时间和在线状态。
3. **API 续期**：尝试通过 `POST /api/bots/{id}/renew` 进行接口续期。如果返回 403（需要验证），则进入 UI 兜底流程。
4. **UI 交互**：
   - 自动遍历页面上的所有 `Renew` 按钮。
   - 调用 `Deflare` 或 `Peak` 解决 Turnstile 弹窗。
   - 针对离线的实例，自动调用 API 发送启动指令并等待 10 秒。
5. **二次核验**：再次通过 API 获取最新状态。
   - 如果时间 `> 167h` 或 `时间增加`，判定为 ✅ 成功。
   - 如果 Site 为 `0h` 且无法续期，判定为 ⏭️ 已跳过（不报错）。
   - 其他情况判定为 ❌ 失败。
6. **报告推送**：推送图文报告到 TG，并根据失败数量决定 Actions 的最终状态码。

---

## ❓ 常见问题排查 (FAQ)

**Q1：运行日志报错 `E: Package 'libasound2' has no installation candidate`**
A：GitHub Actions 的 Ubuntu 24.04 运行器已将包名更改为 `libasound2t64`。本项目提供的 `renew.yml` 已修复此问题，请确保使用最新版的配置文件。

**Q2：Site 一直显示 `0h → 0h`，状态为“已跳过”？**
A：这通常不是脚本问题。MWS 免费版对 Site 实例存在限制，如果实例处于冻结、资源不足或启动失败状态，剩余时间会停留在 0h。脚本会自动识别并跳过，不会导致工作流红标。

**Q3：API 续期一直返回 403，但 UI 又找不到按钮怎么办？**
A：请检查 `MWS_TOKEN` 是否已过期。如果过期，脚本会通过 `GH_PAT` 尝试拉取最新 Token。如果 Token 彻底失效，你需要手动更新 `MWS_TOKEN` Secret。此外，建议配置 `NODE_LINK` 代理，避免 Actions 出口 IP 被完全封锁。

**Q4：如何修改自动运行时间？**
A：打开 `renew.yml`，找到 `cron: '0 1 * * 1,3,5'` 这一行。当前设定为每周一、三、五的北京时间早上 9:00 运行。你可以根据 [Crontab 表达式](https://crontab.guru/) 自行修改。

---

## ⚠️ 免责声明

本项目仅供学习 Python 自动化测试与 GitHub Actions 使用，请勿用于违反 MWS 服务条款的滥用行为。因使用本脚本导致的账号被风控、封禁等后果，由使用者自行承担。
