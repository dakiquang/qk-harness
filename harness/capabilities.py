"""Capabilities. Each checks its own preconditions, does one step, records it and says what comes next.

Agents run only through qk (`qk agent run`); git and the pull request are the harness's own steps. Worktrees and
branches live under the job: the integration branch `qk/<slug>` and one branch per task, `qk/<slug>--<task>`
(git cannot hold both `qk/<slug>` and `qk/<slug>/<task>`).
"""

import copy
from datetime import datetime, timezone
import hashlib
import json
import os
import secrets
from pathlib import Path, PurePosixPath
import re
import time

from harness import delegation, diagnostics, gitops, policy, publication, qk_cli, state


PLAN_RE = re.compile(r"<<<QK-PLAN\s*\n(.*?)\n\s*QK-PLAN>>>", re.S)
VERIFY_RE = re.compile(r"```qk-verify\s*\n(.*?)\n```", re.S)
TASKS_RE = re.compile(r"```qk-harness\s*\n(.*?)\n```", re.S)
TASK_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")
VERIFY_TIMEOUT = 1800
NO_GIT = ("Do not run git commit, git push, git checkout, git reset, git stash, git branch or open pull requests. "
          "The harness owns all git and GitHub actions.")


class Blocked(Exception):
    """The step ran but cannot be accepted; the job stays where it was and a person looks."""


class Limited(Blocked):
    """The runtime stopped at its usage limit: nothing is wrong with the step, which runs again after the reset.
    `limit` is qk's `{"runtime", "reset_at"}` (reset_at is null when the runtime named no time)."""

    def __init__(self, message, limit):
        super().__init__(message)
        self.limit = limit


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def record(job, capability, status, reason="", *, error=None, target=None):
    reason = diagnostics.safe_text(reason)
    entry = {"at": now(), "capability": capability, "status": status, "reason": reason}
    job["log"].append(entry)
    if status in ("blocked", "refused", "unknown"):
        cause = getattr(error, "native_error", None) or (
            error.__cause__ if error and isinstance(error.__cause__, gitops.GitError) else error)
        details = getattr(cause, "details", {})
        artifact = diagnostics.capture(state.job_dir(job["id"]) / "diagnostics",
                                       dict(details, job_id=job["id"], capability=capability,
                                            target=target, status=status, reason=reason))
        if artifact:
            entry["diagnostic_ref"] = job["diagnostic_ref"] = str(artifact.relative_to(state.job_dir(job["id"])))
        if isinstance(cause, gitops.GitError) and cause.uncertain:
            job["recovery_required"] = {"reason": reason, "operation": details.get("operation"),
                                        "diagnostic_ref": job.get("diagnostic_ref")}


def hold(job, capability, limit, reason):
    """Record a step stopped by a usage limit: the job waits for that runtime instead of counting a failure."""
    job.setdefault("limits", {})[limit["runtime"]] = {"reset_at": limit.get("reset_at"), "at": now(),
                                                      "capability": capability}
    record(job, capability, "limited", reason)


# --------------------------------------------------------------- agent turns


def persist_turn(job, entry):
    """Save a receipt before spending and after a reply; never merge an unlocked job snapshot wholesale."""
    if not job.get("_unlocked_turn"):
        state.save(job)
        return
    job["tasks"][job["_target"]]["running"]["events"] = entry["events"]
    with state.locked(job["id"]) as live:
        existing = next((item for item in live.setdefault("usage", []) if item.get("events") == entry["events"]), None)
        if existing is None:
            delegation.check(live)
            if (live.get("delegation") or {}).get("sha256") != (job.get("delegation") or {}).get("sha256"):
                raise Blocked("delegation changed before the turn started")
            live["usage"].append(entry.copy())
        else:
            existing.update(entry)
        live["tasks"][job["_target"]]["running"]["events"] = entry["events"]
        if job.get("recovery_required"):
            live["recovery_required"] = job["recovery_required"]


