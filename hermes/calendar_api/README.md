# Calendar API 測試版

這是參賽版實際可執行的日曆讀取程式，與正式 Hermes profile、bot 及排程分開。只讀 Calendar API 並輸出結構化候選，不建立簽到或發送 Discord 訊息。

## 獨立環境執行

只需要 Python 3.10 以上與標準函式庫，不安裝或啟動 Hermes。從 repo 根目錄執行下列指令；範例為 Windows PowerShell。

```powershell
python -m venv --without-pip .calendar-test-env
.\.calendar-test-env\Scripts\python.exe -B -m unittest discover -s hermes/calendar_api -p 'test_*.py' -v
.\.calendar-test-env\Scripts\python.exe -B hermes/calendar_api/reader.py --config hermes/calendar_api/config.example.json --now 2026-12-01T09:00:00+08:00
```

預設 `--mode fixture`。它啟動只監聽 `127.0.0.1` 的合成 Calendar HTTP 服務，讀完2頁日曆與2頁活動，輸出3筆活動的判斷：1筆待查重候選、1筆非社課略過、1筆尚未開放。這些是固定日期的合成資料，不是真實社團活動。即使環境中有真實 token，fixture 模式也只傳合成 token。

`config.example.json` 使用合成日曆 ID、甲班／乙班及地點替代規則。不要把真實設定或憑證填入這個追蹤檔。全天活動、欠缺或無時區的時間、未確認狀態、同日期同組衝突都不直接產生可執行公告。

## 已有授權時的唯讀執行

`--mode live` 僅向固定的 `https://www.googleapis.com/calendar/v3` 發送 GET。呼叫端須以既有安全授權流程在記憶體提供 `CLUBFLOW_CALENDAR_ACCESS_TOKEN`，並在 repo 外的私人設定檔指定實際 `calendar_id` 和身分組規則。程式不讀取 Hermes 設定、不搜尋權杖檔、不啟動 OAuth 登入、不新增 scope，也不保存或刷新憑證。

```powershell
# Token 須由呼叫端安全注入環境；不要貼進命令、聊天、追蹤設定或 shell history。
.\.calendar-test-env\Scripts\python.exe -B hermes/calendar_api/reader.py --mode live --config private/calendar-config.json --summary-only
```

`--summary-only` 僅輸出筆數、判斷數量、分頁及查詢區間；不輸出活動名稱、日曆 ID、成員或活動 ID。完整輸出適用於受控的私人測試環境，不應直接貼到公開參賽材料。不要把個人 OAuth 憑證或真實設定提交至 GitHub。

日曆須能明確以 ID 選中、具事件內容讀取權限，且時區為 `Asia/Taipei`；不接受含義不明的 `primary` 別名。API 失敗、回應錯誤或分頁迴圈以非零退出，不會假裝成功且沒有活動，也不回傳半套候選。日曆或活動需要多頁時會完整追完。

## Hermes 的接點

Hermes 可將本程式的 JSON 當作日曆讀取結果，依 `plans[].decision` 進行下一步。`candidate_pending_discord_check` 代表仍須在正確測試頻道查重、核對身分組及表單；所有結果均不授權執行 (`execution_permitted=false`)。同日期同組的不同事件會轉為人工檢視，而相同活動 ID 的重複分頁資料會去重。

本程式沒有載入正式技能、建立 Hermes profile 或開啟 cron。原有桌面 helper 與 Discord GUI 流程仍為歷史參考；完整 API 到 Discord 的測試與錄影仍待另行安排。`showDeleted=false` 的新活動快照不能證明先前公告對應活動已被取消；取消／改期與既有公告的同步仍須人工核對。

## 驗收

2026-12-03 獨立 venv 的合成 HTTP／規則測試通過。相同程式另在工作筆電暫存區以 Python `-I -B` 執行 Google API 唯讀實測，既有授權只在記憶體使用，未複製權杖或改動正式 profile；3筆活動產生1筆待查重候選、1筆已截止略過及1筆非社課略過。實測程式碼的 LF 正規化 SHA256 與本 repo 的 `reader.py` 相同。

詳見 [驗收證據](../../evidence/calendar-adapter-validation-2026-12-03.json)。這些結果不代表 Discord 發文、模型任務分析或無人值守排程已重新驗收。

官方參考：[CalendarList.list](https://developers.google.com/workspace/calendar/api/v3/reference/calendarList/list)、[Events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list)。
