# MWS 自动续期与离线唤醒（puratya-renew）

[cloud.m-ws.cc](https://cloud.m-ws.cc/dash)（MWS）的 Bot / 网站有 **7 天倒计时**，到期会自动停止。

## 核心技术方案（无通知网关 · 无打码平台）

1. **舍弃外部通知网关，原生直连 Telegram**：脚本内置 Telegram Bot API 推送模块，每次执行完成后直接将**最新控制面板截图 + 续期明细报告**发送到您的 Telegram。
2. **本地内核级反检测过验证（不走任何第三方打码平台）**：
   - MWS 面板已限制纯后端接口续期（返回 `403 captcha_required`），要求必须在画面中完成验证。
   - 本项目采用 **Patchright**（Chromium 底层源码级去特征驱动）搭配 **Xvfb 虚拟有头显示器**与**人类拟真鼠标轨迹移动**，直接在本地模拟真实用户点击 `https://cloud.m-ws.cc/dash` 上的续期按钮（兼容 `Renew` / `延長` / `续期`），让 Cloudflare Turnstile 人机校验无感自动通过。
3. **离线实例自动唤醒**：自动识别 `offline` / `stopped` 实例并点击启动，续期后通过接口二次核验时间是否重置回 `168h`（7 天）。
4. **自动刷新 Token 与清理日志**：自动捕获新 Cookie 写回 `MWS_TOKEN`（需配置 `GH_PAT`），并自动清理多余的 Actions 历史运行记录。

## 配置步骤

### 1. Fork 本仓库

点击右上角 **Fork** 复制到您的账号下。

### 2. 配置 GitHub Secrets

进入仓库 → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**，添加以下变量：

| Secret 名称 | 说明与获取方式 | 是否必填 |
| :--- | :--- | :---: |
| **`MWS_TOKEN`** | 登录 [cloud.m-ws.cc/dash](https://cloud.m-ws.cc/dash)，按 `F12` → `Application` → `Cookies`，复制 `__Host-mrtcloud_token` 的完整值（`eyJ...` 开头）。 | ✅ 必填 |
| **`TG_BOT_TOKEN`** | 向 Telegram `@BotFather` 申请机器人获得的 API Token。 | ✅ 必填 |
| **`TG_CHAT_ID`** | 接收图文报告的 Telegram 账号 ID（可通过 `@userinfobot` 获取）。 | ✅ 必填 |
| **`GH_PAT`** | 具有仓库 `Secrets: Write` 权限的 Personal Access Token，用于自动更新续期后的新 Token。 | 可选 |

### 3. 手动运行测试

进入仓库 **Actions** → 左侧 **🚀 MWS 自动续期与离线唤醒** → 点击 **Run workflow**。
运行完成后，您的 Telegram 会收到面板最新截图，且日志显示 `✅ Bot xxx：xxh → 168h | 🟢 在线` 即表示成功。

## 免责声明

本项目仅供个人学习与自动化运维使用，请遵守 MWS 平台服务条款。
