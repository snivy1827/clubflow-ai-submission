# Evidence ledger

## Directly reviewed here

- Relevant bot source at commit `dbad3b0d0a6a13197f917fc5edcf18fc6186804d`.
- The owner-provided shareable archive and its declared file checksums.
- Selected owner attendance workflow, helper, test-reference and historical-report text.
- Static integrity and syntax/format checks listed in `package-validation.json`.

## New read-only Calendar check — 2026-12-03

An authenticated session in the work laptop's owner profile used its existing club account to call Google Calendar API. The tool result reported HTTP 200 for calendarList.list (three calendars, one complete page) and events.list (three events, one complete page) for the intended non-primary club calendar. The seven-day query used Asia/Taipei. Two results were classes; one was a room booking and must be excluded by class selection.

The reviewed execution code refreshed credentials only in memory, blocked application file writes and subprocess launches during the Google calls, disabled bytecode/discovery-cache writes, and compared token content, size and mtime before and after. The token file was unchanged. Normal Hermes session/tool records were still retained. No browser, Discord action, configuration edit or schedule run was performed by the check.

Only sanitized facts are included in [the read-check record](calendar-api-check-2026-12-03.json); private calendar names/IDs, member names, event titles and credentials are omitted. This is read capability evidence, not an implemented or verified API-to-attendance workflow.

## Reported historical evidence

The owner materials describe two scheduler-driven tests on 2026-11-29, covering attendance creation, public readback and cancellation. They identify supporting images retained on the owner machine. Those original images are not in this package and were not independently visually re-inspected during this preparation.

The owner report states that 28 of 29 selected source files had identical whole-file hashes before and after the export. The cron file differed as runtime fields advanced, while the normalized definitions for three long-term club jobs matched. The private before/after inventory was not supplied, so this remains an execution-side report rather than an independent source-state audit.

## Implemented Calendar adapter

The separate competition adapter in `hermes/calendar_api/` passed 24 synthetic HTTP/rule tests in a fresh Python venv plus a fixture CLI demonstration. The same LF-normalized reader source also passed a live Google API smoke in isolated Python mode from the work laptop's Temp directory. That test used the previously authorized club account only in memory; it did not copy credentials, install a Hermes profile or modify formal settings. Protected file content/size/mtime and cron JSON content matched before and after. See [the sanitized validation record](calendar-adapter-validation-2026-12-03.json).

The live output contained three events: one class after its deadline, one non-class room booking and one candidate still requiring Discord duplicate checking. No Discord operation or schedule ran. Temporary test-source files were staged outside formal profiles; normal gateway access records may be retained.

## Supervised synthetic API-to-Discord test — 2026-12-03

A separate private test calendar contained two synthetic events. The same reader produced one eligible class and skipped the room booking. After the user manually opened Discord, Hermes owner operated the existing bot in the authorized test room with individually reviewed one-time approvals. The first unique batch search had no results; one self-targeted attendance was submitted with `record_points=False` and `mention_targets=False` explicitly selected. The public announcement, deadline and bot record confirmation were independently visually reviewed. A second batch search found the single announcement and no further create was made. Despite the false mention option, the announcement visibly contains the operator’s @display name; notification delivery was not verified, so no notification-free outcome is claimed.

See [the sanitized E2E record](calendar-discord-e2e-2026-12-03.json). This validates one interactive execution, not date/group-wide deduplication, bot backend idempotency or unattended scheduling. Test calendar/events and the announcement remain for owner review; no response or cancellation was performed. Raw screenshots and tool logs contain private context and are excluded.

## Not yet demonstrated by this package

- A newly verified successful model call and the resulting task-confirmation flow.
- A presentation-safe recording or independently reproducible complete installation.
- Reliable unattended or locked-screen operation.
- The exact current model, framework revision, production deployment or external account health.
- Measured time savings, adoption, scale or learning outcomes.

The synthetic cases in `demo/` have expected outcomes, not observed product results. No screenshot, success log, user metric or model response has been fabricated to fill a missing result.
