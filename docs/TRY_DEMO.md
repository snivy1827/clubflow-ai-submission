# 在自己的伺服器開放訪客試玩

這是自行部署後可選的功能，不代表此 repo 附帶已上線的公開服務。主要功能也可依 [展示操作指南](DEMO.md) 使用。

由作品提供者準備專用試玩伺服器與在線 bot。訪客只需自己的 Discord 帳號及邀請連結，不需建立伺服器、取得管理員權限、安裝 Python 或提供金鑰。

## 在試玩伺服器操作

加入後開啟 `#clubflow-chat`，輸入 `/try help`。

| 指令 | 體驗內容 |
|---|---|
| `/try connect_calendar` | 授權自己的 Google，選擇日曆與可公開的測試活動 |
| `/try sign source:google` | 以自己確認的 Google 活動建立本人簽到 |
| `/try calendar` | 看合成 Calendar API 如何整理日期、地點與截止時間 |
| `/try sign` | 建立只指定你本人的合成簽到，前往公告按回覆 |
| `/try task` | 建立由你自己負責的合成任務，依貼文按鈕確認、提交及驗收 |
| `/try finish` | 結束你自己的試玩簽到 |
| `/try disconnect_calendar` | 清除自己的暫存日曆連線 |

每位訪客的未結束試玩項目會先查重；重複執行會回傳原項目。所有試玩操作限制在提供者設定的伺服器與頻道，無法指定其他使用者、其他伺服器或取消他人的簽到。

`/try calendar` 及未指定來源的 `/try sign` 使用合成 HTTP API。要測自己的日曆，請依 [Google Calendar 使用說明](GOOGLE_CALENDAR.md) 完成授權；提供者須先設定專用 OAuth 應用及 HTTPS 入口。試玩簽到不記點；名稱及確認的活動資訊會顯示於公告，任務或未回覆簽到也可能私訊本人。

原本的 `/task create`、`/sign create` 等管理指令仍需管理員權限。試玩指令不會授予 Discord 管理權限。

## 由提供者開放試玩

先按 [安裝指南](INSTALL.md) 在專用測試伺服器完成 setup。將自己的 `private/.env` 設為：

```dotenv
CLUBFLOW_REVIEWER_DEMO=true
```

啟動／重新啟動這個測試 bot，再以一般成員帳號確認 `/try help` 與上述操作。預設為 `false`，只有提供者明確啟用的測試版會註冊這組指令。

將該伺服器的邀請連結及本頁提供給訪客。邀請連結有效、bot 持續在線且一般成員權限已驗證後，才作為可用的試玩入口；本頁不會自動建立邀請或代管服務。
