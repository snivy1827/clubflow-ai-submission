# GitHub packaging decision

## Recommendation

Use one project repository for the custom bot and the club-specific Hermes attendance materials. Keep the `bot-source/`, `hermes/`, `demo/`, `evidence/` and documentation sections together so a reviewer can understand the two workflows.

You do not need to copy or fork the Hermes framework to claim your own application-level contribution. Credit and link the framework, identify the actual runtime version, and include the configuration, workflow and helper material that you authored or adapted.

Hermes also supports [profile distributions](https://hermes-agent.nousresearch.com/docs/user-guide/profile-distributions): a repository can carry personality, skills, cron and configuration while individual credentials and history remain local. This repository is a reference package, not a tested distribution; it does not contain a `distribution.yaml` that promises a working installation.

## Include

- Relevant custom bot source, its dependencies and an appropriate example configuration.
- The project-specific Hermes attendance workflow, helper and regression-test references.
- A redacted job specification and a test-environment setup guide.
- A contribution statement, third-party notices, source/version records and original-versus-current-work disclosure.
- Synthetic scenarios and evidence that can be shared with reviewers.

## Keep outside the project repository

- The Hermes installation or whole personal profile, credentials, databases, memories and unrelated chat history.
- The original owner export ZIP and private source inventory.
- Real member identifiers, production calendar/server targets or unreviewed screenshots.
- Unrelated monitoring, social forwarding, games, voice reports and the deferred question bank.

The selected bot copies replace three deployment-specific ID defaults with neutral defaults. The edits are recorded in `provenance/source-manifest.json`; the upstream files were not changed.

## Choose source access before submitting

The existing bot repository is private. The published event text asks for an accessible source-code link where applicable, but it does not establish that every project must be a public GitHub repository.

Two workable proposals for review are a separate, reviewed public showcase repository, or a private source-access arrangement explicitly accepted by the organizer. The selected layout is a new, separate private submission repository. It can be reviewed before a later decision to make it public. Do not assume that a private link will work for judges without checking access.

If you keep the materials in the existing private repository, use a separate branch or materials directory and review the diff before any push. The repository-creation step creates only the separate private submission repository and its initial materials commit. The original bot repository and production settings remain unchanged. No release, pull request or hackathon entry is created.

## Rights and versions

The original bot snapshot had no root license file. This preparation does not choose a license on the owner's behalf. Preserve third-party notices and confirm attribution for adapted skills and helpers before publishing. Hermes upstream identifies its framework license as MIT; linking it does not make the rest of this project automatically MIT-licensed.

The owner export recorded `Hermes Agent vunknown (2026.9.24)`. Record a reliable runtime version or commit before claiming a reproducible install. A framework copy would not solve that missing runtime record.

## Sources

- [Event deliverables](https://build-your-first-ai-app.devpost.com/)
- [Event originality and attribution rules](https://build-your-first-ai-app.devpost.com/rules)
- [Hermes profile distributions](https://hermes-agent.nousresearch.com/docs/user-guide/profile-distributions)
- [Hermes upstream license](https://github.com/NousResearch/hermes-agent/blob/main/LICENSE)
