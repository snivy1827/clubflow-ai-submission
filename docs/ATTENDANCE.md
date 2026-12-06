# 社課簽到使用指南

## 準備

- 可讀取社課活動的 Google Calendar 帳號，以及明確的日曆 ID。
- 若要由代理操作，需已安裝 Hermes 與可用的電腦操作工具；也可由管理員手動接續 Discord 步驟。
- 已部署簽到模組的 Discord bot、公告頻道及目標身分組。
- 可操作且未鎖定的 Windows 桌面，供 Discord 表單操作。

日曆以 API 讀取，不需要開啟 Chrome；Discord 的查重與建立仍在桌面 App 完成。

## 1. 設定日曆規則

依照 [Calendar 設定指南](../hermes/calendar_api/README.md) 建立私人設定檔。活動標題需包含「社課」，結尾使用設定中的身分組名稱，例如：

```text
基礎社課 @甲班
合班社課 @甲班 @乙班
```

填入活動起訖時間與地點。使用 `location_aliases` 統一教室名稱，或在各身分組設定 `default_location`。

## 2. 讀取候選

自行安裝者先依 [本機 Google 授權](LOCAL_CALENDAR.md) 登入一次，之後執行：

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/local_auth.py read --config private/calendar-config.json
```

這個讀取步驟不開瀏覽器，不讀取 Hermes 原有憑證。若執行環境已有安全提供的短效 token，也可沿用原本入口：

```powershell
.\.venv\Scripts\python.exe -B hermes/calendar_api/reader.py --mode live --config private/calendar-config.json
```

使用 `reader.py --mode live` 時，執行端需預先安全提供 `CLUBFLOW_CALENDAR_ACCESS_TOKEN`。完整 JSON 含本次活動與識別資料，應留在自己的受控環境。

將結果交給 Hermes，依 `plans[].decision` 判斷下一步：

| 結果 | 下一步 |
|---|---|
| `candidate_pending_discord_check` | 核對活動，再到 Discord 搜尋同日期、同身分組的既有公告 |
| `skip_before_opening` | 尚未到發文時間，略過 |
| `skip_after_deadline` | 已截止，略過 |
| `skip_non_class`、`skip_unmapped_group` | 非指定社課，略過 |
| `skip_outside_query_window` | 不在本次有效時間範圍，略過 |
| `review_*` | 請管理員確認後再處理 |

僅採用 `ok=true` 且 `pagination_complete=true` 的完整結果。`execution_permitted=false` 表示讀取器只準備資料；實際發文須依管理員指定的操作範圍執行。

## 3. 在 Discord 建立簽到

1. 確認伺服器與公告頻道，搜尋同日期、同身分組；已存在就略過。
2. 使用 `/sign create`，選擇 `channel`，填入 `deadline`，並至少指定一個 `target_role` 或 `target_user`。
3. 依需要選擇 `record_points`、`point_delta` 與 `mention_targets`。點數是社團對未按時回覆者的管理記點；按時回覆「會到」或「請假」都算已回覆。
4. 在表單填入標題，以及活動日期、時間、地點。
5. 核對所有欄位後提交一次，讀回公開公告、截止時間與 bot 回覆的簽到編號。

預設社課發文窗口為課前五個日曆日 00:00 起，截止為課前一日台灣時間 20:00；可在 Calendar 設定檔的 `rules` 調整。以程式輸出的 `rules`、`opening`、`deadline` 為準，詳見 [社團記點與客製化](CUSTOMIZATION.md)。

內文格式：

```text
日期：M/D（週X）
時間：HHMM-HHMM
地點：教室名稱
```

若送出結果不明，先查找公告，不直接重送。需要取消時，由管理員使用 `/sign cancel event_id:<實際編號>`，並核對取消結果。

## 4. 讓 Hermes 執行

先依 [Hermes 官方安裝說明](https://github.com/NousResearch/hermes-agent) 安裝與確認可用的電腦操作工具，再將 [clubflow-attendance](../hermes/skills/clubflow-attendance/SKILL.md) 所在資料夾複製到自己選定 profile 的 `skills/` 目錄。不同 Hermes 版本的 profile 位置可能不同；使用執行端顯示的實際路徑，不覆寫別的 profile。讓 Hermes 載入該技能，提供本機 repo、Python、私人設定檔的絕對路徑、授權方式及本次 Discord 目標。本機授權模式只需提供 token 檔路徑，不提供內容。

給 Hermes 明確的日曆、頻道、身分組及發文範圍，例如：

> 以 Calendar API 讀取指定社團日曆未來七天的活動，依甲班與乙班規則整理候選。先列出活動、地點與截止時間，等我確認後再於測試頻道查重及建立簽到。不要開啟瀏覽器。

初次測試可使用合成活動、測試頻道及本人 `target_user`，明確選取 `record_points=False`、`mention_targets=False`。公告可能仍顯示對象名稱，且 bot 的提醒流程可能私訊目標；測試對象應限制為自己。

排程由自己的 Hermes 執行環境管理。本 repo 的指令不會自動建立或啟用排程。