def turn(qk, job, spec, cwd, prompt, *, write, add_dirs=()):
    """One supervised turn; pending and terminal evidence is durable in manual and delegated jobs."""
    try:
        if not job.get("_budget_reserved"):
            delegation.check_turn(job, spec)
    except delegation.GrantError as error:
        raise Blocked(str(error)) from error
    turns = state.job_dir(job["id"]) / "turns"
    turns.mkdir(exist_ok=True)
    stem = turns / f"{time.strftime('%H%M%S')}-{secrets.token_hex(3)}"
    started = datetime.now(timezone.utc)
    entry = {"spec": spec, "write": write, "capability": job.get("current"), "status": "running",
             "usage": None, "seconds": None, "events": f"{stem}.events.jsonl", "target": job.get("_target"),
             "started_at": started.isoformat()}
    job.setdefault("usage", []).append(entry)
    persist_turn(job, entry)
    try:
        reply = qk.agent_run(spec, cwd, prompt, write=write, add_dirs=[shared(job), *add_dirs],
                             events=entry["events"])
    except (qk_cli.QkError, OSError) as error:
        entry["status"] = "unknown"
        job["recovery_required"] = {"reason": "model execution is unknown; inspect its events before resuming",
                                    "events": entry["events"]}
        persist_turn(job, entry)
        raise Blocked(str(error)) from error
    data = reply.data if isinstance(reply.data, dict) else {}
    terminal = type(data.get("contract")) is int and data.get("contract") == qk_cli.CONTRACT and (
        data.get("status") == "done" and isinstance(data.get("result"), dict) and reply.code == 0 or
        data.get("status") in ("blocked", "needs_input") and reply.code == 2)
    entry.update(status=data.get("status") if terminal else "unknown", terminal=terminal,
                 usage=data.get("usage"), seconds=data.get("seconds"))
    if terminal:
        entry["finished_at"] = max(started, datetime.now(timezone.utc)).isoformat()
    if not terminal:
        job["recovery_required"] = {"reason": "model reply has no valid terminal receipt; inspect before resuming",
                                    "events": entry["events"]}
    persist_turn(job, entry)
    if not terminal:
        raise Blocked(f"{spec} reply has no valid terminal receipt; inspect before resuming")
    Path(f"{stem}.out.md").write_text(str(data.get("text") or reply.stderr), encoding="utf-8")
    limit = data.get("limit")
    if terminal and isinstance(limit, dict) and limit.get("runtime"):
        entry["status"] = "limited"
        persist_turn(job, entry)
        if write and Path(cwd).resolve().is_relative_to(state.job_dir(job["id"]).resolve()):
            gitops.discard(cwd)
        raise Limited(f"{spec} turn stopped at its usage limit: "
                      f"{data.get('reason') or reply.stderr.strip()[-300:]}",
                      {"runtime": str(limit["runtime"]), "reset_at": limit.get("reset_at") or None})
    if reply.code != 0 or data.get("status") != "done" or not isinstance(data.get("result"), dict):
        raise Blocked(f"{spec} turn {data.get('status') or 'failed'}: "
                      f"{data.get('reason') or reply.stderr.strip()[-300:] or 'no result'}")
    return data["result"], data.get("text") or ""


def shared(job):
    """Files agents read besides their worktree: the plan and review diffs. No worktree lives here."""
    directory = state.job_dir(job["id"]) / "shared"
    directory.mkdir(exist_ok=True)
    return directory


def family(qk, spec):
    reply = qk.agent_family(spec)
    if reply.code != 0 or not isinstance(reply.data, dict):
        raise Blocked(f"cannot tell the model family of {spec}: {reply.stderr.strip()[-200:]}")
    return reply.data["family"]


def skill(qk, name):
    return qk.root / "skills" / name / "SKILL.md"


# --------------------------------------------------------------- plan


def clean_paths(paths):
    """Repository-relative, normalised paths, or None."""
    if not isinstance(paths, list) or not paths:
        return None
    for path in paths:
        if (not isinstance(path, str) or not path or "\\" in path or path.startswith("/")
                or any(part in ("", ".", "..") for part in path.rstrip("/").split("/"))
                or str(PurePosixPath(path.rstrip("/"))) != path.rstrip("/")):
            return None
    return paths


def parse_plan(text, contract_stage=True):
    """(plan text, verify commands, contract paths, tasks) from a planner reply, or Blocked naming what is missing.

    Without a contract stage there are no contract paths: each task owns the tests that check it."""
    plans = PLAN_RE.findall(text)
    if not plans:
        raise Blocked("planner returned no <<<QK-PLAN ... QK-PLAN>>> block")
    plan = plans[-1].strip() + "\n"
    verify = VERIFY_RE.findall(plan)
    commands = [line.strip() for line in (verify[-1] if verify else "").splitlines()
                if line.strip() and not line.strip().startswith("#")]
    if not commands:
        raise Blocked("the plan has no non-empty ```qk-verify``` block; the harness only runs work it can check")
    blocks = TASKS_RE.findall(plan)
    try:
        layout = json.loads(blocks[-1]) if blocks else {}
        tasks, contract = layout.get("tasks"), layout.get("contract")
    except (ValueError, AttributeError) as error:
        raise Blocked(f"the ```qk-harness``` block is not valid: {error}") from None
    if not contract_stage:
        contract = []  # nobody writes a separate contract; paths named anyway would belong to no one
    elif clean_paths(contract) is None:
        raise Blocked("the ```qk-harness``` block must name the test paths the contract may write in \"contract\"")
    if not isinstance(tasks, list) or not tasks:
        raise Blocked("the plan has no ```qk-harness``` block listing its tasks")
    seen, checks = {}, {}
    for task in tasks:
        name, owns = (task.get("name"), task.get("owns")) if isinstance(task, dict) else (None, None)
        if not isinstance(name, str) or not TASK_NAME_RE.fullmatch(name) or name == "integration" or name in seen:
            raise Blocked(f"task name {name!r} must be a short unique lowercase name other than 'integration'")
        if clean_paths(owns) is None:
            raise Blocked(f"task {name} must own a non-empty list of normalised repository-relative paths")
        verify = task.get("verify")
        if not isinstance(verify, list) or not verify or not all(isinstance(c, str) and c.strip() for c in verify):
            raise Blocked(f"task {name} must list the commands that check it on its own in \"verify\"")
        roles = {role: task.get(role) for role in ("impl", "review") if task.get(role) is not None}
        if not all(isinstance(spec, str) and ":" in spec for spec in roles.values()):
            raise Blocked(f"task {name}: impl and review must be runtime:model specs")
        seen[name], checks[name] = owns, [command.strip() for command in verify]
        checks[name + "\0roles"] = roles
    overlaps = [(a, b) for a in seen for b in seen if a < b
                and any(owns_overlap(x, y) for x in seen[a] for y in seen[b])]
    if overlaps:
        raise Blocked("tasks own overlapping paths: " + ", ".join(f"{a} and {b}" for a, b in overlaps))
    shared_paths = [name for name in seen if any(owns_overlap(x, y) for x in seen[name] for y in contract)]
    if shared_paths:
        raise Blocked("the contract paths overlap tasks: " + ", ".join(shared_paths))
    return plan, commands, contract, [dict({"name": name, "owns": owns, "verify": checks[name]},
                                           **checks[name + "\0roles"]) for name, owns in seen.items()]


