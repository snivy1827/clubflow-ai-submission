# Club-specific Hermes materials

This directory is the Hermes-related part of the project. It contains application-level workflow and helper references, not the Hermes framework itself.

- `attendance-workflow.txt`: competition workflow and verification rules; API adaptation remains uninstalled.
- `calendar_api/`: runnable read-only adapter, loopback synthetic API, example configuration and tests.
- `calendar-api-simplification.md`: implemented read layer and remaining Discord acceptance checks.
- `job-spec.example.json`: disabled, non-installable reference specification.
- `config-reference.json`: required test inputs and unresolved runtime-version information.
- `references/`: selected owner skill and historical verification references.
- `scripts/`: redacted helper and test files in `.py.txt` reference form.

The helper and test references preserve their disabled direct-execution entrypoints. Do not rename or import them as a shortcut to a live installation. They are included so reviewers can inspect the project-specific work and understand its limits.

The original owner export records a skill version of 1.2.1 and an unresolved Hermes CLI version string. Neither value establishes the deployed framework commit. A 2026-12-03 owner session reported version 0.23.5 and release_date 2026.9.24, but its exact runtime commit remains unverified. Pin the actual runtime and produce a test-only configuration before offering a runnable installation.

For a later installable profile, follow the framework's supported profile/distribution format using a separate test profile and an agreed test environment. This draft does not create or install `SOUL.md`, `SKILL.md`, cron jobs, credentials or live settings.
