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

## 快速開始：執行日曆示範

需要 Python 3.10 以上。開啟 Windows PowerShell，下載專案後執行示範；示範使用合成資料，不需要 Google 憑證、Hermes 或 Discord。

```powershell
git clone https://github.com/snivy1827/clubflow-ai-submission.git
cd clubflow-ai-submission
python -m venv --without-pip .calendar-test-env
.\.calendar-test-env\Scripts\python.exe -B hermes/calendar_api/reader.py --config hermes/calendar_api/config.example.json --now 2026-12-01T09:00:00+08:00
```

程式會啟動本機合成 Calendar 服務、完整讀取分頁，再輸出 JSON。範例使用固定日期，會得到三筆活動的判斷：一筆待 Discord 查重、一筆非社課略過、一筆尚未開放。

重點欄位：

| 欄位 | 用途 |
|---|---|
| `ok`、`pagination_complete` | 確認查詢成功且資料完整 |
| `plans[].decision` | 判斷是否進入查重、略過或交由管理員確認 |
| `class_date`、`start`、`end`、`location` | 準備公告的活動資訊 |
| `opening`、`deadline` | 發文開放與回覆截止時間 |

讀取器輸出候選資料；簽到建立由 Discord bot 處理。

## 使用自己的日曆

1. 準備具有活動讀取權限的 Google 帳號與明確的日曆 ID。
2. 複製 `hermes/calendar_api/config.example.json` 至自己的 `private/calendar-config.json`。
3. 設定日曆 ID、身分組及地點規則。
4. 由既有授權流程安全提供短效 access token，再執行 live 模式。

完整指令、設定欄位與錯誤處理見 [Calendar API 使用指南](hermes/calendar_api/README.md)。

## 使用 Discord 任務

需要已部署並載入相關 Cog 的 Discord bot。此 repo 提供模組原始碼；完整 bot 的啟動程式與部署環境由宿主專案提供。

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
bot-source/           Discord 任務、流程與簽到模組
hermes/calendar_api/  可獨立執行的日曆讀取器、設定範例與測試
hermes/skills/        Hermes 社課簽到操作技能
docs/                 任務及簽到操作指南
examples/             合成對話與社課情境
```

## 執行日曆測試

```powershell
.\.calendar-test-env\Scripts\python.exe -B -m unittest discover -s hermes/calendar_api -p 'test_*.py' -v
```

## 第三方元件

Hermes Agent、Groq、Discord、Google Calendar 及 Python 套件分別提供代理、模型、平台與基礎功能。專案的應用部分為社團規則、任務與簽到流程，以及 API 讀取整合。

Hermes 官方原始碼：[NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)。元件與授權資訊見 [第三方聲明](THIRD_PARTY_NOTICES.txt)。