def owns_overlap(a, b):
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def owned(path, owns):
    return any(path == item.rstrip("/") or path.startswith(item.rstrip("/") + "/") for item in owns)


CONTRACT_LAYOUT = """Also include a fenced block ```qk-harness``` with JSON {"contract": ["tests/..."],
"tasks": [{"name": "...", "owns": ["dir/", "file.py"], "verify": ["command"], "summary": "..."}]}. "contract"
lists the test paths where the tests that define done will be written first. Tasks are what separate workers can
build at the same time. Tests that define done are written separately before any task is built; do not give them
to a task."""
PLAIN_LAYOUT = """Also include a fenced block ```qk-harness``` with JSON {"tasks": [{"name": "...",
"owns": ["dir/", "file.py", "tests/test_x.py"], "verify": ["command"], "summary": "..."}]}. Tasks are what separate
workers can build at the same time. There is no separate test-writing step: each task owns and writes the tests
that check it, so list those test files in its "owns"."""


def plan_write(job, qk):
    repo = Path(job["repo"])
    if not gitops.is_clean(repo):
        raise Blocked(f"{repo} has uncommitted changes; commit or stash them first")
    layout = CONTRACT_LAYOUT if policy.contract_on(job) else PLAIN_LAYOUT
    prompt = f"""Read {skill(qk, 'qk-plan')} and follow it in `create` mode, read-only.
Repository checkout: {repo} (base {job['base']}). Do not edit files or run commands that write.
Task: {job['task']}
Instead of saving a file, put the complete plan between a line `<<<QK-PLAN` and a line `QK-PLAN>>>`.
Start the plan with a `# <title>` line of at most 60 characters.
Include a fenced block ```qk-verify``` (the harness parses it and blocks the step without it) listing, one per
line, the shell commands discovered from this repository that prove the done criteria; each runs from the repository root and exits 0 on success.
{layout}
Each task owns the paths it may change, and no path may belong to two tasks. Each task's "verify" commands check
that task on its own, without the other tasks; the qk-verify commands check the whole result. Task names are short
lowercase words.
{NO_GIT}"""
    result, text = turn(qk, job, job["impl"], repo, prompt, write=False)
    plan, commands, contract, tasks = parse_plan(text, policy.contract_on(job))
    for task in tasks:  # roles are checked before any worker runs
        task.setdefault("impl", job["impl"])
        task.setdefault("review", job["review"])
        if family(qk, task["impl"]) == family(qk, task["review"]):
            raise Blocked(f"task {task['name']}: reviewer {task['review']} is the same model family as "
                          f"its implementer {task['impl']}")
    authors = {family(qk, task["impl"]) for task in tasks}
    if family(qk, job["review"]) in authors:
        raise Blocked(f"the integration reviewer {job['review']} is the same model family as a task implementer")
    path = shared(job) / "plan.md"
    path.write_text(plan, encoding="utf-8")
    job["plan"] = {"file": str(path), "sha256": hashlib.sha256(plan.encode("utf-8")).hexdigest(),
                   "verify": commands, "contract": contract, "tasks": tasks}
    job["tasks"] = {task["name"]: {"owns": task["owns"], "branch": f"qk/{job['slug']}--{task['name']}",
                                   "worktree": str(state.job_dir(job["id"]) / "tasks" / task["name"]),
                                   "checks": task["verify"], "impl_spec": task["impl"],
                                   "review_spec": task["review"],
                                   "commit": None, "verify": None, "review": None, "fix_rounds": 0}
                    for task in tasks}
    job["approvals"] = {}
    delegation.check(job)
    return {"plan": str(path), "tasks": [task["name"] for task in tasks], "summary": result.get("summary", "")}


# --------------------------------------------------------------- contract


def commit_all(worktree, message):
    gitops.git(worktree, "add", "-A")
    gitops.git(worktree, "commit", "-q", "-m", message)
    return gitops.git(worktree, "rev-parse", "HEAD")


ONLY_THE_PLAN = ("Test only what the plan asks for. A test that requires behaviour the plan does not state can fail "
                 "a correct implementation; do not write one.")


def integration_worktree(job):
    """The integration worktree on qk/<slug>, created from the job's base on first use."""
    integration = job["integration"]
    worktree = Path(integration["worktree"])
    if not worktree.exists():
        gitops.git(job["repo"], "worktree", "add", "-q", "-b", integration["branch"], str(worktree),
                   job["base_sha"])
    return worktree


def build_base(job):
    """Where task branches start: the committed contract, or the job's base when the job has no contract."""
    return job["contract"]["commit"] if policy.contract_on(job) else job["base_sha"]


