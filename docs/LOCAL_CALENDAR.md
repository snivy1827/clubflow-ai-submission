# 不架網站，讀取自己的 Google 日曆

適合自行安裝 ClubFlow，或讓自己的 Hermes 讀取日曆。使用自己的 Google Cloud 專案與 Desktop OAuth client，不需要公開網站、HTTPS 通道或作品提供者的 Google 授權。

首次登入需要在瀏覽器同意授權；之後 `read` 直接使用 Calendar API，需要時嘗試更新 access token，不開啟瀏覽器。授權撤回、失效或測試階段 token 到期時，需本人重新登入，程式不會自行重新授權。

## 1. 準備自己的 Google 授權

先依 [安裝指南](INSTALL.md) 建立 Python 環境並安裝 `requirements.txt`，接著：

1. 在 [Google Cloud Console](https://console.cloud.google.com/) 選擇自己的專案，啟用 **Google Calendar API**。
2. 開啟 Google Auth platform，設定應用名稱、自己的支援與聯絡信箱。個人 Google 帳戶使用 External／外部對象，先維持 Testing／測試中，將自己加入 Test users／測試使用者。
3. 在 Data Access／資料存取設定兩個唯讀 scope：

   ```text
   https://www.googleapis.com/auth/calendar.calendarlist.readonly
   https://www.googleapis.com/auth/calendar.events.readonly
   ```

4. 在 Clients／用戶端建立 **Desktop app／電腦版應用程式** OAuth client，下載 JSON。不要使用 Web application JSON。
5. 在 repo 建立 `private/`，將下載檔存為 `private/google-desktop-client.json`。

首次授權指令：

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/local_auth.py login
```

在開啟的系統瀏覽器登入自己的帳戶，核對應用與兩項唯讀權限。成功後終端只顯示成功狀態，授權保存於 `private/google-calendar-token.json`。這個本機檔案包含 refresh token，屬私人憑證，未加密；只放在自己有權存取的目錄，不上傳、不錄入影片、不放共享資料夾。

回呼只監聽 `127.0.0.1` 的臨時連接埠，預設等待十分鐘。請保持終端程式執行，直到它顯示 `local_credentials_saved=true`；只在 Google 按下同意，尚不代表本機已保存憑證。請在同一台有瀏覽器的電腦執行。遠端或無桌面主機不適用這段登入方式，不要為此開放連接埠。

若需要較長時間處理登入或雙重驗證，可使用 `login --timeout-seconds 1200`，允許範圍為 30–1800 秒。若程式已逾時退出，請重新執行 `login` 並使用新開的授權頁；重新整理舊回呼網址不能完成新的授權。

## 2. 填寫日曆與班別

```powershell
Copy-Item hermes/calendar_api/config.example.json private/calendar-config.json
```

在自己的文字編輯器修改 `private/calendar-config.json`：

- `calendar_id`：在 Google Calendar「設定 → 指定日曆 → 整合日曆」複製實際 ID。ID 可能與電子郵件相同；請填實際值，不填 `primary`。
- `groups`：活動標題結尾對應的班別，例如 `甲班`。
- `default_location`、`location_aliases`：自己的教室與地點對應。
- 日曆時區使用 `Asia/Taipei`，授權帳戶須能讀取完整活動。

先建立自己的測試日曆及一個未來三天內的測試活動：

```text
標題：[TEST] 基礎社課 @甲班
時間：未來第三天 19:00–20:00（Asia/Taipei，非全天）
地點：示範教室0516
```

設定檔使用這個測試日曆 ID。測試活動不邀請其他人，也不與實際課程混用。

## 3. 以 API 讀取

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/local_auth.py read --config private/calendar-config.json
```

確認 `ok=true`、`read_only=true`、`pagination_complete=true`。符合窗口的社課會出現在 `plans`，狀態為 `candidate_pending_discord_check`。`execution_permitted=false` 表示只讀取和整理，尚未發送 Discord 公告。

只看摘要可加 `--summary-only`。連接真實日曆時不加固定的 `--now`，才會讀取當下未來七天。

## 4. 接續簽到或 Hermes

依 [社課簽到指南](ATTENDANCE.md) 先在 Discord 查重，再用 `/sign create`，填入候選日期、時間、地點及輸出的 `deadline`。本機授權工具本身不操作 Discord。

讓 Hermes 使用時，提供 repo、Python、設定檔及 token 檔案的絕對路徑，請代理執行：

```text
<Python絕對路徑> -B <repo絕對路徑>/hermes/calendar_api/local_auth.py read --config <私人設定絕對路徑> --token-file <私人token檔案絕對路徑>
```

不要把 token 內容貼給代理，也不要要求代理開啟或讀出憑證檔。`read` 只做 API 讀取；登入失效由本人處理。此方法使用該安裝的專用憑證，不會借用或修改 Hermes 原有 Google 連線。

## 重新登入與撤回

`login` 不覆寫既有 token 檔。需要重登時，先停止使用這份憑證的測試程序，手動移除**本安裝自己的** `private/google-calendar-token.json`，再執行 `login`。不要刪除其他應用的憑證。

刪除本機 token 不代表撤回 Google 授權；可到 [Google 第三方連線](https://myaccount.google.com/connections) 移除自己建立的應用。已發出的 Discord 公告須另外取消。

| 錯誤 | 處理方式 |
|---|---|
| `GOOGLE_DESKTOP_CLIENT_JSON_REQUIRED` | 下載 Desktop app JSON，不能使用 Web client |
| `LOGIN_REQUIRED_RUN_LOCAL_AUTH_LOGIN` | 本人先執行 `login` |
| `GOOGLE_REFRESH_FAILED_LOGIN_AGAIN` | 確認網路與 Google 授權；需要時依上述方式重新登入 |
| `GOOGLE_LOGIN_TIMED_OUT_RUN_LOGIN_AGAIN`／回呼頁顯示拒絕連線 | 保持終端開啟，重新執行 `login`；需要時加 `--timeout-seconds 1200`，並完成新頁面的授權 |
| `TOKEN_FILE_EXISTS_…` | 已有本機授權，不覆寫；先嘗試 `read` |
| `CREDENTIAL_PATH_MUST_BE_IN_PRIVATE_DIRECTORY` | 將憑證放在自己安裝目錄的 `private/` 內 |
| `CALENDAR_NOT_UNIQUE_OR_NOT_FOUND` | 核對日曆 ID，並確認在授權帳戶的日曆清單中 |
| 候選為零筆 | 檢查日期、標題結尾班別與發文窗口；API 失敗不會視為零活動 |

Google External／Testing 的 refresh token 在這類非基本資料 scope 情境通常七天到期；測試部署不承諾長期免登入。參考 [OAuth token 到期說明](https://developers.google.com/identity/protocols/oauth2#expiration)。

設定依據：[Calendar Python quickstart](https://developers.google.com/workspace/calendar/api/quickstart/python)、[Desktop OAuth 流程](https://developers.google.com/identity/protocols/oauth2/native-app)。多人代管授權另見 [網頁 OAuth 指南](GOOGLE_CALENDAR.md)。
