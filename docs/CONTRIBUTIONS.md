# Contributions and prior work

## Project owner

The project grew out of student-club administration. The owner's contribution includes identifying needs, specifying role and attendance rules, deciding task-review behavior, choosing scope and tradeoffs, and supplying feedback and verification in collaboration with AI tools.

This wording is based on the owner's confirmed project history. File location or an `author: Hermes Agent` tag alone is not proof of who authored each line. Specific changes and event-period contributions still require a final owner review.

## Custom bot

The source snapshot comes from the owner's private `DC-Discord-Bot` repository at commit `dbad3b0d0a6a13197f917fc5edcf18fc6186804d`, dated 2026-11-24. Relevant task detection, task workflow, attendance and support modules are included as a source-review subset.

The LLM integration uses the Groq service and a configurable hosted model. It is application integration, not a claim that the owner trained the underlying model.

## Hermes attendance workflow

The owner export contains club-specific attendance rules, a GUI workflow, Windows desktop checks, a helper and a test reference. The Hermes framework, its scheduler and computer-use tooling are third-party components. Other AI handoff material was an input to the process and must not be described as entirely original owner work.

## Calendar read adapter added on 2026-12-03

At the owner's request, Codex implemented `hermes/calendar_api/` in the separate competition repository. This new application code covers read-only Calendar HTTP access, pagination, explicit calendar selection, class/timing candidates and isolated tests. The synthetic tests and a live read-only smoke exercised the same reader source. The owner supplied the project constraints and club workflow. This is AI-assisted implementation, not a claim of handwritten code or a new Hermes framework. No formal profile, bot or schedule was modified.

## AI-assisted preparation

Codex reviewed the supplied repository snapshot and owner export, selected the two workflows, prepared this draft, made synthetic scenarios and documented source edits. Those activities did not change the production systems or independently rerun the historical product tests.

The draft does not claim that all underlying work was completed during the hackathon. The initial preparation added documentation, a redacted source subset, a demonstration plan and provenance records. On 2026-12-03 the separate Calendar read-and-plan adapter was implemented and tested; no new feature was deployed to production.

## Prior-work disclosure to complete

| Period | What can be stated now | Still to establish |
|---|---|---|
| Before this draft | An existing bot and club workflows already existed | Exact feature dates and versions |
| Source snapshot | Bot code reviewed at a 2026-11-24 commit | Relation to the live deployment |
| Historical report | Two scheduler-driven attendance tests were reported on 2026-11-29 | Original image review and presentation permission |
| 2026-11-30 preparation | Submission materials and reference package prepared | Any later product changes, only after they occur |

Organizer acceptance of extending the pre-existing project is still pending. No work has been submitted under a claim of starting from scratch.