def contract_write(job, qk, fix=False):
    """Write the contract, or with `fix` revise it once from its failed review."""
    worktree = integration_worktree(job)
    if not gitops.is_clean(worktree):
        raise Blocked(f"{worktree} has uncommitted changes; restore it first")
    allowed = job["plan"]["contract"]
    if fix:
        findings = "\n".join(f"- [{item.get('severity')}] {item.get('file')}:{item.get('line')} {item.get('claim')} "
                             f"Fix: {item.get('fix', '')}" for item in job["contract"]["review"]["findings"])
        prompt = f"""Revise the contract for the approved plan {job['plan']['file']} in {worktree}. An independent review
found these problems; fix each blocker and important one, and the others where the fix is small:
{findings}
The tests must still pass when the plan's done criteria are met and fail now, before any task is built.
{ONLY_THE_PLAN} Write only under these paths: {', '.join(allowed)}. Do not implement the feature.
List the test files you changed in "files". {NO_GIT}"""
    else:
        prompt = f"""Write the contract for the approved plan {job['plan']['file']}: tests, and only tests, that pass when
the plan's done criteria are met and fail now, before any task is built. Work only inside {worktree}, and write
only under these paths: {', '.join(allowed)}. Do not implement the feature. {ONLY_THE_PLAN}
List the test files you wrote in "files". {NO_GIT}"""
    result, _ = turn(qk, job, job["impl"], worktree, prompt, write=True)
    files = gitops.changed_paths(worktree)
    if not files:
        raise Blocked("the contract turn wrote no files")
    outside = [path for path in files if not owned(path, allowed)]
    if outside:
        raise Blocked(f"the contract changed files outside its paths: {', '.join(outside)}; restore {worktree}")
    if fix:
        contract = job["contract"]
        contract["commit"] = commit_all(worktree, f"test: revise the contract for {job['slug']}")
        contract["files"] = sorted(set(contract["files"]) | set(files))
        contract["revisions"] = contract.get("revisions", 0) + 1
        contract["earlier_reviews"] = contract.get("earlier_reviews", []) + [contract["review"]]
        contract["review"] = None
        return {"commit": contract["commit"], "files": files, "summary": result.get("summary", "")}
    commit = commit_all(worktree, f"test: contract for {job['slug']}")
    job["contract"] = {"commit": commit, "files": files, "writer": job["impl"], "review": None, "red": None,
                       "revisions": 0}
    return {"commit": commit, "files": files, "summary": result.get("summary", "")}


def contract_review(job, qk):
    contract = job["contract"]
    if family(qk, job["review"]) == family(qk, contract["writer"]):
        raise Blocked(f"the reviewer {job['review']} is the same model family as the contract writer")
    worktree = Path(job["integration"]["worktree"])
    head = gitops.git(worktree, "rev-parse", "HEAD")
    prompt = f"""Independent read-only review of a test contract. Do not edit files or run commands that write.
Approved plan: {job['plan']['file']}. Contract files in {worktree}: {', '.join(contract['files'])}.
Original authorized task: {job['task']}
Also flag any plan or contract requirement outside that task's scope; do not expand it.
Check that the tests cover every done criterion in the plan, would fail before the work is done, cannot pass by
accident (for example empty or always-true assertions), and test behaviour rather than implementation details.
A test that requires behaviour the plan does not state is important, not a nit: it can fail a correct
implementation.
Put each problem in "findings" as {{"severity": "blocker|important|nit", "file": "...", "line": N,
"claim": "...", "fix": "..."}}. Use status "done" when the review itself completed, even with findings."""
    result, _ = turn(qk, job, job["review"], worktree, prompt, write=False)
    if gitops.git(worktree, "rev-parse", "HEAD") != head or not gitops.is_clean(worktree):
        raise Blocked(f"the read-only review changed {worktree}")
    contract["review"] = {"spec": job["review"], "status": result["status"],
                          "findings": list(result.get("findings") or []), "commit": head}
    contract.pop("accepted", None)  # a person accepted the findings of the earlier review, not of this one
    contract["commit"] = head  # a person may have edited and committed the contract after a failed review
    return {"findings": len(contract["review"]["findings"]), "serious": len(policy.serious(contract["review"]))}


# --------------------------------------------------------------- build


def build_run(job, qk, name, fix=False):
    task = job["tasks"][name]
    worktree = Path(task["worktree"])
    if not worktree.exists():
        worktree.parent.mkdir(exist_ok=True)
        gitops.git(job["repo"], "worktree", "add", "-q", "-b", task["branch"], str(worktree), build_base(job))
    if not gitops.is_clean(worktree):
        raise Blocked(f"{worktree} has uncommitted changes; restore it before building")
    head = gitops.git(worktree, "rev-parse", "HEAD")
    expected = task["commit"] if fix else build_base(job)
    if head != expected:  # e.g. a commit made just before an interruption, never recorded: do not build twice
        raise Blocked(f"{task['branch']} is at {head[:12]}, but the job expects {expected[:12]}; "
                      "a person looks before anything is built again")
    problems = fix_problems(task) if fix else ""
    contract_rule = (f"The contract tests ({', '.join(job['contract']['files'])}) define done; do not change them."
                     if policy.contract_on(job) else "The plan's done criteria define done.")
    own_checks = (f"This task is checked only by: {'; '.join(task['checks'])}. Tests of the plan's other tasks may "
                  "fail in this worktree until the tasks are integrated; that is expected, not a reason to stop.\n"
                  if task["checks"] else "")
    prompt = f"""Read {skill(qk, 'qk-cook')} and follow it to build task `{name}` of the approved plan
{job['plan']['file']}. Work only inside {worktree}, and change only these paths: {', '.join(task['owns'])}.
{contract_rule}
{own_checks}If a test you would add or change lies outside your paths, leave it and name it in your summary instead.
If the task itself needs a change outside your paths, stop and report "blocked" with the reason.
{problems}{NO_GIT}"""
    result, _ = turn(qk, job, task.get("impl_spec", job["impl"]), worktree, prompt, write=True)
    if gitops.git(worktree, "rev-parse", "HEAD") != head or \
            gitops.git(worktree, "symbolic-ref", "-q", "HEAD") != f"refs/heads/{task['branch']}":
        raise Blocked(f"the worker moved {worktree} (commit or branch); only the harness commits. Inspect it")
    files = gitops.changed_paths(worktree)
    outside = [path for path in files if not owned(path, task["owns"])]
    if outside:
        raise Blocked(f"task {name} changed files it does not own: {', '.join(outside)}; restore {worktree}")
    if not files:
        raise Blocked(f"task {name} produced no changes")
    task["commit"] = commit_all(worktree, f"{'fix' if fix else 'feat'}: {name} for {job['slug']}")
    task["verify"], task["review"] = None, None
    if fix:
        task["fix_rounds"] += 1
    return {"task": name, "commit": task["commit"], "files": files, "summary": result.get("summary", "")}


