# 從零安裝與啟動

## 1. 下載及安裝

使用 Python 3.12 與 Git。以下為 Windows PowerShell 指令，從想放置專案的資料夾開始：

私人 repo 需先取得存取權並登入有權限的 GitHub 帳號；沒有權限時 `clone` 會失敗。安裝包不包含作者的金鑰或 Google 授權，連接外部服務時使用自己的帳號。

```powershell
git clone https://github.com/snivy1827/clubflow-ai-submission.git
cd clubflow-ai-submission
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B bot-source/bot.py offline-check
```

`offline-check` 不需要 Discord、Google 或模型金鑰，會以空白暫存資料庫載入四個功能模組，測試權限、簽到建立、回覆更新及取消。結果為本機模組整合測試；實際 Discord 連線請接續下列步驟。

macOS／Linux 可將 `.\.venv\Scripts\python.exe` 換為 `.venv/bin/python`；完整桌面簽到流程使用 Windows 與 Hermes 電腦操作工具。

## 2. 準備專用 Discord application

1. 登入 [Discord Developer Portal](https://discord.com/developers/applications)，建立自己的測試 application。
2. 記下 Application ID，在 Bot 頁面取得 bot token。
3. 在 Bot → Privileged Gateway Intents 啟用 **Server Members Intent（伺服器成員意圖）** 與 **Message Content Intent（訊息內容意圖）**，按儲存。介面語系可能仍顯示英文。
4. 在 Discord 建立自己的空白測試伺服器，從伺服器連結或「使用者設定 → 進階 → 開發者模式」開啟後，右鍵伺服器「複製伺服器 ID」取得 GUILD_ID。
5. 本專案使用論壇頻道。先在這個測試伺服器的「伺服器設定 → 啟用社群」完成引導，確認建立頻道時能選「論壇」。社群設定只用於準備安裝的伺服器。參考 [Discord 論壇說明](https://support.discord.com/hc/en-us/articles/6208479917079-Forum-Channels-FAQ)。

使用自己的專用 bot；不需要一般使用者帳號的 token，也不需將 bot 邀請到正式社團。

## 3. 填寫私人設定

```powershell
New-Item -ItemType Directory -Force private
Copy-Item bot-source/.env.example private/.env
```

用自己的文字編輯器編輯 `private/.env`：

| 欄位 | 必填內容 |
|---|---|
| `DISCORD_TOKEN` | 專用 bot token |
| `DISCORD_APPLICATION_ID` | 該 application 的 ID |
| `GUILD_ID` | 要測試的伺服器 ID |
| `CLUBFLOW_REVIEWER_DEMO` | 專用評審伺服器可設 `true`，開放受限的本人試玩指令 |
| `TASK_DETECT_AI_ENABLED` | 先用 `false`；要測模型時改 `true` |
| `GROQ_API_KEY` | 啟用 AI 時填自己的 Groq key |
| `TASK_DETECT_GROQ_MODEL` | Groq 提供的模型 ID，預設 `openai/gpt-oss-20b` |

`private/` 不會提交至 Git。啟動器只讀指定設定檔，不會自動載入其他專案的 `.env`。金鑰保存在自己的私人檔案，不貼入命令、聊天或 repo。

檢查設定並產生邀請網址：

```powershell
.\.venv\Scripts\python.exe -B bot-source/bot.py doctor
.\.venv\Scripts\python.exe -B bot-source/bot.py invite
```

在瀏覽器開啟輸出的 OAuth2 網址，把專用 bot 邀請至該測試伺服器。網址指定 `bot`、`applications.commands` scope 與所需權限，不要求 Administrator。

## 4. 初始化測試頻道

```powershell
.\.venv\Scripts\python.exe -B bot-source/bot.py setup
```

程式先核對 token 的 Application ID，再建立 `ClubFlow Test` 分類及以下資源：

| 資源 | 用途 |
|---|---|
| `clubflow-chat` | 分析測試對話 |
| `clubflow-sign` | 發送測試簽到 |
| `clubflow-tasks` | 任務論壇 |
| `clubflow-admin` | 管理員的候選通知 |
| `clubflow-audit` | 私訊操作紀錄 |
| `ClubFlow 測試學員` | 可自願加入的簽到測試對象，角色本身沒有伺服器權限 |

`setup` 也會在任務論壇建立「試玩」分類標籤，供 `/try task` 及管理員建立任務時選用；保留既有標籤，重複執行不會重複新增。

後兩個頻道建立為一般成員不可見。初始化結果保存於 `private/server-<Application ID>-<Guild ID>.json`；重複 setup 會重用同名且類型相符的資源。若 Discord 不允許建立論壇，請先確認該伺服器的論壇功能是否可用，再重試；不要以文字頻道代替論壇。

## 5. 啟動 bot

```powershell
.\.venv\Scripts\python.exe -B bot-source/bot.py run
```

看到 `ClubFlow ready` 後，在測試伺服器使用 `/clubflow_status`。指令只同步至指定伺服器。SQLite 資料庫依 Application ID／Guild ID 分開保存於 `private/`。

關閉時按 `Ctrl+C`；下次直接執行 `run`，不必重做 setup。

## 6. 用另一個帳號驗證

評審可直接使用已啟用的 `/try` 入口，無需管理員權限，見 [試玩指南](TRY_DEMO.md)。下列步驟供提供者驗證原有管理指令的權限限制。

邀請另一位真人測試者加入測試伺服器，保留一般成員權限。

1. 一般成員嘗試 `/task create`、`/sign create`，應收到管理權限不足的回覆。
2. 管理員在 `clubflow-sign` 建立帶 TEST 標記的簽到，指定 `ClubFlow 測試學員`，選取 `record_points=False`、`mention_targets=False`。
3. 測試者尚未加入該角色時，按回覆應被拒絕。
4. 測試者執行 `/clubflow_join` 加入角色後，按「會到／準時回覆」，核對公開名單與人數。
5. 改按「請假／不會到」，名單應更新，同一人不重複計數。
6. 管理員用 `/sign cancel` 取消該測試編號，再按回覆應顯示已關閉或取消。
7. 管理員用 `/task create` 建立任務，依 [任務指南](TASKS.md) 驗證負責人的確認與進度。

回覆對象的名稱可能出現在公告中；bot 也可能對尚未回覆的目標發送私訊提醒。使用同意參與的測試者，測試完成後取消對應公告。

## 模型與日曆

開啟 AI 時，先在 `private/.env` 提供自己的 Groq key，依 [Groq 模型清單](https://console.groq.com/docs/models) 選擇可用模型，再重新啟動 bot。規則整理和模型分析是不同執行模式；請用 `/taskdetect status` 確認設定，並在候選處理紀錄核對實際模型是否成功回應。

Calendar 合成示範不需憑證：

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/reader.py --config hermes/calendar_api/config.example.json --now 2026-12-01T09:00:00+08:00
```

連接自己的日曆先用 [本機 Google 授權](LOCAL_CALENDAR.md)，不需要架網站；API 規則見 [Calendar API 指南](../hermes/calendar_api/README.md)。讓 Hermes 執行簽到見 [簽到指南](ATTENDANCE.md)。

## 常見問題

| 現象 | 處理方式 |
|---|---|
| `doctor` 指出缺少設定 | 檢查 `private/.env`，不要直接使用範例中的 0 或空白 token |
| Application ID 不符 | 確認 token 與 Application ID 來自同一個專用 application |
| 登入時要求 privileged intents | 在 Bot 頁面啟用 Members 與 Message Content 兩項 intent |
| Discord 權限不足 | 檢查 `invite` 產生的 scope／權限，以及 bot 角色位置；bot 角色須高於它要管理的測試學員角色 |
| 無法建立任務論壇 | 在自己的測試伺服器啟用社群，確認論壇功能與 bot 管理頻道權限 |
| 斜線指令未出現 | 確認 bot 在線、伺服器與 GUILD_ID 一致、邀請含 applications.commands |
| 一般成員看不到候選通知 | 候選通知在管理員頻道；請由管理員處理 |
| 切換 application 或伺服器 | 修改私人設定後，對新的組合執行 setup；不沿用舊 manifest |
