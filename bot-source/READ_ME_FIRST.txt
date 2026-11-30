Focused source-review subset

Source: the owner's private DC-Discord-Bot repository, fixed commit listed in provenance.
This directory is a code reference, not the complete launchable application. It omits the
production bot.py entrypoint, deployment files, real environment and runtime data.
Do not assume that installing the dependency reference alone creates a runnable demo.

Read cogs/task_detect.py for local filtering, the Groq request, structured analysis,
candidate handling and rule fallback. Read cogs/task.py and task_workflow.py for human
review/task tracking. Read cogs/sign.py for /sign create, attendance state and settlement.
db.py and dm_audit.py are included because those modules depend on them.

Three deployment-specific ID defaults were neutralized in these draft copies.
Every copy has a review header; source hashes and exact edit descriptions are recorded
in provenance/source-manifest.json. No upstream or deployed file was changed.

The existing code can send DMs and audit their contents to its configured management
channel during a real run. Any future demo must use synthetic users, test-only channels
and an agreed scope; no such messages were sent while preparing this draft.

Use docs/TRY_IT.md for the review walkthrough and later test-environment plan.
