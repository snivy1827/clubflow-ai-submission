# Calendar API 使用指南

讀取指定日曆未來七天的活動，輸出社課候選、身分組、地點、開放日期與截止時間。日曆操作為唯讀，不發送 Discord 訊息。

## 1. 建立環境

核心 `reader.py` 需要 Python 3.10 以上，僅使用標準函式庫。若已依 repo 安裝指南建立 `.venv`，直接沿用，不需再次建立。

僅執行獨立合成讀取器時，可從 repo 根目錄建立環境：

```powershell
python -m venv --without-pip .venv
```

## 2. 先執行合成示範

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/reader.py --config hermes/calendar_api/config.example.json --now 2026-12-01T09:00:00+08:00
```

預設為 `--mode fixture`。程式只連接 `127.0.0.1` 的合成服務，使用合成 token；固定日期讓範例結果可重現。

## 3. 建立自己的設定檔

將 `config.example.json` 複製到 `private/calendar-config.json`，修改以下內容：

```json
{
  "calendar_id": "YOUR_CALENDAR_ID",
  "groups": {
    "甲班": {"default_location": "0516"},
    "乙班": {"default_location": "社辦"}
  },
  "multi_group_default_location": "0516",
  "location_aliases": {
    "示範教室0516": "0516",
    "示範教室 0516": "0516"
  }
}
```

| 設定 | 填寫方式 |
|---|---|
| `calendar_id` | 指定日曆的實際 ID；不使用 `primary` 別名 |
| `groups` | 活動標題結尾的目標組名，例如 `社課 @甲班` |
| `default_location` | 該組活動沒有地點時使用的預設值；可省略，改交人工確認 |
| `multi_group_default_location` | 同活動包含多組且未填地點時的預設值 |
| `location_aliases` | 將原始地點名稱轉為公告用名稱 |

日曆時區需為 `Asia/Taipei`，帳號需能讀取該日曆的活動內容。`private/` 已在 `.gitignore` 中排除，實際設定與憑證留在自己的環境。

## 4. 連接真實日曆

從零安裝請先用 [本機授權工具](../../docs/LOCAL_CALENDAR.md)。它使用 `requirements.txt` 內的 Google Auth 套件，首次登入後可透過下列指令讀取，不必手動複製 token 或架網站：

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/local_auth.py read --config private/calendar-config.json
```

下列方式適用於**已經有授權管理的執行環境**：

使用自己的既有 Google OAuth 授權流程，將短效 access token 安全注入執行程序的 `CLUBFLOW_CALENDAR_ACCESS_TOKEN` 環境變數。不要將 token 寫入追蹤檔、命令範例或聊天。

讀取器使用提供的 token，不負責登入或刷新授權。它只向固定的 Google Calendar API 端點發送 GET。

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/reader.py --mode live --config private/calendar-config.json
```

省略 `--now` 時，以本次台灣時間查詢未來七天。要查看筆數與狀態摘要，可加上 `--summary-only`；建立公告需要完整輸出的活動明細。

## 5. 處理結果

只有 `ok=true` 且 `pagination_complete=true` 時才採用結果。

- `candidate_pending_discord_check`：在 Discord 查重後才準備建立。
- `skip_*`：依原因略過，例如尚未開放、已截止或非指定社課。
- `review_*`：由管理員確認，例如時間缺漏、全天活動、改期或同日同組衝突。

每筆候選的 `execution_permitted=false` 表示本程式不提供發文授權。依 [簽到指南](../../docs/ATTENDANCE.md) 接續 Hermes／Discord 流程。

## 查詢規則

- 完整追蹤日曆及活動分頁，展開重複活動的個別場次。
- 只處理標題包含「社課」且結尾對應設定身分組的活動。
- 預設讀取七天、課前五個日曆日 00:00 開放，課前一日台灣時間 20:00 截止。可在設定檔的 `rules` 調整，見 [客製化指南](../../docs/CUSTOMIZATION.md) 及 `config.custom.example.json`。讀取執行頻率由呼叫端決定。
- 同活動重複分頁資料去重；不同活動落在同日同組時交由人工確認。
- `showDeleted=false` 的查詢結果不提供既有 Discord 公告的自動取消同步；停課或改期需人工核對。

## 常見問題

| 結果或錯誤 | 處理方式 |
|---|---|
| `ACCESS_TOKEN_ENV_REQUIRED` | 由既有授權流程提供 access token，再執行 live 模式 |
| `CALENDAR_NOT_UNIQUE_OR_NOT_FOUND` | 檢查日曆 ID 是否正確且在帳號可見的清單中 |
| `CALENDAR_DETAILS_NOT_READABLE` | 確認帳號能讀取活動內容 |
| `CALENDAR_TIMEZONE_REVIEW_REQUIRED` | 核對日曆時區與社課規則 |
| `API_HTTP_ERROR` | 依 HTTP 狀態檢查授權、權限或服務狀態 |
| `API_PAGINATION_LOOP` | 停止使用該次結果，檢查 API 分頁回應 |

錯誤會以 `ok=false` 和非零退出碼回報；不將 API 失敗當成沒有活動，也不回傳部分候選作為成功結果。

## 執行測試

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s hermes/calendar_api -p 'test_reader.py' -v
```

若已安裝 repo 的 `requirements.txt`，可將 `test_reader.py` 換成 `test_*.py`，一併執行本機授權工具的合成測試。真人首次 Google 登入需由安裝者以自己的用戶端完成。

API 參考：[CalendarList.list](https://developers.google.com/workspace/calendar/api/v3/reference/calendarList/list)、[Events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list)。
