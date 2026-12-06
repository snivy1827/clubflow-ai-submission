# 依社團規則調整 ClubFlow

以下設定適用於自行安裝的版本。先複製範例到自己的 `private/`，在專用伺服器用合成資料確認，再決定是否採用。範例中的天數與驗收者是預設規則，可依社團需求調整。

## 社團記點

簽到按鈕用來回覆是否參加活動。點數用來記錄社團對「未按時回覆」的管理記點；回覆「會到」或「請假」只要在截止前完成，都算已回覆。回覆紀錄本身不是活動當天實際到場的證明。

建立公告時用 `/sign create` 指定：

| 選項 | 用途 |
|---|---|
| `deadline` | 本次公告的回覆截止，台灣時間；須晚於現在 |
| `target_role`／`target_user` | 應回覆的對象 |
| `record_points` | 截止結算時，是否對未按時回覆的對象記點；預設 `False` |
| `point_delta` | 啟用記點時，每位未按時回覆者記幾點；預設 `1`，啟用時不可為 `0` |
| `mention_targets` | 發公告時是否提及對象 |

例如需對未回覆者記 2 點，設定 `record_points=True`、`point_delta=2`。只收集出席意願時，設 `record_points=False`；仍會保留回覆與未回覆紀錄。試玩指令固定不記點；測試社團記點請用自己的專用伺服器與合成對象。取消公告不結算點數。

## 日曆的時間規則

將 `hermes/calendar_api/config.example.json` 複製為 `private/calendar.json`，保留自己的日曆、班別與地點對應，調整 `rules`：

```json
"rules": {
  "query_days": 7,
  "posting_days_before": 5,
  "posting_time": "00:00",
  "deadline_days_before": 1,
  "deadline_time": "20:00"
}
```

| 欄位 | 意義與預設 |
|---|---|
| `query_days` | 每次執行從當下向未來讀取幾天，預設 `7`；可設 `1`–`366` |
| `posting_days_before` | 課程日期往前幾個日曆日開放，預設 `5`；可設 `0`–`365` |
| `posting_time` | 開放日的時間，預設 `00:00` |
| `deadline_days_before` | 課程日期往前幾個日曆日截止，預設 `1`；可設 `0`–`365` |
| `deadline_time` | 截止日的時間，預設 `20:00` |

時間採 `Asia/Taipei`，格式嚴格使用 `HH:MM`。開放時間包含該時刻，截止時間不包含該時刻。截止須晚於開放；未知欄位或無效值會報錯，不會套用猜測值。省略 `rules` 保留以上預設。每次讀取會回傳實際 `rules`、`query`，每筆候選含計算後的 `opening` 與 `deadline`，交給操作人或 Hermes 核對。

另一份 [客製範例](../hermes/calendar_api/config.custom.example.json) 採「讀取 14 天、課前 3 天 09:30 開放、上課當日 12:00 截止」。不用帳號即可從 repo 根目錄重現：

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/reader.py --config hermes/calendar_api/config.custom.example.json --now 2026-12-03T09:30:00+08:00
```

合成的 12 月 6 日社課會輸出 `opening=2026-12-03T09:30:00+08:00`、`deadline=2026-12-06T12:00:00+08:00`。只整理候選，不會發 Discord 公告。連接自己的 Google 時改用 [本機授權工具](LOCAL_CALENDAR.md)，並指定自己的設定檔。

**何時執行讀取**與上述時間範圍分開：讀取器每次執行一次便結束，不會自行常駐或啟用排程。可手動執行，或由安裝者在自己的排程工具／Hermes 安排執行頻率；本 repo 不會安裝排程。初次 Google 授權需要瀏覽器，之後有效授權的讀取使用 API。

這些社課規則供 Calendar 讀取器及其 Hermes 操作流程使用。訪客自行選取 Google 活動的網頁試玩流程，仍以該活動開始時間作為截止；詳見 [網頁授權指南](GOOGLE_CALENDAR.md)。

## 任務驗收與退回權限

在自己的 `private/.env` 設定後，重新啟動自己安裝的 bot。一般任務與流程任務各自設定，驗收完成與退回修改共用相同權限。

```dotenv
TASK_REVIEW_POLICY=creator_or_admin
TASK_REVIEW_ROLE_IDS=
WORKFLOW_REVIEW_POLICY=creator
WORKFLOW_REVIEW_ROLE_IDS=
```

| 規則 | 可以驗收／退回的人 |
|---|---|
| `creator` | 任務建立者 |
| `creator_or_admin` | 任務建立者，或具有 Discord「管理伺服器」權限者 |
| `creator_or_role` | 任務建立者，或具有指定驗收身分組者 |

例如讓教學組幹部協助驗收一般任務，將 `TASK_REVIEW_POLICY` 設為 `creator_or_role`，`TASK_REVIEW_ROLE_IDS` 填入自己伺服器的教學組身分組 ID；多個 ID 用逗號分隔。流程任務使用 `WORKFLOW_REVIEW_POLICY` 和 `WORKFLOW_REVIEW_ROLE_IDS`。`creator_or_role` 須有至少一個正整數 ID；管理權限本身在此模式下不額外授予驗收權。

預設一般任務為 `creator_or_admin`，流程任務為 `creator`。這些選項只調整驗收與退回權，其他建立、編輯及提交權限維持各自規則。已完成或未提交的任務也不能藉此再驗收。啟動後可用 `/clubflow_status` 查看模式。修改設定並重啟後，會立即套用到這份安裝內仍可操作的既有任務，請先確認目前待驗收項目。

## 自行部署與授權

本專案提供可安裝、可依需求調整的參考實作；不含作者的帳號、憑證或正式排程。整體程式尚未選定統一開源授權，公開與再散布範圍需依後續授權決定。第三方元件適用各自授權，見 [第三方聲明](../THIRD_PARTY_NOTICES.txt)。
