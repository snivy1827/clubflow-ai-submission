# 使用自己的 Google Calendar

本頁介紹提供者自行代管的多人網頁授權。個人安裝、自己的 Hermes 或不想架網站時，請改用 [本機 Google 授權](LOCAL_CALENDAR.md)。本頁不是已上線的公共入口。

## 試玩者

加入提供者的試玩伺服器，在 `#clubflow-chat` 執行 `/try connect_calendar`，開啟僅自己可見的連結。

1. 閱讀資料使用說明，登入自己的 Google，授權日曆清單與活動的唯讀權限。
2. 選擇自己的日曆。網頁會讀取未來七天活動，並以台灣時間顯示。
3. 選擇可以公開的測試活動，按「確認可貼至試玩頻道」。活動須有標題、開始與結束時間、地點；不支援全天活動。
4. 回 Discord 執行 `/try sign source:google`。bot 會再次讀取活動，檢查有無變更，再建立只指定你本人的簽到。
5. 到 `#clubflow-sign` 回覆簽到；重複建立會先回傳自己尚未結束的試玩簽到。
6. `/try finish` 結束自己的試玩簽到；`/try disconnect_calendar` 清除本次日曆連線。

你不需建立 Google Cloud 專案、取得 API key、安裝 bot 或有 Discord 管理員權限。也可不授權 Google，直接使用合成活動示範。

活動變更或取消時，bot 會要求重新確認。網頁選取活動的試玩簽到以活動開始時間為截止；社課的預設提前五天開放、前一天 20:00 截止，由獨立的 [Hermes 日曆模組](../hermes/calendar_api/README.md) 處理，可依 [客製化指南](CUSTOMIZATION.md) 調整該模組設定。

## 資料與權限

應用只向 Google 要求以下兩項權限：

```text
https://www.googleapis.com/auth/calendar.calendarlist.readonly
https://www.googleapis.com/auth/calendar.events.readonly
```

不修改 Google 日曆。每位 Discord 使用者的連線及活動選擇分開保存；不共用提供者的日曆授權。請勿轉傳私人連線網址。

Google access token、瀏覽器工作階段與未發佈活動選擇只保留在 bot 記憶體，最長一小時；程式重啟即清除，不保存 refresh token。Google OAuth Client Secret 屬於提供者自己的部署設定。

你確認的活動標題、日期、時間、地點會隨簽到貼到共用試玩頻道，並存入試玩 bot 的 SQLite 資料庫；其他成員可能看到這些內容。請使用可公開的測試活動。斷開日曆連線不會刪除既有 Discord 公告或 Google 帳戶對此應用的授權；若要撤回 Google 授權，可到 [Google 第三方連線](https://myaccount.google.com/connections) 移除此應用。

## 提供者設定一次

先依 [安裝指南](INSTALL.md) 在專用 Discord 測試伺服器啟動 bot，再準備獨立於正式社團的 Google Cloud 專案及 OAuth 用戶端。

1. 在 Google Cloud 啟用 Google Calendar API，設定 OAuth consent screen 與上述兩項 scope。
2. 建立「Web application」OAuth Client。使用自己管理的固定 HTTPS 網域，將 redirect URI 精確設定為 `https://你的網域/oauth/google/callback`。
3. 在忽略追蹤的 `private/.env` 填寫：

```dotenv
CLUBFLOW_REVIEWER_DEMO=true
GOOGLE_OAUTH_CLIENT_ID=你的WebClientID
GOOGLE_OAUTH_CLIENT_SECRET=你的WebClientSecret
CLUBFLOW_OAUTH_BASE_URL=https://你的網域
CLUBFLOW_OAUTH_PORT=8765
```

4. HTTPS reverse proxy 將這個專用網域轉送到 bot 主機的 `127.0.0.1:8765`，保留原 Host。不要直接開放此本機 HTTP port。關閉 proxy／負載平衡器的 query string、Cookie 與 Authorization 紀錄；bot 本身不啟用網頁 access log。
5. 重新啟動測試 bot。以一般 Discord 成員、自己的 Google 測試帳戶完成授權、選日曆、建簽到、回覆與斷線。

若需要讓固定 HTTPS 入口轉送到獨立的 bot 主機，可使用 [HTTPS gateway](../web-gateway/README.md)。兩端設定同一個隨機共享密鑰後，Python 會要求合法 gateway 的驗證標頭，不接受僅偽造 Host 的直接要求。

這個 Python 網頁服務和 Discord bot 在同一個 process，提供者需持續代管 bot 與 HTTPS 入口。它不會自行部署、建立 OAuth Client 或開通公開授權。只部署靜態頁面無法取代此服務。

Google OAuth 處於 External／Testing 時，須將試玩者加入 test users；這個限制不適合不預先登記的評審。要讓任意外部 Google 帳戶授權，提供者須完成適合該應用的發布與必要驗證，準備自己的隱私權政策、應用資料及網域驗證。正式開放前，請以未列為 test user 的外部帳戶驗收，並查閱 Google 對目前 scopes 的要求。

參考：[Google OAuth Web Server 流程](https://developers.google.com/identity/protocols/oauth2/web-server)、[Calendar scopes](https://developers.google.com/identity/protocols/oauth2/scopes#calendar)。
