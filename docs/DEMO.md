# 完整操作示範

以自己的專用 Discord 伺服器、測試日曆與可公開的合成內容，依序體驗 AI 任務與日曆簽到。基本操作不需要 Hermes；希望由代理執行時，再安裝附帶的 skill。

## 準備

1. 依 [安裝指南](INSTALL.md) 啟動自己的 bot，完成頻道初始化。
2. 依 [任務指南](TASKS.md) 開啟 AI。管理員在 `/taskdetect status` 核對設定，確定自己的 Groq 模型可使用。
3. 依 [本機日曆授權](LOCAL_CALENDAR.md) 完成首次登入，設定自己的測試日曆。未來第三天建立 `[TEST] 基礎社課 @甲班`、19:00–20:00、地點 `示範教室0516`。
4. 管理員與同意參與的測試成員使用各自 Discord 帳戶；也可先由安裝者在測試範圍內驗證。名稱及測試活動需可出現在共用頻道。

## 一、聊天變成任務

1. 在 `#clubflow-chat` 發送：

   > @測試成員 請在 YYYY-MM-DD 下午5點前完成社團迎新海報，交付一張 PNG 和可編輯原檔。

   將 `YYYY-MM-DD` 換成未來日期，並實際選取成員提及。
2. 管理員複製訊息連結，使用 `/taskdetect analyze message_link:<連結>`。有相關回覆時，可用 `context_links` 補充脈絡。
3. 在候選管理頻道核對標題、負責人、期限與交付內容。先修正錯誤，再確認建立。
4. 打開 `#clubflow-tasks` 的新任務。負責人按「確認收到」，交付後按「提交完成」，由建立者按「驗收完成」。
5. 查看貼文完成狀態。可用 `/taskdetect history` 輔助核對分析過程；模型失敗或回退時，不能宣稱該次為 AI 語意分析成功。

## 二、日曆變成簽到

1. 執行本機日曆讀取：

   ```powershell
   .\.venv\Scripts\python.exe -B hermes/calendar_api/local_auth.py read --config private/calendar-config.json
   ```

2. 核對 `ok`、`pagination_complete` 與 `plans` 中的日期、時間、地點、班別和 `deadline`。只處理 `candidate_pending_discord_check`。
3. 在 `#clubflow-sign` 搜尋同日期、同班別公告。已存在就開啟核對，不新增第二份。
4. 未存在時，管理員使用 `/sign create`，選取測試頻道、本人 `target_user`，`deadline` 使用候選時間，明確設定 `record_points=False`、`mention_targets=False`。
5. 表單填入 `[TEST] 基礎社課 @甲班` 與候選日期、時間、地點，確認後提交一次。核對公開公告、對象、截止及實際簽到編號。
6. 由目標本人回覆「會到／準時回覆」，再改為「請假／不會到」，觀察名單更新且同一人不重複計數。
7. 再次讀取日曆與搜尋公告，確認已有同日期、同班別簽到，因此略過。Discord 查重由操作人或 Hermes 執行；單獨的 reader 不會查 Discord。
8. 結束測試時由管理員用 `/sign cancel event_id:<本次編號>`，讀回取消結果。

真實 Google API 操作、合成 API 示範及手動 Discord 操作應分別說明。錄影可剪掉等待時間，但應保留輸入、確認與結果的連續脈絡。

## 可選：讓 Hermes 完成 Discord 操作

依 [簽到指南](ATTENDANCE.md) 將 skill 安裝到自己的測試 profile，提供明確路徑與目標，先整理候選，再確認是否發文。僅在實際使用 Hermes 操作並讀回成功時，才將該段稱為代理執行；人工填表畫面應標為人工操作。

## 無帳號的替代示範

未準備 Discord／Google／模型時，可先執行 README 的 `offline-check` 與 fixture 日曆指令。它們示範本機模組與規則，不能取代真實模型或平台連線的驗證。
