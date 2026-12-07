# ClubFlow AI

[繁體中文](README.md)

![ClubFlow AI: chat to tasks, calendar to attendance](assets/cover.png)

[Project overview and workflow diagrams](docs/PROJECT.md)

**Turn club conversations into trackable tasks, and calendar classes into Discord attendance posts.**

[Watch the demo without signing in](https://share.descript.com/view/YrPHPQpblj6). English narration and bilingual subtitles cover AI tasks, attendance, club management points, and configurable rules. The video sequences real Discord UI still captures; the Calendar segment uses clearly labeled synthetic API data.

Club officers discuss work in Discord, but owners, deadlines, and progress get buried in messages. Class events live in Google Calendar while attendance is handled separately. ClubFlow connects these workflows and keeps people in control of task creation and attendance posting.

## What it does

| Workflow | Experience |
|---|---|
| AI task proposals | A model served by Groq analyzes relevant chat context and proposes a task, owner, and deadline. An officer reviews or edits it before creating the task. |
| Task delivery | The owner accepts and submits work in a forum post; authorized reviewers approve it or request changes. Review permissions are configurable for ordinary tasks and workflows separately. |
| Calendar rules | A read-only Google Calendar API reader retrieves the next seven days by default, maps class groups and locations, and calculates configurable opening and reply deadlines. |
| Attendance | An operator or an optional Hermes skill searches Discord for an existing post, creates attendance when appropriate, and verifies the published post. Members respond using buttons. |

AI is used for language analysis. Calendar filtering and date calculations use code. The reader does not post to Discord or search Discord by itself. The included Hermes skill supplies an optional agent workflow through the Discord desktop UI.

## Club management points and customization

Points are club management records for missing a reply deadline. For each `/sign create` announcement, `record_points` controls whether points are recorded and `point_delta` sets the amount. Both timely “attending” and “absent” responses count as replies. These buttons collect attendance intentions; actual presence requires a separate check. Trial commands keep points disabled.

Calendar JSON settings accept a `rules` object:

```json
"rules": {
  "query_days": 7,
  "posting_days_before": 5,
  "posting_time": "00:00",
  "deadline_days_before": 1,
  "deadline_time": "20:00"
}
```

Times use `Asia/Taipei` and `HH:MM`. Opening is inclusive; the deadline is exclusive. The reader returns the effective rules and calculated dates. [An alternative configuration](hermes/calendar_api/config.custom.example.json) reads 14 days, opens three calendar days before class at 09:30, and closes on the class date at 12:00. Each invocation performs one read; execution frequency belongs to your own scheduler. This repository does not enable a schedule.

In your private `.env`, set `TASK_REVIEW_POLICY` and `WORKFLOW_REVIEW_POLICY` independently. Choices are `creator`, `creator_or_admin` (Discord Manage Server permission), or `creator_or_role`. The last option requires comma-separated IDs in `TASK_REVIEW_ROLE_IDS` or `WORKFLOW_REVIEW_ROLE_IDS`. The creator remains eligible in all three modes; admin permission alone does not grant review in role mode. Defaults are `creator_or_admin` for ordinary tasks and `creator` for workflows. Approval and return-for-changes use the same rule. Restart your installation after changing these settings; they also apply to its existing actionable tasks.

See the [customization guide](docs/CUSTOMIZATION.md) for validation limits, point settings, and a reproducible example. The web OAuth visitor flow separately uses the selected event's start as its deadline; the club Calendar rules apply to the reader and its optional Hermes workflow.

## Run a local demo without accounts or keys

Use Git and Python 3.12. These commands are for Windows PowerShell:

```powershell
git clone https://github.com/snivy1827/clubflow-ai-submission.git
cd clubflow-ai-submission
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -B bot-source/bot.py offline-check
.\.venv\Scripts\python.exe -B hermes/calendar_api/reader.py --config hermes/calendar_api/config.example.json --now 2026-12-01T09:00:00+08:00
```

The public repository can be cloned without a GitHub account. On macOS/Linux replace the Python executable path with `.venv/bin/python`.

The bot check should return `ok: true` and `cases_passed: 14`. The calendar example should return `ok: true`, `mode: fixture`, and `pagination_complete: true`, with a class candidate pending a Discord duplicate check. The fixed date makes the synthetic example reproducible. These demos do not connect to Discord, Google, or a model.

## Install your own Discord bot

1. Create your own application in the [Discord Developer Portal](https://discord.com/developers/applications). Record its Application ID and bot token. Under Bot → Privileged Gateway Intents, enable Server Members Intent and Message Content Intent, then save.
2. Prepare a dedicated server you can manage and record its server ID. Enable Community in that server so forum channels are available. See [Discord's forum documentation](https://support.discord.com/hc/en-us/articles/6208479917079-Forum-Channels-FAQ).
3. Create a private settings file:

   ```powershell
   New-Item -ItemType Directory -Force private
   Copy-Item bot-source/.env.example private/.env
   ```

4. Edit it in your own editor. Set `DISCORD_TOKEN`, `DISCORD_APPLICATION_ID`, and `GUILD_ID`. Leave Google web OAuth values empty for the basic bot. Keep `CLUBFLOW_REVIEWER_DEMO=false` unless you want the optional member demo commands.
5. Run `doctor` and `invite`, open the generated invite URL, and authorize the bot in the selected server. Then initialize and start it:

   ```powershell
   .\.venv\Scripts\python.exe -B bot-source/bot.py doctor
   .\.venv\Scripts\python.exe -B bot-source/bot.py invite
   .\.venv\Scripts\python.exe -B bot-source/bot.py setup
   .\.venv\Scripts\python.exe -B bot-source/bot.py run
   ```

Setup creates a `ClubFlow Test` category, chat, attendance, task forum, private admin/audit channels, and a participant role. If role assignment is denied, move the bot role above the participant role. Settings and SQLite state are stored under `private/` and separated by application/server IDs. Keep the process running for interactions and reminders; stop with Ctrl+C and reuse `run` next time.

Once `ClubFlow ready` appears, use `/clubflow_status`. Administrators can use `/task create`, `/task workflow`, and `/sign create`. Members can opt into the test attendance role with `/clubflow_join`. Deployment requires permission to add the bot and initialize resources; ordinary participants do not need server administration rights.

## Enable actual AI task analysis

Create your own [Groq API key](https://console.groq.com/keys). In `private/.env`, set `TASK_DETECT_AI_ENABLED=true`, set `GROQ_API_KEY`, and select an available model using `TASK_DETECT_GROQ_MODEL` (default: `openai/gpt-oss-20b`). Check the [provider's current models](https://console.groq.com/docs/models) and your account limits.

Restart your installed bot. In `#clubflow-chat`, post a synthetic assignment mentioning a consenting test member with a future deadline. Copy the message link and use `/taskdetect analyze message_link:<link>`. Review the candidate in the admin channel or via `/taskdetect inbox`, select the owner/category, edit as needed, and confirm creation. The UI uses Traditional Chinese, including:

| Button | Meaning |
|---|---|
| 直接建立 | Create from this candidate |
| 補充／修改後建立 | Edit before creating |
| 確認收到 | Accept task |
| 提交完成 | Submit completed work |
| 驗收完成 | Approve |
| 退回修改 | Request changes |

`/taskdetect status` reports settings; `/taskdetect history` helps inspect the pipeline. Disabled or failed model calls may fall back to rules, so an enabled setting alone does not prove successful inference. Relevant chat is sent to Groq when AI is enabled. Use synthetic content first. Service terms, usage limits, and costs are your own account's responsibility.

## Read your Google Calendar without public hosting

The local helper uses a Desktop OAuth client. It does not need the optional web portal.

1. In your own [Google Cloud project](https://console.cloud.google.com/), enable Google Calendar API and configure the Google Auth platform. Personal Google accounts can use External/Testing with their own account added as a test user.
2. Configure these read-only scopes:

   ```text
   https://www.googleapis.com/auth/calendar.calendarlist.readonly
   https://www.googleapis.com/auth/calendar.events.readonly
   ```

3. Create a **Desktop app** OAuth client and save its downloaded JSON as `private/google-desktop-client.json`. A Web application client cannot be used here.
4. Run the explicit first login on the same computer as your browser:

   ```powershell
   .\.venv\Scripts\python.exe -B hermes/calendar_api/local_auth.py login
   Copy-Item hermes/calendar_api/config.example.json private/calendar-config.json
   ```

5. In `private/calendar-config.json`, replace `calendar_id` with the calendar's actual ID from Google Calendar settings → Integrate calendar. Do not use `primary`. Set your class groups and location mappings. This application's class rules use `Asia/Taipei` calendars and class titles containing `社課` with matching group suffixes, such as `[TEST] 基礎社課 @甲班`.
6. Create that test event three days ahead, 19:00–20:00 Taipei time, with a location. Then run:

   ```powershell
   .\.venv\Scripts\python.exe -B hermes/calendar_api/local_auth.py read --config private/calendar-config.json
   ```

The first login opens a browser and uses a temporary loopback callback. Keep the terminal running until it reports `local_credentials_saved=true`; clicking consent in Google alone does not confirm local storage. The default wait is ten minutes. If needed, use `login --timeout-seconds 1200` (allowed range: 30–1800 seconds). If the command times out or the callback page refuses the connection, run `login` again and complete the newly opened consent page.

Later reads use the API and refresh credentials when possible, without opening a browser. The local token JSON includes a refresh token and is not encrypted; keep it private. `login` refuses to overwrite an existing token file. Failed refreshes require the user to sign in again. Testing-mode credentials are not a promise of indefinite unattended access. See [Google's Desktop OAuth documentation](https://developers.google.com/identity/protocols/oauth2/native-app).

Process only complete results (`ok=true`, `pagination_complete=true`). Classes open for posting five calendar days before the event and close for replies at 20:00 Taipei time the day before. Missing information, rescheduling, or same-day/group conflicts require review. `execution_permitted=false` means the reader has not authorized or performed posting.

## Create attendance from the candidate

Search the intended Discord channel for the same date and group before posting. If it already exists, verify that post and skip creation. Otherwise use `/sign create`, select the target channel, copy the candidate's `deadline`, and choose a target role or user. For an isolated test, target only yourself with `record_points=False` and `mention_targets=False`.

Enter a test title and the event's date, time, and location in the form. Submit once and read back the public post, deadline, target, and attendance ID. Respond as the target member, change your response, and verify the list updates. Repeat the duplicate search to find the same post. Use `/sign cancel event_id:<actual test ID>` to close your test.

Hermes is optional. Install it separately from [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent), with compatible desktop tools. Copy `hermes/skills/clubflow-attendance/` into your selected profile's skills directory, provide absolute paths and an explicit Discord target, and choose either the local credential file path or an existing environment-managed short-lived token. Do not share token contents. The repo does not install Hermes or enable schedules.

## Further guides

The detailed guides are in Traditional Chinese:

- [Installation and troubleshooting](docs/INSTALL.md)
- [Task commands](docs/TASKS.md)
- [Local Google authorization](docs/LOCAL_CALENDAR.md)
- [Calendar rules and API reader](hermes/calendar_api/README.md)
- [Attendance and optional Hermes skill](docs/ATTENDANCE.md)
- [Complete demo sequence](docs/DEMO.md)
- [Optional self-hosted member demo commands](docs/TRY_DEMO.md)
- [Optional multi-user web OAuth deployment](docs/GOOGLE_CALENDAR.md)

This repository does not include an always-on public trial service. Attendance posts may expose names and confirmed event details; task and attendance reminders may send direct messages. Use your own dedicated environment and consenting participants. The API reads calendars; cancellation or rescheduling still requires reviewing existing Discord posts.

## Attribution

This project extends the author's existing Discord club bot. The application work includes task and attendance integration, class rules, Calendar API reading, installation entry points, and the attendance skill, developed with AI assistance. Hermes supplies the third-party agent framework; Groq and its models supply inference. See [third-party notices](THIRD_PARTY_NOTICES.txt).

No unified open-source license has been granted for the entire repository. Installation instructions do not grant redistribution or commercial-use rights; third-party components retain their own licenses.
