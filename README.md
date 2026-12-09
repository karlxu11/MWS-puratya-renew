# MWS 自动续期（puratya-renew）

[cloud.m-ws.cc](https://cloud.m-ws.cc)（MWS）的 Bot / 网站有 **7 天倒计时**，到期会自动停止。点一下 `Renew` 按钮就能把倒计时重置回 7 天。

这个项目帮你**每周一、三、五自动点续期**，让你挂在上面的 Bot / 网站永不停止。

> ⚠️ **2026-12 平台更新**：续期接口已强制 Cloudflare Turnstile 人机验证。  
> 纯 API 请求会返回 `403 captcha_required`（「延長には画面での確認が必要です」）。  
> 本脚本通过打码平台（2captcha / CapMonster / CapSolver）自动解验证码后完成续期。

## 原理

前端续期流程（从官网 JS 反编译）：

1. `GET /api/auth/me` → 拿到 `turnstile_site_key`
2. 用 sitekey + `action=renew` 解 Cloudflare Turnstile
3. `POST /api/bots/{id}/renew` 或 `/api/sites/{id}/renew`，body：
   ```json
   {"turnstile_token": "<cf-turnstile-response>"}
   ```

脚本每周一、三、五定时跑一次，对账号下所有 Bot / 网站逐个解 Turnstile + 续期，然后通过 **notify-gateway**（[2Bdou/notify-gateway](https://github.com/2Bdou/notify-gateway)）统一上报结果。

## 用法

### 1. Fork 本仓库

### 2. 填 Secrets

仓库 → **Settings** → **Secrets and variables** → **Actions** → **New repository secret**：

| Name | 值 | 必填 |
|------|----|------|
| `MWS_TOKEN` | 登录 token（下面教你怎么拿） | ✅ |
| `CAPTCHA_API_KEY` | 打码平台 API Key | ✅ |
| `CAPTCHA_PROVIDER` | `2captcha` / `capmonster` / `capsolver`（默认 `2captcha`） | 可选 |
| `NOTIFY_URL` | 通知网关地址 | 可选 |
| `NOTIFY_TOKEN` | 通知网关 token | 可选 |
| `GH_PAT` | 有 secrets 写权限的 PAT（用于自动刷新 MWS_TOKEN） | 可选 |

### 3. 打码平台怎么选

任选其一注册并充值（Turnstile 约 $0.001–0.003 / 次）：

- [2captcha](https://2captcha.com/) — 默认，任务类型 `TurnstileTaskProxyless`
- [CapMonster Cloud](https://capmonster.cloud/) — 设 `CAPTCHA_PROVIDER=capmonster`
- [CapSolver](https://www.capsolver.com/) — 设 `CAPTCHA_PROVIDER=capsolver`

每个 Bot/Site 续期消耗 **1 次** Turnstile 解题。

### 4. 怎么拿 MWS_TOKEN

1. 浏览器登录 [cloud.m-ws.cc](https://cloud.m-ws.cc)
2. 按 `F12` → **Network（网络）**
3. 刷新页面或点一次 Renew
4. 点任意 `bots` / `auth/me` 请求
5. 在 **Request Headers** 找到 `cookie:`，复制 `__Host-mrtcloud_token=` **后面那一长串**（`eyJ...` 开头）
6. 粘贴进 GitHub Secret `MWS_TOKEN`

### 5. 手动跑一次验证

仓库 → **Actions** → **MWS Renew** → **Run workflow**。看到绿色 ✅ 即成功。

## 改运行时间

默认每周一、三、五**北京时间 09:00**。改 `.github/workflows/renew.yml` 里的 `cron`（GitHub 用 UTC，北京时间减 8 小时）：

```
'0 1 * * 1,3,5'   # UTC 01:00 = 北京时间 09:00，周一三五
```

## 常见错误

| 现象 | 原因 | 处理 |
|------|------|------|
| `HTTP 403 captcha_required` | 未带 / 错误的 turnstile_token | 检查 CAPTCHA_API_KEY、余额、PROVIDER |
| `Turnstile 求解失败` | 打码 Key 无效或余额不足 | 登录打码平台查余额 |
| `token 已失效` | JWT 过期（约 26 天） | 重新抓 MWS_TOKEN |
| `通知上报失败: unknown url type` | NOTIFY_URL 为空 | 不配通知可忽略，或填正确 URL |

## 免责声明

本项目仅供个人使用，用于续期你自己的账号资源。请遵守 MWS 平台的服务条款，不要用于批量注册或薅羊毛。打码费用由你自行承担。