# --------------------------------------------------------------- verify and review


def verify_run(job, qk, target, expect_red=False):
    worktree = Path(job["integration"]["worktree"] if target == "integration" else job["tasks"][target]["worktree"])
    if not gitops.is_clean(worktree):
        raise Blocked(f"{worktree} has uncommitted changes; restore it before verifying")
    results = []
    with gitops.file_lock(state.jobs_root() / "verify.lock"):  # one verification at a time, across jobs
        commands = job["plan"]["verify"] if target == "integration" else job["tasks"][target]["checks"]
        for command in commands:
            code, tail = gitops.run_shell(command, worktree, VERIFY_TIMEOUT)
            results.append({"cmd": command, "exit": code, "tail": tail})
    leftover = gitops.changed_paths(worktree)
    gitops.git(worktree, "checkout", "-q", "--", ".")
    gitops.git(worktree, "clean", "-qfd")
    verify = {"at": now(), "results": results, "leftover": leftover}
    if expect_red:
        job["contract"]["red"] = not policy.green(verify)
        job["contract"]["red_check"] = verify
        return {"red": job["contract"]["red"], "exits": [check["exit"] for check in results]}
    if target == "integration":
        job["integration"]["verify"] = verify
    else:
        job["tasks"][target]["verify"] = verify
    return {"green": policy.green(verify), "exits": [check["exit"] for check in results]}


def review_run(job, qk, target):
    if target == "integration":
        worktree, base, reviewer = Path(job["integration"]["worktree"]), job["base_sha"], job["review"]
        authors = sorted({task.get("impl_spec", job["impl"]) for task in job["tasks"].values()})
    else:
        task = job["tasks"][target]
        worktree, base = Path(task["worktree"]), build_base(job)
        reviewer, authors = task.get("review_spec", job["review"]), [task.get("impl_spec", job["impl"])]
    for author in authors:
        if family(qk, reviewer) == family(qk, author):
            raise Blocked(f"the reviewer {reviewer} is the same model family as the implementer {author}")
    head = gitops.git(worktree, "rev-parse", "HEAD")
    diff = shared(job) / f"review-{target}.diff"
    diff.write_text(gitops.git(worktree, "diff", f"{base}..HEAD"), encoding="utf-8")
    prompt = f"""Independent read-only review. Do not edit files and do not run commands that write.
Repository: {worktree}. Approved plan: {job['plan']['file']}. Full diff: {diff}.
Check correctness, security, regressions, scope versus the plan, and missing tests.
Before citing a location, open its actual file under Repository and verify the cited line in that head version.
Use a 1-based head-file line number, never the physical line number of Full diff or the plan.
Cite the production code that causes a production defect; cite a test file only for a test-only defect.
If a verified defect has no verifiable head location, keep it with "line": null and "file": null only if unknown,
rather than guessing or dropping the finding. An unlocated serious finding waits for a person.
Severity: blocker = data loss, a security hole, or the change does not do what the plan requires;
important = a wrong result, or a crash or unhandled error on input the code accepts from outside, or a missing
check or test the plan requires; nit = style, wording, or a minor gap.
Report only verified problems introduced by this diff. Put them in "findings" as {{"severity":
"blocker|important|nit", "class": "...", "file": "<repo-relative path>" or null, "line": N or null, "claim": "...", "fix": "..."}}.
Use status "done" when the review itself completed, even if there are findings."""
    result, _ = turn(qk, job, reviewer, worktree, prompt, write=False)
    if gitops.git(worktree, "rev-parse", "HEAD") != head or not gitops.is_clean(worktree):
        raise Blocked(f"the read-only review changed {worktree}")
    review = {"spec": reviewer, "status": result["status"], "findings": list(result.get("findings") or []),
              "commit": head}
    if target == "integration":
        job["integration"]["review"] = review
    else:
        job["tasks"][target]["review"] = review
    return {"findings": len(review["findings"]), "serious": len(policy.serious(review))}


