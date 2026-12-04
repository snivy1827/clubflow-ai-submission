# Hermes 與 Calendar 使用入口

`calendar_api/` 提供只使用 Python 標準函式庫的核心 Calendar 讀取器，以及使用 Google Auth 套件的本機授權工具。可先獨立執行合成示範，再依 [本機授權指南](../docs/LOCAL_CALENDAR.md) 使用自己的 Google 日曆，或接入已有授權的執行環境。

1. 按 [Calendar API 指南](calendar_api/README.md) 設定日曆、身分組與地點規則。
2. 取得完整候選 JSON，讓 Hermes 依 `decision` 判斷下一步。
3. 按 [簽到指南](../docs/ATTENDANCE.md) 在 Discord 查重、填表與讀回。

`skills/clubflow-attendance/` 提供可放入自己 profile 的操作技能；使用前須提供本機路徑、既有授權與本次發文範圍，詳見簽到指南。

日曆使用 API；Discord 使用桌面介面。Hermes 安裝、Google 授權及排程由自己的執行環境管理，這個目錄不包含個人 profile 或憑證。
