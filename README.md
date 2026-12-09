# qk-harness

[Tiếng Việt](README.vi.md) · [Guide](docs/en/guide.md) · [Measurements](docs/en/measurements.md) · [Changelog](CHANGELOG.md)

A personal agent harness. It runs one piece of work that has several tasks on top of [qk](https://github.com/dakiquang/qk): a contract written and reviewed before any build, workers on separate worktrees (two at a time), integration onto one branch, a review by a different model family, at most one fix round per task and for the integration, and one pull request. It never merges; a person does.

qk-harness depends on qk one way. It uses only qk's versioned [CLI contract](https://github.com/dakiquang/qk/blob/v0.12.1/docs/en/cli-contract.md), never imports qk's Python modules, and runs the qk pinned in [`qk.lock`](qk.lock), not the one installed on the machine.

For work with one task, use qk's own `qk-run`: it is cheaper and faster. The harness is for work that splits into tasks that can be built side by side.

## How it works

A Medium job, the default. A Large job also stops for approval after the contract, the build and the integration; `--no-contract` skips the contract stage, and each task gets one fix round of its own before a person decides, like the integrated branch. When the contract review still fails after its one revision round, a person either edits and commits the contract and runs `contract.review` again, or accepts the remaining findings with `qk-harness accept-contract JOB --reason TEXT`; the job then goes on to the red check as if the review had passed, and a new `contract.review` clears the acceptance. The [guide](docs/en/guide.md) explains every capability.

```mermaid
flowchart TB
    start(["qk-harness start --task"]) --> plan["plan.write<br/>read-only plan: qk-verify and tasks that own disjoint paths"]
    plan --> gate{{"A person approves the plan"}}
    gate --> contract["contract.write<br/>tests that define done"]
    contract --> creview{"contract.review<br/>by another model family"}
    creview -- "findings, first time" --> cfix["contract.write --fix<br/>one revision"]
    cfix --> creview
    creview -- "still failing after the revision" --> cedit{{"A person decides<br/>edit the contract, or accept-contract"}}
    cedit -- "edits and commits the contract, then contract.review again" --> creview
    creview -- "passes" --> red{"verify.run --expect-red<br/>does the contract fail first?"}
    cedit -- "accept-contract JOB --reason TEXT" --> red
    red -- "already passes" --> cabort(["The contract proves nothing<br/>a person aborts the job"])
    red -- "fails" --> buildA & buildB
    subgraph tasks ["Two tasks at once"]
        buildA["build.run task A"] --> checkA{"verify.run<br/>review.run A with --task-review"}
        buildB["build.run task B"] --> checkB{"verify.run<br/>review.run B with --task-review"}
        checkA -- "fails: build.run A --fix, once" --> buildA
        checkB -- "fails: build.run B --fix, once" --> buildB
    end
    checkA -- "still failing after the round" --> decide
    checkB -- "still failing after the round" --> decide
    checkA & checkB -- "green" --> integ["integrate.run<br/>merges exactly the checked commits onto qk/slug"]
    integ --> icheck{"verify.run, review.run<br/>integrated branch"}
    icheck -- "green" --> pr["pr.open<br/>push, one pull request"]
    icheck -- "failed checks, or findings with file and line" --> fix["build.run --fix<br/>one round"]
    fix --> icheck
    icheck -- "still failing after the round" --> decide{{"A person decides<br/>grant-fix or abort"}}
    pr --> merge(["A person reviews and merges"])
```

## Install

Python 3.9+, `git`, `gh` (for pull requests) and the runtimes you name (`codex`, `claude` or `omp`). No Python packages.

```bash
git clone --branch v0.2.2 --single-branch https://github.com/dakiquang/qk-harness.git ~/src/qk-harness
mkdir -p ~/.local/bin
ln -s ~/src/qk-harness/bin/qk-harness ~/.local/bin/qk-harness
qk-harness doctor
```

`doctor` fetches the qk tag named in `qk.lock` into the state directory, checks that the tag still points at the locked commit, and checks qk's contract version. Use an unused link name, and put `~/.local/bin` on your `PATH`. Without the link, `python3 -m harness` from the clone does the same.

This pins release v0.2.2; it does not auto-update. In an existing **clean** clone, update the tag without
recreating the symlink:

```bash
git -C ~/src/qk-harness fetch origin --tags
git -C ~/src/qk-harness checkout --detach v0.2.2
qk-harness --version
qk-harness doctor
```

If the clone has local changes, leave it untouched and use a separate clean release clone; point the symlink
at that clone only after verification. Do not force checkout or automatically stash changes. `main` is
development code, not a fixed release.

## Quick start

```bash
qk-harness start --repo ~/src/project --task "Add CSV export and an export button"
qk-harness run JOB          # writes the plan, then stops for you
qk-harness approve JOB plan
qk-harness run JOB          # contract, tasks, integration, review, pull request
qk-harness status JOB
qk-harness status --line    # all unfinished jobs, one line each
```

Overnight, `qk-harness run JOB --until 07:00` waits out a usage limit instead of stopping. When a task has used its one fix round, `qk-harness grant-fix JOB TASK` gives it one more; see [everyday commands](docs/en/guide.md#running-and-resuming).

`run` stops at every gate, at any step that is blocked, and when a person must decide; `status` and every reply name the next step. The [guide](docs/en/guide.md) explains each capability, the gates, the options and the limits.

### One upfront authorization

For an unattended job, `authorize JOB --path ... --budget-usd ... --turn-estimate-usd ... --gh-user ...` explicitly grants scope, a soft budget and publication of that job's draft PR. Run `run JOB` in an independent Terminal; it advances stages as `delegated`, retains every technical check, and waits for CI on the published head. Manual stays the default; merge always belongs to a person. See [delegating one job](docs/en/guide.md#delegating-one-job) for the complete command, resume/revoke behavior, unknown costs and limits. This is not a hard cap or an OS sandbox.


## Status

Version 0.2.2. Unit tests use a stand-in qk; real-agent eval measurements are recorded in [measurements](docs/en/measurements.md). The real two-task metrics [manual Large pilot #11](https://github.com/dakiquang/qk-harness/pull/11) passed all four human gates, per-task and integrated checks/reviews, and CI. The [isolated two-task delegated pilot](evals/reliability-pilot/README.md) also passed once after a Python 3.9 test fix ([delegated pilot](docs/en/measurements.md#delegated-pilot)).

These individual runs are not a measured failure rate or proof of equivalent review quality, and do not show that the earlier unexplained build failure is fixed. Further runs still need their own spending and remote-write approval. Manual gates remain unchanged. Each task is reviewed only when the job starts with `--task-review` (jobs created before this option keep reviewing each task); the integrated branch is always reviewed. Delegation is opt-in, requires `--task-review`, and never authorizes merge or release.

## Test

```bash
python3 -m unittest discover -s tests
```

The tests use a stand-in qk (`tests/fake_qk.py`) and a scripted agent (`tests/fake_agent.py`); they need no network and run no real agent.

For retained failure capsules and the optional test artifact directory, see [failures and interrupted steps](docs/en/guide.md#failures-and-interrupted-steps).

## License

MIT; see [LICENSE](LICENSE).
