# ClubFlow AI: conversations into accountable action

ClubFlow AI connects two everyday student-club workflows: turning Discord conversations into reviewed tasks, and turning Google Calendar classes into Discord attendance posts.

## The problem

Club work starts in chat: someone suggests a poster, changes a deadline, or asks another member to help. A message can look like an assignment before the group has actually agreed on it. Meanwhile, class information lives in a calendar and must be copied into announcements with the right audience and reply deadline.

The application keeps work in the club's existing Discord space while giving officers a clear place to confirm decisions and members a clear place to respond.

## AI task workflow

Relevant messages from a configured channel are analyzed by a model served through Groq. The application proposes a task title, possible owner, deadline, and work description. An officer reviews or edits the proposal before creating a task in the forum.

The owner accepts the task and submits completed work; authorized reviewers approve it or request changes. Ordinary tasks and workflow steps have separate configurable review policies: creator, creator or administrator, or creator or designated roles. Manual tasks and multi-step workflows remain available. Disabled or failed model calls can use rules, with human review retained.

## Calendar attendance workflow

A read-only Google Calendar API reader retrieves the next seven days by default, maps class groups and location names, and calculates posting windows. Default class posting opens five calendar days before the event; replies close at 20:00 Taipei time the day before. The query range, opening date/time, and deadline date/time are configuration values. Invocation frequency belongs to the installer's execution environment.

An operator or the optional Hermes attendance skill searches Discord for the same date and group before creating a post. After posting, the announcement, deadline, audience, and attendance ID are read back. Members respond using buttons and can change their response without creating an additional person in the list.

The API reader prepares candidates. It does not search Discord or post announcements by itself. Conflicts, missing information, and rescheduled classes require review. Existing Discord announcements also need review when a calendar event is cancelled or changed.

Optional club management points record missed reply deadlines. Each announcement can disable points or choose an amount; both timely attending and absent replies count as responses. Trial commands keep points disabled. These are response records, not proof of physical attendance. See [customization](CUSTOMIZATION.md) for installation settings.

![Task and attendance workflows](../assets/workflows.png)

## What is included

- A standalone Python bot with task, workflow, detection, and attendance modules.
- Discord server setup, private SQLite state, and optional self-scoped member demo commands.
- A Calendar API reader, reproducible synthetic fixtures, and local Google authorization helper.
- A Hermes attendance skill for a compatible desktop environment.
- English and Traditional Chinese entry guides, detailed setup instructions, and optional web OAuth/gateway deployment components.

The local Google helper supports explicit first consent followed by API reads, so personal installation does not require a public website. The first login still needs a browser, and expired or revoked consent may require signing in again.

![Reproducible offline calendar example](../assets/calendar-fixture.png)

The calendar image is generated from the actual synthetic CLI output at a fixed reference date. It is a reproducible offline example, separate from live Google or Discord operation.

## Architecture and contributions

Python, discord.py, and SQLite supply the application runtime and state. Groq supplies model inference; Google supplies the Calendar API. Hermes Agent supplies the optional third-party agent and desktop-tool framework.

The project extends the author's existing Discord club bot. The author's work defines the club requirements, review rules, task and attendance workflows, calendar integration, installation entry points, and attendance skill. Codex and other AI assistance were used to implement, refine, test, and document the application. Upstream frameworks and pretrained models retain their own authorship and licenses; see [third-party notices](../THIRD_PARTY_NOTICES.txt).

## Install and use

Start with the [English setup guide](../README.en.md) or [繁體中文指南](../README.md). The key-free local demo runs without Discord, Google, or model credentials. A connected installation uses the installer's own Discord application and service accounts.

There is no always-on public trial service included with the repository. A deployment owner can choose to run a dedicated visitor sandbox; ordinary participants use that installed bot without creating their own bot or receiving administrator permissions.

The Discord UI and class-title examples use Traditional Chinese. Class rules currently target Asia/Taipei. Calendar information is read-only, while confirmed details and participant responses can appear in shared Discord posts. Only use information appropriate for the intended audience.
