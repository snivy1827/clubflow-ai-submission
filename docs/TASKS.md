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

使用 `/taskdetect status` 查看分析頻道及 AI 啟用狀態。若要使用模型分析，執行環境需設定 `TASK_DETECT_AI_ENABLED=true` 與 `GROQ_API_KEY`；模型名稱由 `TASK_DETECT_GROQ_MODEL` 指定。

模型無法使用時，系統會依本機規則處理。候選仍需由管理員核對，避免將尚未定案的討論建立成正式任務。
