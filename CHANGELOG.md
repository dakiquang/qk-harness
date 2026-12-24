# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Changed

- Pins qk v0.13.3 (`9e2aa87`). Contract stays 1. Claude turns no longer load `~/.claude/CLAUDE.md` and `~/.claude/rules/` when the worktree is under your home directory, where job worktrees are by default.

## [0.4.0] - 2026-12-10

### Changed

- Pins qk v0.13.1 (`35c2b0f`). Contract stays 1. That release makes `qk`, `qk-run` and `qk eval` drop git's repository-local variables at start; the harness already runs qk without them.
- Before running tasks side by side, `run` checks the machine: with under 10 GiB free where job state lives, or a 1-minute load above the CPU count, it runs one task at a time and logs why in the job log (`paced`). It never runs more tasks than `--sequential` or the default allows.

### Fixed

- A step owner counts as alive only when its PID is alive and the process start time recorded with it still matches, so a PID reused after a reboot no longer keeps a stopped task shown as running or blocks recovery. Markers written by older versions keep the PID-only check.

## [0.3.0] - 2026-12-09

### Changed

- Pins qk v0.13.0 (`9cd2bdc`). Contract stays 1. Claude turns now load only project settings, so the default reviewer `claude:` runs the repository's settings model or Claude Code's default instead of your `~/.claude/settings.json` `model`; name the model in `--review` to pin it.
- Planning prompts ask for the `qk-verify` and `qk-harness` blocks and say why, instead of an emphatic "MUST".
- The review prompt drops "Re-read every line you cite"; the more specific citation rules after it stay.
- **Per-task review is off by default.** `start --task-review` and `eval --task-review` turn it on; `--no-task-review` is still accepted. The integrated review remains the final check. Delegated jobs still require per-task reviews, so start them with `--task-review`. Jobs already started keep the option they were started with. Measurements: `docs/en/measurements.md`.

## [0.2.2] - 2026-12-01

### Fixed

- Tasks written with Vietnamese diacritics now give readable slugs and branch names (accents dropped, `đ` becomes `d`) instead of losing letters. Existing runs and jobs keep their stored slug.
- Git, gh, verification checks and qk calls no longer inherit repository-locating variables (`GIT_DIR`, `GIT_INDEX_FILE`, …) from an outer git hook or `git -c`, so they always act on their own worktree. User settings such as `GIT_SSH_COMMAND` pass through unchanged.

## [0.2.1] - 2026-12-01

### Changed

- `qk.lock` pins qk v0.12.1 (contract 1, unchanged). That release corrects qk's review graders and isolates its
  CLI tests from an inherited `QK_RUN_STATE_DIR`; no qk CLI command, flag or JSON field the harness uses changed.

### Fixed

- Successful per-task build and review replies and job logs no longer contain a stale failure reason.

## [0.2.0] - 2026-12-01

### Changed

- `qk.lock` pins qk v0.12.0. Agent turns on omp now wait for commands they moved to a background job instead of
  ending without a result, a failure the harness inherited through `qk agent run`.
- Native Git/gh invocations are bounded: Git reads 30 s, local writes 120 s, network operations 300 s and
  `gh` 60 s, with up to 5 s TERM and 5 s KILL/cleanup grace. Uncertain bootstrap checkouts are preserved;
  the qk supervisor's final pipe drain is bounded rather than waiting indefinitely.
- Manual and delegated turns persist pending/terminal evidence. Dead PIDs alone no longer clear running
  markers; unknown execution or uncertain writes block resume/direct capabilities, and reauthorization
  cannot clear recovery guards. Terminal Codex replies without USD retain the existing quota policy.
- CI claims release the job lock during network reads/polling, so revoke can be recorded while a request
  is pending without cancelling it immediately. Concurrent runs wait and status retains the running claim;
  stale or revoked results cannot complete the job.
- Only timed-out logical PR/Actions GET reads with confirmed cleanup get at most two attempts total
  (initial plus one retry), within the same 1800 s CI deadline. Normal pending-CI polling and runtime
  usage-limit waiting are separate; auth failures, model turns and Git writes gain no retry.
- Newly created delegated PRs are draft for the controlled pilot; manual publication and the exact-head,
  base/state, reported-check and registered-Actions guards remain unchanged.
- Review prompts require reading the actual head file before citing a 1-based source line, never a physical
  diff/plan line. Production defects cite their production cause; unverified locations use null without
  dropping verified findings, preserving the existing human-decision gate for unlocated serious findings.

### Added

- Turn receipts record timezone-aware start and validated terminal finish times, including usage limits;
  unknown execution has no finish and backward clock movement cannot place finish before start.
- Evaluation totals count missing or null cost and seconds separately as `cost_unreported` and
  `seconds_unreported`; cost and seconds remain partial sums of reported values, including zero.
