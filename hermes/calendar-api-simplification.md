# Calendar API 簡化流程（參賽版草稿）

2026-12-03 已實測工作筆電 `owner` 的既有 `club` 帳號可透過 API 讀取指定社團日曆及未來七天活動，不需開啟瀏覽器。參賽版可省去開 Chrome、切 Google 帳號、尋找日曆和從畫面抄錄活動的步驟。

本文件只整理改版設計。正式技能、設定與排程維持原狀；尚未把這個設計裝入測試 profile，亦未完成 API 到 Discord 的整段測試。

## 建議流程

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

## 還要補的驗收

- 在獨立測試 profile 實作 API 讀取；目前 owner 的 `google_api.py calendar list` 已支援帳號及日曆選擇，但只處理一次回應，尚未涵蓋完整分頁與日曆清單識別。這次查核另外完整追完分頁，沒有修改它。
- 使用合成活動測試：兩頁以上、跨月日期、重複社課、全天活動、缺少地點／身分組、一般借用、取消活動、過期及 API 失敗；預期結果與實際結果分開保存。
- 在測試 Discord 完成查重、身分組、截止、送出與讀回驗證，再錄製去識別展示。Calendar API 成功不代表這些步驟已通過。

日曆讀取可不依賴 Chrome；Discord 簽到仍需可操作的桌面。這次沒有實作背景化 Discord API、鎖屏操作或正式排程遷移，也沒有為了參賽複製整個 Hermes 框架。

官方 API 參考：[CalendarList.list](https://developers.google.com/workspace/calendar/api/v3/reference/calendarList/list)、[Events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list)。