def fix_problems(target):
    """The checks that failed and the located serious findings of a task or the integrated branch."""
    failed = [check for check in (target["verify"] or {}).get("results", []) if check["exit"] != 0]
    return "Fix these problems and nothing else:\n" + "\n".join(
        [f"- `{check['cmd']}` exited {check['exit']}: {check['tail'][-800:]}" for check in failed]
        + [f"- {item.get('file')}:{item.get('line')} {item.get('claim')}" for item in
           policy.serious(target["review"])]) + "\n"


def integration_fix(job, qk):
    """The integrated branch's one fix round: only located problems, only inside the tasks' paths."""
    integration = job["integration"]
    worktree = Path(integration["worktree"])
    if not gitops.is_clean(worktree):
        raise Blocked(f"{worktree} has uncommitted changes; restore it first")
    head = gitops.git(worktree, "rev-parse", "HEAD")
    if head != integration["commit"]:  # the fix starts from the commit whose checks or review failed, nothing else
        raise Blocked(f"{integration['branch']} is at {head[:12]}, not the checked commit "
                      f"{integration['commit'][:12]}; a person looks before anything is fixed")
    paths = sorted({path for task in job["tasks"].values() for path in task["owns"]})
    prompt = f"""Read {skill(qk, 'qk-cook')} and follow it to fix the integrated result of the approved plan
{job['plan']['file']}. Work only inside {worktree}, and change only these paths: {', '.join(paths)}.
{fix_problems(integration)}If a fix needs a change outside these paths, stop and report "blocked" with the reason.
{NO_GIT}"""
    result, _ = turn(qk, job, job["impl"], worktree, prompt, write=True)
    if gitops.git(worktree, "rev-parse", "HEAD") != head or \
            gitops.git(worktree, "symbolic-ref", "-q", "HEAD") != f"refs/heads/{integration['branch']}":
        raise Blocked(f"the worker moved {worktree} (commit or branch); only the harness commits. Inspect it")
    files = gitops.changed_paths(worktree)
    outside = [path for path in files if not owned(path, paths)]
    if outside:
        raise Blocked(f"the integration fix changed files no task owns: {', '.join(outside)}; restore {worktree}")
    if not files:
        raise Blocked("the integration fix produced no changes")
    integration["commit"] = commit_all(worktree, f"fix: integration of {job['slug']}")
    integration["verify"], integration["review"] = None, None
    integration["fix_rounds"] = integration.get("fix_rounds", 0) + 1
    return {"commit": integration["commit"], "files": files, "summary": result.get("summary", "")}


# --------------------------------------------------------------- integrate and publish


def integrate_run(job, qk):
    worktree = integration_worktree(job)
    if not gitops.is_clean(worktree):
        raise Blocked(f"{worktree} has uncommitted changes")
    for name, task in job["tasks"].items():
        tip = gitops.git(job["repo"], "rev-parse", f"refs/heads/{task['branch']}")
        if tip != task["commit"]:
            raise Blocked(f"{task['branch']} is at {tip[:12]}, not the commit {task['commit'][:12]} that was "
                          "checked and reviewed; a person looks")
    for name, task in job["tasks"].items():
        merge = gitops.git(worktree, "merge", "-q", "--no-ff", "-m", f"merge task {name}", task["commit"],
                           check=False)
        if merge.returncode != 0:
            gitops.git(worktree, "merge", "--abort", check=False)
            raise Blocked(f"task {name} does not merge cleanly into {job['integration']['branch']}: "
                          f"{(merge.stdout + merge.stderr).strip()[-300:]}; a person resolves it") from merge.native_error
    job["integration"]["merged"] = True
    job["integration"]["commit"] = gitops.git(worktree, "rev-parse", "HEAD")
    return {"commit": job["integration"]["commit"], "tasks": list(job["tasks"])}


def pr_open(job, qk):
    worktree = Path(job["integration"]["worktree"])
    if job.get("delegation"):
        return publication.open_pr(job, policy.plan_text(job))
    branch = job["integration"]["branch"]
    head = gitops.git(worktree, "rev-parse", "HEAD")
    if head != job["integration"]["commit"]:
        raise Blocked(f"{branch} moved since it was integrated and checked; check it again")
    permission = gitops.gh(worktree, "repo", "view", "--json", "viewerPermission", "--jq", ".viewerPermission")
    if permission not in ("ADMIN", "MAINTAIN", "WRITE"):
        raise Blocked(f"the active gh account cannot push to this repository (viewerPermission={permission or 'none'}); "
                      "run again with GH_TOKEN=\"$(gh auth token --user <account>)\" in front of the command")
    title = next((line[2:].strip() for line in policy.plan_text(job).splitlines() if line.startswith("# ")),
                 job["task"])[:72]
    body = state.job_dir(job["id"]) / "pr-body.md"
    body.write_text(policy.plan_text(job) + "\n---\nTasks: " + ", ".join(job["tasks"]) + "\n", encoding="utf-8")
    gitops.git(worktree, "push", "-q", "-u", "origin", f"{branch}:{branch}")
    existing = gitops.gh(worktree, "pr", "list", "--head", branch, "--state", "all", "--json", "url",
                         "--jq", ".[0].url // empty")
    job["pr_url"] = existing or gitops.gh(worktree, "pr", "create", "--base", job["base"], "--head", branch,
                                          "--title", title, "--body-file", str(body)).splitlines()[-1]
    return {"pr_url": job["pr_url"], "head": head}