- `accept-contract JOB --reason TEXT`: once the contract's revision round is used and its review still does not
  pass, a person can accept the remaining findings and the job goes on to the red check (and, for large jobs, the
  contract gate). The reason, time and accepted findings are kept; a new `contract.review` clears the acceptance.
- Opt-in `authorize JOB --path ... --budget-usd ... --turn-estimate-usd ... --gh-user ...` and `revoke JOB`:
  one durable user grant for a job's scope/models, soft spending checks and PR publication, with a read-only
  publisher preflight before the grant is saved. Stage records distinguish delegated actions from human
  approvals; manual gates remain the default.
- Delegated model turns persist pending usage before invocation, count reported failed-turn costs, reserve
  concurrent estimates, and stop on unresolved interrupted costs or missing non-Codex USD instead of treating
  them as free. Resuming never resets spend; this is not a hard budget cap.
- Delegated publication scopes Git/gh credentials to the approved account/repository/branch, projects a concise
  evidence body, and checks reported CI and registered GitHub Actions runs for the exact reviewed head with
  `pr.check`. CI failures/pending/head drift do not report completion or grant a post-PR fix loop. The runner
  needs no live chat to advance stages and never merges.
- Bounded private failure capsules retain selected diagnostics before cleanup. Supported test fixtures accept
  `QK_HARNESS_TEST_ARTIFACT_DIR` outside the fixture/checkout; capture failures preserve the original error.
- An isolated CSV/JSON two-task pilot fixture, independent oracle and workflow template; each live run needs
  separate freeze, model/budget and remote-write approvals. One live run passed (#8); it neither fixes nor
  explains the earlier unexplained build failure.

### Limitations

- Manual gates remain the default; delegation grants neither merge nor release. Soft spending checks are not
  a hard dollar cap, and worktrees are not an OS sandbox.
- Individual pilot/eval samples do not establish a failure rate or equivalent review quality. The earlier
  unexplained build failure is still unexplained; new timing fields are not backfilled into older receipts.

## [0.1.0] - 2026-11-25

First release.

### Added

- `qk.lock` pins qk by repository, tag, commit and CLI contract version; `harness/qk_cli.py` is the only place
  that runs qk and refuses a moved tag, a changed checkout or another contract version.
- Job state, policy and eight capabilities (`plan.write`, `contract.write`, `contract.review`, `build.run`,
  `verify.run`, `review.run`, `integrate.run`, `pr.open`), each checking its own preconditions; `start`,
  `status`, `approve`, `run`/`resume` and `abort`.
- Contract first: tests that define done, reviewed by another model family, one revision round, shown red before
  any build; `--no-contract` to skip it.
- Two tasks built and reviewed at once (`--sequential` for one), per-task roles, ownership enforced in code.
- Integration onto `qk/<slug>`, one fix round per task and for the integration (located problems only),
  `--no-task-review`, a push-permission check before `pr.open`.
- Stopped jobs recorded in qk's evidence ledger with `qk log run`; resume that clears stale running tasks and never
  repeats a commit or a pull request.
- `qk-harness eval CASE` measures the harness on qk's building eval cases.
- `bin/qk-harness` command that works through a symlink; guide and measurements in English and Vietnamese.
- Usage limits: a turn qk reports as stopped by a runtime's usage limit waits for the reset instead of failing the
  job or using a fix round; tasks on other runtimes go on. `run --until HH:MM` (or `--wait-limits`) sleeps until
  the reset and carries on, with macOS notifications; `status` and the ledger record show the limit. Needs qk
  v0.10.0, now pinned in `qk.lock`.
- `grant-fix JOB TARGET [--reason TEXT]`: a person gives a task or the integrated branch one more fix round after
  its own is used; refused unless a fix round could take what is still wrong. The job's log keeps the decision.
- `status` without a job lists unfinished jobs as JSON, or with `--line` as one status line each, for runtime
  adapters.
- `eval --no-task-review` measures a case with only the integrated review.
- `status JOB` lists the serious review findings (`target`, `severity`, `file`, `line`, `claim`) of the contract, a
  task or the integrated branch when they are why a person has to decide, so nobody opens `state.json` to read
  them.
- `eval` keeps `dir` on the invocation directory for a single run, and a grade with no criteria no longer counts
  as passed.

[Unreleased]: https://github.com/dakiquang/qk-harness/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/dakiquang/qk-harness/releases/tag/v0.4.0
[0.3.0]: https://github.com/dakiquang/qk-harness/releases/tag/v0.3.0
[0.2.2]: https://github.com/dakiquang/qk-harness/releases/tag/v0.2.2
[0.2.1]: https://github.com/dakiquang/qk-harness/releases/tag/v0.2.1
[0.2.0]: https://github.com/dakiquang/qk-harness/releases/tag/v0.2.0
[0.1.0]: https://github.com/dakiquang/qk-harness/releases/tag/v0.1.0
