# ClubFlow AI

**AI-assisted task management and attendance workflows for student clubs.**

Working title · private submission repository · prepared on 2026-11-30 · not yet submitted

Student-club work is often distributed across chat messages, calendars and attendance posts. ClubFlow AI brings two existing workflows into one project: a custom Discord bot that uses an LLM to identify actionable tasks, and a club-specific Hermes workflow that operates the attendance interface through the desktop.

## Two workflows

### 1. From conversation to a reviewed task

The custom Python bot uses local signals to select relevant conversation context, then requests structured task analysis from a Groq-hosted model. The analysis distinguishes new work, changes to existing tasks, follow-ups and discussion. An administrator can review and correct a candidate before it becomes a formal task.

The source snapshot defaults to `llama-3.1-8b-instant`; the deployed model and successful model responses still need to be captured for the demo. A rule-based fallback exists, so a visible task candidate alone is not proof of a successful LLM call.

### 2. From a class calendar to attendance

A customized Hermes workflow reads a designated club calendar in Chrome, identifies eligible classes and their target groups, checks whether attendance already exists, and uses the Discord desktop application's `/sign create` interface. The custom bot owns the resulting attendance record.

The workflow includes timing rules, duplicate checks, field-by-field verification and a Windows desktop helper. It uses **GUI interaction**, rather than a claimed direct HTTP, CLI or MCP integration with the bot.

```mermaid
flowchart LR
  A[Club conversation] --> B[Local signal filter]
  B --> C[Groq language model]
  C --> D[Task candidate]
  D --> E[Administrator review]
  E --> F[Custom Discord bot task workflow]
  G[Club calendar in Chrome] --> H[Hermes with club attendance rules]
  H --> I[Discord GUI: /sign create]
  I --> J[Custom bot attendance record]
```

## What this draft contains

| Directory | Contents |
|---|---|
| `bot-source/` | Relevant bot modules with deployment-specific IDs removed; source-review subset |
| `hermes/` | Club attendance workflow, helper and test references, configuration specification |
| `demo/` | Synthetic task and attendance scenarios, with expected outcomes |
| `evidence/` | Source-based evidence and validation boundaries |
| `submission/` | English Devpost draft, proposed demo script and readiness checklist |
| `docs/` | Architecture, contribution statement, setup plan, GitHub packaging and Chinese overview |
| `provenance/` | Source hashes and recorded edits to the draft copies |

## Review and try it

Start with [the walkthrough](docs/TRY_IT.md), [the demo scenarios](demo/README.md) and [the evidence ledger](evidence/README.md).

This is a **submission-materials and source-review draft**. The bot subset omits the original process entrypoint; the Hermes helper references have disabled execution entrypoints; the job specification is not an installable cron export. A separately configured test environment and recorded demonstration are still pending. There is no live demo URL or video link to claim at this stage.

## Evidence available now

- Bot task-detection, task workflow and attendance source reviewed at a fixed repository commit.
- Owner-exported Hermes attendance skill, Windows helper and test-reference files.
- Historical reports describing two scheduler-driven attendance tests on 2026-11-29, including creation, readback and cancellation.
- Archive and source-copy integrity checks. Historical screenshots are not included and have not been independently re-inspected in this review.

These are separate from live product validation. No production flow was executed while preparing this draft. See [the readiness checklist](submission/READINESS_CHECKLIST.txt).

## Scope

The submitted concept covers AI task management and class attendance. A question bank, general club Q&A, social-media forwarding, service monitoring, games and live voice transcription are outside this draft's feature claims.

## Contributions and dependencies

The project owner's contribution includes identifying club needs, defining rules and review boundaries, making workflow decisions, and collaborating with AI tools on implementation and verification. Precise authorship and event-period changes remain to be checked against version records.

Hermes Agent, the model providers, Discord, Google Calendar and the Python libraries are third-party components. We do not claim to have developed the Hermes framework. See [contributions](docs/CONTRIBUTIONS.md) and [third-party notices](THIRD_PARTY_NOTICES.txt).

Hermes upstream: [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent). Only the project-specific materials belong in this project's `hermes/` directory; copying the framework itself is unnecessary.

## Event and release status

The target event is [Build Your First AI App](https://build-your-first-ai-app.devpost.com/). Its published rules permit credited third-party components. Whether this particular pre-existing project can be extended and entered has not yet been explicitly confirmed by the organizer.

This is a private repository for the competition version. It has not been made public, registered or submitted to the hackathon. It does not grant permission to operate a real club, calendar or Discord server.