ACTIONS = {"plan.write": plan_write, "contract.write": contract_write, "contract.review": contract_review,
           "build.run": build_run, "verify.run": verify_run, "review.run": review_run,
           # CI has its own claim/snapshot path; it must never wait while holding the job lock.
           "integrate.run": integrate_run, "pr.open": pr_open}

def run_ci(job_id, qk):
    """Claim under lock, poll outside it, and accept only a result still owned by this authority/head."""
    with state.locked(job_id) as job:
        try:
            policy.check(job, "pr.check")
        except policy.Refused as error:
            record(job, "pr.check", "refused", str(error), error=error)
            return {"status": "refused", "capability": "pr.check", "reason": str(error), "next": policy.next_step(job)}
        claim = {"id": secrets.token_hex(8), "pid": os.getpid(), "started": gitops.process_started(os.getpid()),
                 "since": now(),
                 "authority": job["delegation"]["sha256"], "binding": delegation.binding(job),
                 "head": job["integration"]["commit"], "pr_url": job["pr_url"]}
        job["ci_check"] = claim
        job["ci"] = {"head": claim["head"], "status": "pending", "checks": []}
        work = copy.deepcopy(job)
    deadline = time.monotonic() + publication.CI_TIMEOUT

    def validate(live):
        grant = live.get("delegation") or {}
        if live.get("ci_check") != claim or live.get("aborted") or grant.get("revoked") or \
                grant.get("sha256") != claim["authority"] or \
                grant.get("sha256") != delegation.digest({k: v for k, v in grant.items() if k != "sha256"}) or \
                delegation.binding(live) != claim["binding"] or live["integration"].get("commit") != claim["head"] or \
                live["pr_url"] != claim["pr_url"] or state.recovery_reason(live):
            raise delegation.GrantError("CI claim/head/authority changed; stale result is not accepted")

    def checkpoint():
        with state.locked(job_id) as live:
            validate(live)
            delegation.check(live, deadline=deadline)
            if work["ci"].get("status") != "success":
                live["ci"] = copy.deepcopy(work["ci"])

    status, reason, details, failure = "unknown", "CI check interrupted", {}, None
    try:
        details = publication.check_ci(work, deadline=deadline, check=checkpoint)
        status, reason = "done", ""
    except (gitops.GitError, delegation.GrantError, json.JSONDecodeError) as error:
        status, reason, failure = "blocked", str(error), error
    finally:
        with state.locked(job_id) as live:
            if live.get("ci_check") == claim:
                try:
                    validate(live)
                except delegation.GrantError as error:
                    status, reason, failure = "blocked", str(error), error
                else:
                    live["ci"] = work["ci"]
                if status == "unknown":
                    live["recovery_required"] = {"reason": reason}
                record(live, "pr.check", status, reason, error=failure)
                if not live.get("recovery_required"):
                    live.pop("ci_check", None)
            else:
                status, reason, details = "refused", "CI claim changed; no state was overwritten", {}
            step = policy.next_step(live)
    if status != "done":
        details = {}
    return dict(details, status=status, capability="pr.check", reason=diagnostics.safe_text(reason), next=step)



UNLOCKED = ("build.run", "review.run")  # on one task: the agent turn runs without holding the job lock


def run_unlocked(job_id, capability, qk, target, fix):
    """A task's build or review: checked and marked running under the lock, run on a copy without it, then
    merged back under the lock, so tasks of one job can build at the same time."""
    with state.locked(job_id) as job:
        try:
            policy.check(job, capability, target, fix=fix)
        except policy.Refused as refused:
            record(job, capability, "refused", str(refused), error=refused, target=target)
            return {"status": "refused", "capability": capability, "reason": diagnostics.safe_text(refused),
                    "next": policy.next_step(job)}
        job["tasks"][target]["running"] = {"capability": capability, "since": now(), "pid": os.getpid(),
                                           "started": gitops.process_started(os.getpid())}
        if job.get("delegation"):
            spec = policy.step_spec(job, capability, target)
            job["tasks"][target]["running"]["estimated_usd"] = (
                0 if spec.split(":", 1)[0] == "codex" else job["delegation"]["turn_estimate_usd"])
        work = copy.deepcopy(job)
        work["current"] = capability
        work["_budget_reserved"], work["_unlocked_turn"], work["_target"] = True, True, target
    seen = len(work.get("usage", []))
    status, reason, details, limit, failure = "unknown", "step did not return", {}, None, None
    try:
        if capability == "build.run":
            details = build_run(work, qk, target, fix=fix)
        else:
            details = review_run(work, qk, target)
        status, reason = "done", ""
    except Limited as error:
        status, reason, limit = "limited", str(error), error.limit
        details = {"limit": limit}
    except (Blocked, gitops.GitError, delegation.GrantError, json.JSONDecodeError) as error:
        status, reason, failure = "blocked", str(error), error
    except BaseException as error:
        failure = error
        reason = diagnostics.safe_text(str(getattr(error, "native_error", error)) or type(error).__name__)
        raise
    finally:
        with state.locked(job_id) as job:
            if work.get("recovery_required"):
                job["recovery_required"] = work["recovery_required"]
            if status == "unknown":
                job["recovery_required"] = {"reason": reason}
            job["tasks"][target] = work["tasks"][target]
            for entry in work.get("usage", [])[seen:]:
                existing = next((item for item in job.setdefault("usage", [])
                                 if item.get("events") == entry["events"]), None)
                if existing is None:
                    job["usage"].append(entry)
                else:
                    existing.update(entry)
            if limit:
                hold(job, capability, limit, reason)
            else:
                record(job, capability, status, reason, error=failure, target=target)
            if status == "done":
                job["tasks"][target]["running"]["completed"] = True
                state.save(job)  # positive step-result proof precedes clearing its marker
            uncertain = status == "unknown" or work.get("recovery_required") or \
                isinstance(failure, gitops.GitError) and failure.uncertain
            if not uncertain:
                job["tasks"][target].pop("running", None)
            step = policy.next_step(job)
    return dict(details, status=status, capability=capability, reason=diagnostics.safe_text(reason), next=step, task=target)


