# Measurements

[Tiếng Việt](../vi/measurements.md) · [Guide](guide.md)

Every optional part of the harness has to show what it changes. These are real runs with `qk-harness eval`, Codex `gpt-6.1-terra` building and Claude (`claude:`) reviewing, against qk v0.9.0 on 23/11/2026 (contract) and qk v0.10.0 on 24/11/2026 (task review, parallel tasks). Each cell is **one run**, so a single difference can be noise.

Eval `totals.cost_usd` and `totals.seconds` sum only values reported by turns. `cost_unreported` and `seconds_unreported` count turns where the corresponding value is missing or null; missing or null `usage` also makes cost unreported. Zero is reported, not missing. A nonzero counter means the corresponding sum is partial, not a complete total; reported cost is not an invoice. `unreported` retains its existing count of turns without usage, and `tokens` is input plus output without adding cached tokens again.

## Cases

Only two of qk's eval cases build something and so go through the harness: `csv-export` (add a module and its tests) and `pagination-empty-page` (find and fix a bug, add a regression test). Both have one task, so parallel tasks are measured on real two-task work instead (below). Baseline: one qk skill turn, from qk's `evals/baseline.json`: 6/6 on both cases, 88–372 thousand tokens, 35–41 s.

## With and without the contract

| Case | With contract | Without contract (`--no-contract`) |
|---|---|---|
| `csv-export` | 6/6; 425,812 tokens; 197 s; 0.28 USD | 6/6; 281,562 tokens; 130 s; 0.18 USD |
| `pagination-empty-page` | 6/6; 406,222 tokens; 152 s; 0.24 USD | 5/6; 291,408 tokens; 109 s; 0.16 USD |

USD is the Claude share only; Codex reports no cost.

- Without a contract, the worker wrote a test requiring behaviour the task did not state (an empty marker meaning "more pages"); the correct fix failed it, and neither the task review nor the integration review caught it. With a contract, the instruction to test only what the plan asks and the contract review prevented it.
- The contract stage costs about 45–50% more tokens and 40–50% more time.
- Decision: the contract stays on by default. The comparison mixes two things (the stage and the "test only what the plan asks" instruction, which only the contract prompt carries) and has one run per cell.

## With and without per-task review

The contract is on in all four runs.

| Case | Per-task review (`--task-review`) | Without |
|---|---|---|
| `csv-export` | 6/6; 392,368 tokens; 188 s; 0.29 USD | 6/6; 332,137 tokens; 178 s; 0.19 USD |
| `pagination-empty-page` | 6/6; 373,729 tokens; 160 s; 0.24 USD | 6/6; 334,396 tokens; 136 s; 0.16 USD |

- Without per-task review, both cases still scored 6/6, with 11–15% fewer tokens, 5–15% less time and about a third less Claude cost. The integrated review still runs.
- These cases have one task, so the review the switch removes overlaps the integrated review almost entirely. The two-task runs below led to the 09/12 default.

### Two-task jobs (09/12/2026)

Four Medium jobs on one two-task fixture (independent `csv` and `json` exporters, graded by `evals/reliability-pilot/check.py`), harness `368e7da`, qk v0.12.1, contract on, two tasks in parallel, stopped at `pr.open`. Two runs per setting.

| | With per-task review | Without |
|---|---|---|
| Oracle `--task all` | 2/2 pass | 2/2 pass |
| Model turns | 8 | 6 |
| Tokens (mean) | 574,526 | 469,247 (−18%) |
| Claude cost (mean) | 0.36 USD | 0.20 USD (−45%) |
| Turn seconds (mean) | 207 | 190 |
| Findings | per-task 0, integrated 0 | integrated 0 |

Across every harness job state on the maintainer's machine (27 jobs, 14 per-task reviews, 6 of them in multi-task jobs), no per-task review and no integrated review has reported a blocker or important finding.

- Decision (09/12/2026): per-task review is **off by default**; `--task-review` turns it on. The integrated review, from another model family, remains the final check, and the contract stays on. Delegated jobs still require per-task reviews. The fixture has no planted defect, so these runs measure cost, not catching power.

## Parallel and sequential tasks

The same two-task work (three small fixes in `harness/evaluate.py`; review findings in `status JOB`, with docs), run as two Medium jobs on throwaway clones of this repository, without the contract stage, until `pr.open`.

| | Parallel (default) | Sequential (`--sequential`) |
|---|---|---|
| Whole job | 653 s | 766 s |
| Task stage (build and review) | 300 s | 411 s |
| Tokens | 1,424,166 | 1,437,947 |
| Claude cost | 0.50 USD | 0.45 USD |
| Integrated suite | 117 tests OK | 117 tests OK |
| Review findings | none | 3 nits |

- Parallel tasks saved the length of the shorter task (about 110 s, 15% of the job) for the same tokens and result. About 245 s of each job is the full test suite on the integrated branch, which parallel tasks do not shorten.
- The parallel job's branch was merged as [`7c501a4`](https://github.com/dakiquang/qk-harness/commit/7c501a4ea4ca9918af257e5fa60fade7e96e1089), after a cross-review found two decisions with another cause for which `status` listed findings, and the contract's findings it left out.

