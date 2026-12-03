# Review and test-environment plan

## Review without running anything

1. Read the root README and `docs/CONTRIBUTIONS.md`.
2. Follow `bot-source/READ_ME_FIRST.txt` to inspect the AI request, candidate review and attendance modules.
3. Read `hermes/attendance-workflow.txt`, `hermes/job-spec.example.json` and the helper references.
4. Walk through the synthetic cases in `demo/` and compare the intended outcomes with the source.
5. Read `evidence/README.md` to distinguish source inspection, historical reports and pending live verification.

This review path makes no network requests and does not start a bot, a model call or a scheduled job.

## Run the Calendar adapter in isolation

Follow [the adapter guide](../hermes/calendar_api/README.md) to create a standalone Python environment and run its synthetic HTTP tests and CLI. No real credentials, Hermes installation or Discord server are needed for this reproducible read-and-plan demonstration. Live read-only access was verified separately with existing authorization; no formal profile was cloned or installed.

## A complete runnable demo is a separate preparation step

The bot source here is a focused subset, not the full application's launchable repository. The Hermes references retain disabled entrypoints and placeholders. No installation command in this draft should be taken to promise an already validated end-to-end setup.

For a future demo, prepare a separate test Discord application/server, a test calendar, synthetic users/roles and a separate data directory. Use the original application's compatible environment and only the intended source version. Configure test-only IDs and the model through the tester's own secure configuration.

`bot-source/.env.example` records relevant variable names and intended placeholder values. Its zero IDs and blank key values are not usable credentials or targets. Do not copy it over a production configuration.

For Hermes, use a separate test profile with the actual supported computer-use tooling and a recorded runtime version. Translate the reference specification into the runtime's supported configuration, keep the schedule disabled, and check the complete user-approved test workflow before any automated run.

The historical workflow references Chrome and the Discord desktop app. The implemented API-read adapter removes Chrome Calendar reading; Discord GUI steps still require an unlocked interactive Windows desktop. Calendar-only access was verified separately on 2026-12-03; the combined adaptation still needs implementation and testing. It does not claim operation through a locked screen or guaranteed unattended reliability.

## What a tester must demonstrate

- A task candidate produced by a successful model response, followed by administrator review and the resulting task.
- At least one negative or ambiguous task example that is handled appropriately.
- An eligible calendar event with date, role and deadline calculations.
- Duplicate checking, Discord field verification and the bot's created attendance record.
- When permitted, cancellation of the exact test record and confirmation of the result.

A real Calendar account was used only for a read-only smoke test with protected files unchanged. Creating Discord messages or attendance records, calling the task model, enabling a schedule or recording real screens were not performed by this preparation. They require the separately agreed test scope.

## Reviewer access

Source repository access, a live-demo URL, a demo video and presentation-safe evidence have not yet been supplied. The event's final submission form may contain additional fields; check it before submitting.