def run(job_id, capability, qk, target=None, *, expect_red=False, fix=False):
    """Check, act, record, and report {status, reason, next, ...}. The job lock is held throughout, except for
    a task's build or review, which runs on a copy so that several tasks can run at once."""
    if capability == "pr.check":
        return run_ci(job_id, qk)
    if capability in UNLOCKED and target not in (None, "integration"):
        with state.locked(job_id) as job:
            known = target in job["tasks"]
        if known:
            return run_unlocked(job_id, capability, qk, target, fix)
    with state.locked(job_id) as job:
        try:
            policy.check(job, capability, target, expect_red=expect_red, fix=fix)
        except policy.Refused as refused:
            record(job, capability, "refused", str(refused), error=refused, target=target)
            return {"status": "refused", "capability": capability, "reason": diagnostics.safe_text(refused),
                    "next": policy.next_step(job)}
        action = ACTIONS[capability]
        job["current"] = capability
        job["active_step"] = {"capability": capability, "pid": os.getpid(), "since": now()}
        state.save(job)
        try:
            if capability == "build.run" and target == "integration":
                details = integration_fix(job, qk)
            elif capability == "build.run":
                details = action(job, qk, target, fix=fix)
            elif capability == "contract.write":
                details = action(job, qk, fix=fix)
            elif capability == "verify.run":
                details = action(job, qk, target, expect_red=expect_red)
            elif capability == "review.run":
                details = action(job, qk, target)
            else:
                details = action(job, qk)
        except Limited as error:
            hold(job, capability, error.limit, str(error))
            job.pop("active_step", None)
            return {"status": "limited", "capability": capability, "reason": diagnostics.safe_text(error), "limit": error.limit,
                    "next": policy.next_step(job)}
        except (Blocked, gitops.GitError, delegation.GrantError, json.JSONDecodeError) as error:
            record(job, capability, "blocked", str(error), error=error, target=target)
            job.pop("active_step", None)
            return {"status": "blocked", "capability": capability, "reason": diagnostics.safe_text(error),
                    "next": policy.next_step(job)}
        except BaseException as error:
            reason = diagnostics.safe_text(str(getattr(error, "native_error", error)) or type(error).__name__)
            job["recovery_required"] = {"reason": reason}
            record(job, capability, "unknown", reason, error=error, target=target)
            raise
        job.pop("active_step", None)
        record(job, capability, "done")
        return dict(details, status="done", capability=capability, reason="", next=policy.next_step(job))


def approve(job_id, stage, *, delegated=False):
    """A human decision, or a technical stage advanced under an explicit existing grant."""
    with state.locked(job_id) as job:
        try:
            delegation.check(job)
            if delegated and not job.get("delegation"):
                raise policy.Refused("no user delegation authorizes advancing this stage")
            policy.check_approval(job, stage)
        except (policy.Refused, delegation.GrantError) as refused:
            return {"status": "refused", "stage": stage, "reason": str(refused), "next": policy.next_step(job)}
        job["approvals"][stage] = {"at": now(), "plan_sha256": job["plan"]["sha256"]}
        job["approvals"][stage]["actor"] = "delegated" if delegated else "user"
        if delegated:
            job["approvals"][stage]["authority"] = job["delegation"]["sha256"]
        record(job, f"approve {stage}", "done")
        job["log"][-1]["actor"] = "delegated" if delegated else "user"
        if delegated:
            job["log"][-1]["authority"] = job["delegation"]["sha256"]
        return {"status": "done", "stage": stage, "reason": "", "next": policy.next_step(job)}


def grant_fix(job_id, target, reason=""):
    """A person's decision to give a task or the integrated branch one more fix round after its own is used."""
    with state.locked(job_id) as job:
        try:
            policy.check_grant(job, target)
        except policy.Refused as refused:
            return {"status": "refused", "target": target, "reason": str(refused), "next": policy.next_step(job)}
        item = job["integration"] if target == "integration" else job["tasks"][target]
        item["granted_rounds"] = item.get("granted_rounds", 0) + 1
        record(job, f"grant-fix {target}", "done", reason)
        return {"status": "done", "target": target, "reason": "", "next": policy.next_step(job)}


def accept_contract(job_id, reason):
    """A person's decision to go on with a contract whose review still fails after its revision round."""
    with state.locked(job_id) as job:
        try:
            policy.check_accept(job, reason)
        except policy.Refused as refused:
            return {"status": "refused", "reason": str(refused), "next": policy.next_step(job)}
        contract, reason = job["contract"], reason.strip()
        contract["accepted"] = {"reason": reason, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                "findings": policy.serious(contract["review"])}
        record(job, "accept-contract", "done", reason)
        return {"status": "done", "reason": "", "next": policy.next_step(job)}
