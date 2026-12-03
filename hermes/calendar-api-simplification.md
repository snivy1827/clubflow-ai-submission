# Calendar API 簡化流程（參賽版草稿）

2026-12-03 已實測工作筆電 `owner` 的既有 `club` 帳號可透過 API 讀取指定社團日曆及未來七天活動，不需開啟瀏覽器。參賽版可省去開 Chrome、切 Google 帳號、尋找日曆和從畫面抄錄活動的步驟。

日曆讀取層已實作於 [calendar_api/](calendar_api/README.md)，獨立 venv 的24項合成測試、命令列示範及同份程式的 Google API 唯讀實測均通過。測試環境為獨立 Python 程式，未建立或修改 Hermes profile；正式技能、設定與排程維持原狀。同日另完成一次需人工開啟 Discord、逐步核准的合成整段測試；未安裝正式技能或排程。

## 參賽版流程

1. 使用獨立測試 profile 的測試 Google 帳號。先以 `calendarList.list` 取得完整分頁，確認日曆身分、時區與讀取權限，選定明確的 `calendarId`；`primary` 不代表社團日曆。
2. 以台灣時間記錄本次查詢起點與七天後終點，呼叫 `events.list`，設定 `singleEvents=true`、`orderBy=startTime`、`showDeleted=false`，讀完所有 `nextPageToken`。Google 的時間條件可能包含跨過區間起點的活動，後續仍須依原規則判斷活動日期與截止。
3. 只保留標題含「社課」且可對應測試身分組的活動；排除一般社辦借用。必要欄位為標題、起訖、地點、狀態及可追溯識別。重複活動須使用展開後的個別場次，全天活動與缺漏欄位交由人工確認。
4. 套用原有規則：社課前五個日曆日開放，前一日台灣20:00截止；尚未開放就略過，過期不補發，變更或取消須人工檢視。沒有符合活動是合法空結果；API 失敗不可當成沒有活動。
5. 由 Hermes 在 Discord 桌面版核對伺服器、頻道及「日期＋身分組」既有公告。找到重複或先前送出結果不明時，先讀回，避免重送。
6. 只在另行確認的測試範圍操作 `/sign create`，逐欄核對並只送出一次；讀回公開公告與 bot 記錄編號，才算建立成功。這份文件不授權任何正式發文。

```mermaid
flowchart LR
  A[指定 Calendar API] --> B[完整分頁與重複活動展開]
  B --> C[社課、身分組與發文窗口]
  C --> D[Discord GUI 查重及表單核對]
  D --> E[原 bot 建立簽到]
  E --> F[公告與記錄編號讀回]
```

## 已驗證範圍

日曆清單與活動查詢皆 HTTP 200，完整讀到3本日曆及指定日曆的3筆七天活動，其中2筆社課、1筆社辦借用。指定社團日曆並非主日曆；時區為 `Asia/Taipei`。查核全程未開瀏覽器或 Discord，權杖僅在記憶體刷新，權杖檔案內容、大小及修改時間比對未變。正常 Hermes 工作階段與工具紀錄仍有保存。

可分享證據見 [唯讀查核紀錄](../evidence/calendar-api-check-2026-12-03.json)，只放去識別結果；實際帳號、日曆ID、活動標題與成員資料不放參賽 repo。

## 驗收進度

- 日曆讀取層已在獨立環境完成；owner 原有 wrapper 未改動。新程式完整追蹤日曆與活動分頁、保留個別重複場次、依社課與發文窗口產生候選。所有候選仍需 Discord 查重，且 `execution_permitted=false`。
- 合成測試已涵蓋兩頁以上、跨月／跨年、重複社課、全天活動、缺少地點／身分組、一般借用、取消活動、過期、API 失敗及分頁迴圈；實際結果見 [程式驗收紀錄](../evidence/calendar-adapter-validation-2026-12-03.json)。
- 另以獨立私人測試日曆的2筆合成活動，經相同讀取器產生1筆社課候選；owner 在既有測試間建立1筆僅本人為對象、明確選取 `record_points=False`、`mention_targets=False`的公告，日期、時間、地點及截止均讀回正確。批次首次搜尋0筆，建立後搜尋1筆並略過再建；詳見[合成整段驗收](../evidence/calendar-discord-e2e-2026-12-03.json)。即使選取 False，公告仍顯示本人 @名稱，是否觸發通知未驗證。這是批次標記的流程查重，尚未驗證一般日期＋身分組查重或 bot 後端冪等。
- 此次需人工先開啟 Discord、Codex逐項審核動作，不代表無人值守或排程驗收。測試公告與測試日曆保留；未點簽到、取消或刪除。對外展示影片與可重建環境仍待準備。

日曆讀取可不依賴 Chrome；Discord 簽到仍需可操作的桌面。這次沒有實作背景化 Discord API、鎖屏操作或正式排程遷移，也沒有為了參賽複製整個 Hermes 框架。

官方 API 參考：[CalendarList.list](https://developers.google.com/workspace/calendar/api/v3/reference/calendarList/list)、[Events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list)。
