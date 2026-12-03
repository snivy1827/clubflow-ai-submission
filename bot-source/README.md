# Discord bot

本目錄包含可獨立啟動的 bot，以及任務、流程、分析與簽到模組。

## 安裝與啟動

完整步驟見 [從零安裝指南](../docs/INSTALL.md)。從 repo 根目錄執行：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B bot-source/bot.py offline-check
```

連接 Discord 時，先在 `private/.env` 填入專用 application 與伺服器設定，再依序執行 `doctor`、`invite`、`setup`、`run`。

## 啟動指令

| 指令 | 用途 |
|---|---|
| `offline-check` | 不登入 Discord，以真實模組、空白 SQLite 及合成對象測試 |
| `doctor` | 檢查私人設定與套件版本；不連線 |
| `invite` | 產生指定伺服器的 bot 邀請網址 |
| `setup` | 核對 application，建立測試頻道與角色並保存 manifest |
| `run` | 載入四個功能模組並連線，只同步指定伺服器的斜線指令 |

可用 `--env-file <路徑>` 指定另一份私人設定。預設為 repo 的 `private/.env`，不會自動載入其他專案的 `.env`。

## 模組

| 檔案 | 功能 |
|---|---|
| `bot.py` | 設定檢查、伺服器初始化與啟動入口 |
| `offline_check.py` | 無帳號的模組／SQLite 整合示範 |
| `cogs/task_detect.py` | 聊天分析與候選任務 |
| `cogs/task.py` | 一般任務 |
| `cogs/task_workflow.py` | 多步驟流程 |
| `cogs/sign.py` | 簽到公告、回覆與截止處理 |
| `db.py` | 共用資料庫 |
| `cogs/dm_audit.py` | 私訊及管理頻道紀錄 |

伺服器資源與資料庫依 application／guild 分開保存於 `private/`。AI 預設關閉，需提供自己的 Groq key 才啟用；私訊提醒可能將內容記錄在管理員專用 audit 頻道。

操作方式：[任務指南](../docs/TASKS.md)、[簽到指南](../docs/ATTENDANCE.md)。
