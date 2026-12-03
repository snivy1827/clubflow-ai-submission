# ClubFlow AI

把社團聊天整理成可確認的任務，將社課日曆轉成 Discord 簽到公告。

ClubFlow AI 結合 Discord bot、Google Calendar API 與 Hermes，讓幹部在既有的社團工作流程中管理任務和社課回覆。

## 可以做什麼

| 功能 | 使用方式 |
|---|---|
| AI 任務整理 | 從指定聊天頻道整理候選，由管理員確認內容、負責人與期限 |
| 任務追蹤 | 建立一般任務或多步驟流程，在任務論壇管理進度 |
| 社課候選整理 | 以 Calendar API 讀取未來七天，套用身分組、地點及發文窗口規則 |
| Discord 簽到 | 查重後建立公告，讓成員回覆；核對公開公告與簽到編號 |

## 評審／訪客試玩

使用作品提供者的專用試玩伺服器時，只需 Discord 帳號與邀請連結，不需管理員權限或安裝。在 `#clubflow-chat` 使用 `/try help`，可建立自己的試玩任務與簽到。

提供者開通 Google OAuth 後，可用 `/try connect_calendar` 在網頁授權自己的 Google、選日曆與活動，再用 `/try sign source:google` 建立本人簽到。詳見 [Google Calendar 授權與使用](docs/GOOGLE_CALENDAR.md)。

操作方式與提供者的開放步驟見 [試玩指南](docs/TRY_DEMO.md)。以下安裝步驟供自行部署使用。

## 快速開始

需要 Python 3.12 與 Git。開啟 Windows PowerShell：

```powershell
git clone https://github.com/snivy1827/clubflow-ai-submission.git
cd clubflow-ai-submission
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B bot-source/bot.py offline-check
.\.venv\Scripts\python.exe -B hermes/calendar_api/reader.py --config hermes/calendar_api/config.example.json --now 2026-12-01T09:00:00+08:00
```

前兩個示範不需要帳號或金鑰：`offline-check` 使用空白資料庫與合成 Discord 對象，檢查模組、權限和簽到狀態；日曆指令則輸出社課候選。這些本機示範不會登入 Discord、發送訊息或呼叫模型。

## 啟動 Discord bot

1. 建立專用 Discord application 和測試伺服器，在 Developer Portal 啟用 Members 與 Message Content Intent。
2. 將 `bot-source/.env.example` 複製到 `private/.env`，填入 bot token、Application ID 與伺服器 ID。
3. 執行 `invite`，開啟輸出的網址將 bot 加入測試伺服器。
4. 執行 `setup` 建立測試頻道與角色，再執行 `run`。

```powershell
.\.venv\Scripts\python.exe -B bot-source/bot.py doctor
.\.venv\Scripts\python.exe -B bot-source/bot.py invite
.\.venv\Scripts\python.exe -B bot-source/bot.py setup
.\.venv\Scripts\python.exe -B bot-source/bot.py run
```

看到 `ClubFlow ready` 後，在 Discord 使用 `/clubflow_status`。管理員可用 `/task create`、`/task workflow`、`/sign create`；一般測試成員可用 `/clubflow_join` 加入簽到對象。

完整設定、初始化資源與跨帳號操作步驟見 [從零安裝指南](docs/INSTALL.md)。

## 使用自己的日曆

在試玩伺服器使用自己的 Google 帳戶，請依 [網頁授權步驟](docs/GOOGLE_CALENDAR.md) 操作。以下供自行部署 Hermes 社課規則使用：

1. 準備具有活動讀取權限的 Google 帳號與明確的日曆 ID。
2. 複製 `hermes/calendar_api/config.example.json` 至自己的 `private/calendar-config.json`。
3. 設定日曆 ID、身分組及地點規則。
4. 由既有授權流程安全提供短效 access token，再執行 live 模式。

完整指令、設定欄位與錯誤處理見 [Calendar API 使用指南](hermes/calendar_api/README.md)。

## 使用 Discord 任務

先依安裝指南啟動本 repo 的 bot，再到指定測試伺服器操作。

管理員可從 `/taskdetect inbox` 檢視聊天整理出的候選，也可使用 `/task create` 建立任務，或用 `/task workflow` 建立多步驟流程。

- [Bot 模組與環境設定](bot-source/README.md)
- [任務指令與操作步驟](docs/TASKS.md)

## 使用 Hermes 建立簽到

1. 透過 Calendar API 取得社課候選，日曆讀取不需開瀏覽器。
2. 由 Hermes 在指定 Discord 頻道搜尋同日期、同身分組的公告。
3. 未重複時操作 `/sign create`，核對頻道、對象、截止與正文後提交。
4. 讀回公開公告及 bot 的簽到編號。

Discord 操作需要可使用的桌面 App。社課預設課前五天開放、前一天台灣時間 20:00 截止；已截止活動不補發，改期或缺漏資料交由管理員確認。

詳見 [社課簽到使用指南](docs/ATTENDANCE.md)。

## 目錄

```text
bot-source/           bot 啟動程式、任務／簽到模組與離線整合示範
hermes/calendar_api/  可獨立執行的日曆讀取器、設定範例與測試
hermes/skills/        Hermes 社課簽到操作技能
docs/                 任務及簽到操作指南
examples/             合成對話與社課情境
tests/                安裝設定測試
requirements.txt      Python 套件版本
```

## 執行日曆測試

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s hermes/calendar_api -p 'test_*.py' -v
```

## 第三方元件

Hermes Agent、Groq、Discord、Google Calendar 及 Python 套件分別提供代理、模型、平台與基礎功能。專案的應用部分為社團規則、任務與簽到流程，以及 API 讀取整合。

Hermes 官方原始碼：[NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)。元件與授權資訊見 [第三方聲明](THIRD_PARTY_NOTICES.txt)。
