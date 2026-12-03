# Bot 模組設定

本目錄提供 Discord bot 的任務、任務流程與簽到 Cog，以及資料庫支援模組。使用這些功能需將模組整合至自己的完整 `discord.py` bot 專案；啟動程式、Discord 開發者設定及部署環境由該專案提供。

## 模組

| 檔案 | 功能 |
|---|---|
| `cogs/task_detect.py` | 篩選聊天內容、呼叫 Groq、整理候選任務 |
| `cogs/task.py` | 一般任務與管理員確認介面 |
| `cogs/task_workflow.py` | 多步驟流程任務 |
| `cogs/sign.py` | 簽到公告、回覆與截止處理 |
| `db.py` | 共用資料庫功能 |
| `cogs/dm_audit.py` | 私訊發送與管理頻道紀錄 |

## 執行環境

依賴名稱列在 `requirements-reference.txt`。請在自己的 bot 虛擬環境安裝並配合宿主專案管理版本。

bot 需具備目標頻道的讀取與發送權限，任務功能需能管理論壇貼文；聊天分析還需宿主專案啟用訊息內容存取並載入相關 Cog。

## 環境變數

以 `.env.example` 作為欄位範本，將實際設定保存在自己的執行環境。

| 變數 | 用途 |
|---|---|
| `DISCORD_TOKEN` | Discord bot 憑證，由宿主啟動程式使用 |
| `GUILD_ID` | 目標伺服器，由宿主專案處理 |
| `DB_PATH` | 獨立 SQLite 資料庫路徑 |
| `TASK_FORUM_CHANNEL_ID` | 任務論壇頻道 |
| `TASK_DETECT_CHANNEL_IDS` | 要分析的聊天頻道 ID 清單，以逗號分隔 |
| `TASK_DETECT_EXCLUDED_CHANNEL_IDS` | 排除的頻道 ID 清單 |
| `TASK_DETECT_ADMIN_USER_IDS` | 可處理候選的使用者 ID 清單 |
| `TASK_DETECT_ADMIN_CHANNEL_ID` | 候選通知頻道 |
| `TASK_DETECT_AI_ENABLED` | 設為 `true` 啟用模型分析 |
| `GROQ_API_KEY` | 既有 Groq API 憑證 |
| `TASK_DETECT_GROQ_MODEL` | 要使用的模型名稱 |
| `DM_REPORT_CHANNEL_ID` | 私訊紀錄的管理頻道 |

使用獨立測試資料庫及頻道確認權限與操作，再依自己的部署流程啟動 bot。私訊功能會依設定發送提醒，並可能將內容記錄到管理頻道，請選擇適合的存取權限。

完成部署後，請看 [任務操作](../docs/TASKS.md) 與 [簽到操作](../docs/ATTENDANCE.md)。
