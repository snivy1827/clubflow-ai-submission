# HTTPS 日曆授權入口（提供者）

這個 Cloudflare Worker ESM 為 Python bot 的 Calendar 授權服務提供固定 HTTPS 入口。試玩者只需從 Discord 開啟私人連結，不需要部署本資料夾。

將 `worker/index.js` 部署到自己的 Worker ESM 代管平台，保留站台的登入／存取控制。先用私人權限驗證，再按實際試玩對象設定分享；私人入口無法直接提供給未授權的評審。

## 設定

| Worker 環境欄位 | 內容 |
|---|---|
| `UPSTREAM_BASE` | 自己的 Python Calendar 服務所對應的 HTTPS tunnel origin，不能包含路徑、查詢或帳密 |
| `UPSTREAM_GATEWAY_SECRET` | 至少 32 字元的隨機共享密鑰，設為 secret |
| `SUPPORT_EMAIL` | 由提供者同意對外顯示的支援信箱，可省略 |

在 bot 的 `private/.env` 設定：

```dotenv
CLUBFLOW_OAUTH_BASE_URL=https://你的固定入口網域
CLUBFLOW_OAUTH_GATEWAY_SECRET=與Worker相同的共享密鑰
```

Google Web OAuth Client 的 redirect URI 仍是固定入口的 `/oauth/google/callback`。完整 Google 設定見 [Calendar 授權指南](../docs/GOOGLE_CALENDAR.md)。

Worker 只轉送限定的授權路徑及自己的 `__Host-clubflow` 工作階段 cookie；不轉送代管平台的登入 cookie 或 Authorization header。Python 服務驗證共享密鑰、固定網域、OAuth state、瀏覽器工作階段與表單 CSRF。Google access token 留在 Python process 的記憶體中。

若 tunnel 網址改變，只需更新 Worker 的 `UPSTREAM_BASE` 並依代管平台要求重新部署，不必改 Google redirect URI。固定入口仍依賴 bot 主機及 tunnel 在線；本機電腦關機就無法授權或建立簽到。交付前要實際驗證 HTTPS、Google 授權、Discord 操作及服務在線狀態。

## 程式檢查

需要支援 Web Fetch API 的 Node.js 22 或以上：

```powershell
node web-gateway/scripts/test-gateway.mjs
```

此指令使用合成 upstream，不連 Google、Discord 或真實 tunnel。