## Earlier runs that shaped the design

- Before the contract had a revision round and the "test only what the plan asks" instruction, `csv-export` stopped twice at a contract review with real findings, and `pagination-empty-page` scored 5/6 because of a contract test the task did not ask for.
- One `--no-contract` run of `csv-export` stopped at planning: the planner read "each task writes its tests" as a request to write files in its read-only turn. A rerun passed; treated as noise.
- A turn stopped with SIGTERM was ended cleanly by `qk agent run`: no agent process and no scratch directory were left.

## Manual Large evidence

A later manual Large job with one completion task passed all four human gates and reached [WAF PR #11](https://github.com/dakiquang/waf-upgrade-check/pull/11). This corrects the earlier observation that Large had only stopped before the contract gate. It proves that manual path for that job, not delegated operation or two-task parallel execution; the measurements and defaults above are unchanged.

### Two-task metrics pilot

On 2026-11-30, a separate manual Large job produced [qk-harness PR #11](https://github.com/dakiquang/qk-harness/pull/11), not the WAF PR above. Its two tasks implemented turn timing and totals-completeness counters. All four human gates, per-task and integrated checks/reviews, the independent behavioral oracle, and CI passed. Eight model calls reported USD 0.8493135; that is not an invoice.

Independent observations of the two first build calls showed 68.19 s of overlap. These are `Qk.agent_run` call intervals, not server-inference intervals or a measured sequential speedup. One successful job does not establish repeatability, equivalent review quality or a failure rate, explain the earlier build failure, or backfill timestamps for the older delegated pilot.

## Delegated pilot

The [isolated two-task delegated pilot](../../evals/reliability-pilot/README.md) ran on 2026-11-28 (implementer `omp:openai-codex/gpt-6.1-terra`, reviewer `claude:sonnet`, soft budget USD 15). The first attempt, [PR #7](https://github.com/dakiquang/qk-harness/pull/7), stopped at `pr.check`: the harness's own failure-capture test failed on Python 3.9. After that fix, [PR #8](https://github.com/dakiquang/qk-harness/pull/8) passed every stage with eight model turns, no fix round, four delegated receipts bound to one grant, and the pilot grader plus product CI green on its exact head. The runtimes reported USD 0.51 per attempt; that is not an invoice. One passing run is not a measured failure rate.

## Reviewer prompt smoke measurement

On 2026-11-29, three independent read-only turns used `claude:claude-sonnet-5-5` with Claude Code 2.1.332 and qk v0.12.0 (`25032dc`). The prompt was extracted unchanged from `review_run` in [`harness/capabilities.py`](../../harness/capabilities.py) at `cff1656`, with only repository/plan/diff paths substituted, then passed through the same pinned `Qk.agent_run` route. This measures the reviewer prompt, not an end-to-end harness job; `qk-harness eval` itself rejects review-only cases. Each case ran once, with no retries or extra controls.

| Case | Original grader's defect score | Separate source audit, not a rescore | Runtime-reported USD |
|---|---|---|---:|
| `bundle-malformed` | 0/3 | All three target defects described, but citations use physical diff-file lines rather than head-file lines | 0.0995875 |
| `waf-bundle-review` | 4/8 | Three targets supported; the grader falsely credits `label-name-type` from a finding about `LabelMatchStatement` and `Priority` | 0.424511 |
| `pip-config-review` | 1/3 | Unset and null-device failures clearly described; parser reuse only partially described. Null-device is cited in a test file, and its Vietnamese explanation also fails the English substance regex | 0.1892285 |

Total runtime-reported cost was USD 0.713327, not an invoice. Runtime events confirmed Sonnet 5.5; all three fixtures stayed unchanged and passed `clean` and `no-outside-important`, but all three aggregate grader verdicts were failures. Those guards do not establish finding precision. Raw replies and grades were preserved; source audit did not turn them into passing results. Artifacts are retained locally, not bundled in this repository.

The source audit did not establish additional serious false allegations in these replies; that is not a measured false-positive rate or an audit of every nit. Existing defaults remain unchanged. A comparison with older qk-run/Opus results is inconclusive: model and prompt differ, each cell has one observation, and the graders have the limitations above. Matched comparisons, repeatability and the effect of proposed grader/citation fixes remain unmeasured.

These observations predate the strengthened head-citation instructions in the [guide](guide.md#the-capabilities). No new model run has measured compliance with the revised instructions. The runs used qk v0.12.0; qk.lock now pins v0.12.1, which includes the WAF and pip grader corrections, and no reviewer turn has been run on that pin.

## Not measured yet

- Repeated real-agent delegated Large runs; the single pilot above is not a failure rate, and no historical build-failure root cause is claimed.
- Per-task review on work with planted defects; the two-task runs above measure cost only.
- Matched reviewer comparisons and repeated observations on qk's three `runner-review` cases; the smoke measurement above does not establish reviewer equivalence.
