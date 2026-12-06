# ClubFlow AI

[English introduction and setup](README.en.md)

![ClubFlow AI：社團聊天變任務，社課日曆轉簽到](assets/cover.png)

**把社團聊天變成可追蹤的任務，將社課日曆轉成 Discord 簽到。**

[觀看展示影片（免登入）](https://share.descript.com/view/YrPHPQpblj6)：英文旁白與中英字幕，包含 AI 任務、社課簽到、社團記點及客製化規則。採真實 Discord 操作截圖剪輯；日曆段使用已標示的合成 API 資料。

幹部常在 Discord 討論工作，但交辦、負責人和期限容易散落在聊天中；社課排在 Google Calendar，還得另外整理公告、確認出席。ClubFlow AI 將這兩段工作接回同一個社團工作空間，保留幹部確認與成員回覆的步驟。

## AI 任務：從討論到完成

```text
社團聊天 → 語意分析 → 候選任務 → 幹部確認／修正
                                     ↓
                           Discord 任務論壇
                                     ↓
                           確認收到 → 提交完成 → 驗收
```

模型透過 Groq 分析討論中的工作內容、可能負責人與期限，先產生候選。幹部核對後才建立任務；成員在任務貼文確認收到、提交成果，最後由符合驗收規則的人驗收。也可手動建立任務或多步驟流程。

AI 需自行啟用並提供模型金鑰；關閉或呼叫失敗時可使用規則整理。候選與人工確認流程仍保留，不能把規則模式視為模型成功回應。

## 日曆簽到：讀取、查重、建立、回覆

```text
Google Calendar API（唯讀） → 未來七天社課候選
                                       ↓
                           班別、地點、開放與截止規則
                                       ↓
                           Discord 查重 → 建立簽到
                                       ↓
                               成員回覆 → 公告更新
```

日曆讀取器處理班別與地點對應、跨日時間、分頁及重複資料；預設讀取未來七天、課前五個日曆日開放，課前一日台灣時間 20:00 截止。這些時間可在設定檔調整。衝突、改期或缺漏資料交人工確認。

可由操作人依候選建立簽到，或把附帶的 skill 裝入自己的 Hermes，讓代理在 Discord 桌面 App 查重、填表並讀回公告。Hermes 為第三方可選元件，基本任務與簽到不必安裝 Hermes。首次 Google 同意授權需要瀏覽器，之後有效授權的 API 讀取不需開日曆視窗。

## 社團記點與客製化

點數用於社團對「未按時回覆簽到」的管理記點。建立公告時可選擇是否記點及每人幾點；按時回覆「會到」或「請假」都算已回覆。簽到按鈕記錄出席意願，實際到場仍需另外確認。試玩模式固定不記點。

| 可調整的項目 | 在哪裡設定 |
|---|---|
| 本次截止、回覆對象、是否記點與幾點 | `/sign create` 的 `deadline`、對象、`record_points`、`point_delta` |
| 日曆、班別與地點 | 自己的 Calendar JSON 設定檔 |
| 讀取幾天、提前幾天與幾點開放、提前幾天與幾點截止 | Calendar JSON 的 `rules` |
| 一般任務／流程任務由誰驗收及退回 | 私人 `.env` 的 `TASK_REVIEW_POLICY`／`WORKFLOW_REVIEW_POLICY`，可用建立者、建立者或管理員、建立者或指定身分組 |
| 何時執行日曆讀取 | 安裝者自己的執行工具或排程；讀取器本身執行一次便結束 |

從 [社團規則與客製化指南](docs/CUSTOMIZATION.md) 複製設定範例，可先用合成活動比較預設規則與「讀取 14 天、課前 3 天 09:30 開放、當日 12:00 截止」的結果。驗收規則修改後須重新啟動自己安裝的 bot。

## 從哪裡開始

| 你想做什麼 | 入口 |
|---|---|
| 看完整操作順序 | [展示操作指南](docs/DEMO.md) |
| 看作品功能與整合架構 | [作品介紹](docs/PROJECT.md) |
| 先在本機看效果，不提供帳號或金鑰 | 下方「本機示範」 |
| 在自己的 Discord 啟動 bot | [從零安裝指南](docs/INSTALL.md) |
| 開啟真實 AI 任務分析 | [任務操作與模型設定](docs/TASKS.md) |
| 不架網站，讀取自己的 Google 日曆 | [本機 Google 授權](docs/LOCAL_CALENDAR.md) |
| 使用 Hermes 社課簽到 skill | [社課簽到指南](docs/ATTENDANCE.md) |
| 調整記點、日曆時間與驗收權限 | [社團規則與客製化指南](docs/CUSTOMIZATION.md) |

本 repo 提供自行安裝的程式，不包含持續在線的公開試玩服務。想邀請一般成員體驗，可在自己的專用伺服器啟用受限的 [訪客試玩指令](docs/TRY_DEMO.md)；成員不需管理員權限。自行安裝者才需要建立 bot，並有將 bot 加入及初始化伺服器的權限。

## 本機示範

需要 Git 與 Python 3.12，以下為 Windows PowerShell。公開 repo 可直接下載，不需要作者的帳號或憑證。

```powershell
git clone https://github.com/snivy1827/clubflow-ai-submission.git
cd clubflow-ai-submission
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B bot-source/bot.py offline-check
.\.venv\Scripts\python.exe -B hermes/calendar_api/reader.py --config hermes/calendar_api/config.example.json --now 2026-12-01T09:00:00+08:00
```

`offline-check` 應輸出 `ok: true`、`cases_passed: 14`；日曆範例應輸出 `mode: fixture`、`ok: true`、`pagination_complete: true`，包含待查重的社課候選。固定日期只用來重現範例。這兩個示範不登入 Discord、呼叫 Google 或使用模型。

macOS／Linux 將 Python 路徑換為 `.venv/bin/python`。Hermes 桌面操作需另有相容的電腦操作環境；本專案的桌面簽到指南以 Windows 為例。

## 在 Discord 使用

依 [安裝指南](docs/INSTALL.md) 準備自己的 bot 與私人設定，完成 `doctor` → `invite` → `setup` → `run`。設定與 SQLite 資料留在 `private/`，不隨 repo 分享。

| 操作 | 指令／按鈕 |
|---|---|
| 檢查啟動狀態 | `/clubflow_status` |
| 分析指定聊天、查看候選 | `/taskdetect analyze`、`/taskdetect inbox` |
| 手動建立任務 | `/task create`、`/task workflow` |
| 處理任務 | 確認收到 → 提交完成 → 驗收完成 |
| 建立簽到、讓成員回覆 | `/sign create`、公告下的回覆按鈕 |
| 自願加入測試對象 | `/clubflow_join` |

任務分析及管理指令由有權限的幹部使用；一般成員處理自己的任務與簽到。程式需持續執行才能接收互動及處理提醒。停止程式不會刪除 Discord 公告；下次啟動重用本機資料庫。

## 技術與貢獻

| 部分 | 內容 |
|---|---|
| 應用程式 | Python、discord.py、SQLite |
| AI | Groq 提供模型推論；應用負責前置篩選、脈絡整理、候選與人工確認 |
| 日曆 | Google Calendar API 唯讀讀取、本機授權及社課規則 |
| 可選代理 | Hermes Agent 與附帶的社課簽到 skill |

本專案由既有社團 bot 延伸，整合任務與簽到模組、Calendar API 讀取、社團規則、獨立安裝入口與操作 skill，並使用 AI 工具協作開發。Hermes 引擎與底層模型由各自提供者開發，詳見 [第三方聲明](THIRD_PARTY_NOTICES.txt)。

## 資料與部署

啟用 AI 後，指定聊天頻道的相關對話會送往 Groq；簽到公告可能公開目標名稱及活動資訊，提醒也可能私訊成員。請使用參與者同意的內容，先在專用伺服器操作。Google 日曆僅讀取，不會自動修改活動；停課與改期仍須核對既有公告。

個人日曆可用 [本機授權工具](docs/LOCAL_CALENDAR.md)，不需公開網域或網站。若自行提供多人網頁授權，才需部署 [Google OAuth 網頁入口](docs/GOOGLE_CALENDAR.md) 與選用的 [HTTPS gateway](web-gateway/README.md)。

## 專案結構

```text
bot-source/           bot、任務／簽到模組及本機整合示範
hermes/calendar_api/  日曆讀取器、本機授權工具、合成資料
hermes/skills/        可安裝到自己 Hermes profile 的操作技能
docs/                 安裝與使用指南
examples/             合成聊天與社課情境
tests/                bot 設定及流程測試
web-gateway/          自行提供多人網頁授權時的選用入口
```

目前未提供整體程式的統一開源授權；安裝方式不代表已授權再散布或商業使用。第三方元件適用各自授權。
