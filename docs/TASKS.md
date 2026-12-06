# Discord 任務使用指南

## 準備

使用已部署 ClubFlow 任務模組的 Discord 伺服器。管理員需設定任務論壇、候選通知頻道及可分析的聊天頻道；設定方式見 [Bot 模組設定](../bot-source/README.md)。

## 從聊天整理任務

1. 在指定聊天頻道討論工作，例如：「請同學 A 在週五下午五點前完成迎新文案。」
2. 管理員使用 `/taskdetect inbox` 查看候選。
3. 核對工作內容、負責人與期限，再使用候選介面確認或修正。
4. 到任務論壇開啟建立的貼文，透過貼文按鈕回覆與更新進度。

需要指定分析範圍時，複製主要訊息連結，使用：

```text
/taskdetect analyze message_link:<主要訊息連結>
```

`context_links` 可補上相關訊息連結；`include_between` 控制是否納入同頻道兩個連結之間的訊息。分析需要管理權限，且主要訊息必須屬於目前伺服器。

## 手動建立與維護

| 指令 | 操作 |
|---|---|
| `/task create` | 選擇負責人，填寫一般任務 |
| `/task workflow` | 建立包含多個步驟的流程任務 |
| `/task edit` | 在任務論壇貼文內編輯內容 |
| `/task remind_unaccepted` | 提醒尚未確認收到任務的負責人 |
| `/task remind` | 追蹤已逾期的任務 |
| `/task cancel` | 取消目前所在的任務貼文 |

流程任務可在首文管理步驟。已完成或已取消的任務無法直接編輯。

## 檢查設定

驗收與退回權限可分別為一般任務設定 `TASK_REVIEW_POLICY`、流程任務設定 `WORKFLOW_REVIEW_POLICY`。可選建立者、建立者或管理員、建立者或指定身分組；完整範例及套用方式見 [客製化指南](CUSTOMIZATION.md)。預設一般任務允許建立者或具有「管理伺服器」權限者，流程任務限建立者。

開啟真實模型分析：

1. 登入 [Groq Console](https://console.groq.com/keys) 建立自己的 API key，放在 `private/.env` 的 `GROQ_API_KEY`，不要貼到 Discord。
2. 將同檔案的 `TASK_DETECT_AI_ENABLED` 改為 `true`，`TASK_DETECT_GROQ_MODEL` 填入帳戶可用的模型 ID。範例預設為 `openai/gpt-oss-20b`；可用性以 [官方模型清單](https://console.groq.com/docs/models) 與自己的帳戶為準。
3. 重新啟動自己安裝的 bot，執行 `/taskdetect status`。在測試聊天送出交辦內容後，以 `/taskdetect analyze` 指定訊息，核對管理頻道的候選。
4. `/taskdetect history` 可查看是否送 AI、結果與管線紀錄；啟用設定本身不等於每次模型呼叫成功。分析失敗或採規則備援時，檢查金鑰、額度和模型。

指定頻道的相關聊天會傳給 Groq。先使用合成內容；API 使用與費用依提供者與自己的帳戶方案，不假設永久免費。參考 [Groq API 起步指南](https://console.groq.com/docs/quickstart)。

使用 `/taskdetect status` 查看分析頻道及 AI 啟用狀態。若要使用模型分析，執行環境需設定 `TASK_DETECT_AI_ENABLED=true` 與 `GROQ_API_KEY`；模型名稱由 `TASK_DETECT_GROQ_MODEL` 指定。

模型無法使用時，系統會依本機規則處理。候選仍需由管理員核對，避免將尚未定案的討論建立成正式任務。
