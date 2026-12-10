"""The eight capabilities on a sample project, with a stand-in qk and a scripted agent: order, gates and limits."""

import contextlib
import io
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fake_qk  # noqa: E402
from failure_capture import FailureCaptureMixin  # noqa: E402
from harness import __main__ as cli, capabilities, coordinator, gitops, policy, qk_cli, state  # noqa: E402


AGENT = Path(__file__).resolve().parent / "fake_agent.py"
IDENTITY = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid"}
GH = '''#!/bin/sh
echo "$@" >> "$FAKE_GH_LOG"
case "$1 $2" in
  "pr list") grep -q "^pr create" "$FAKE_GH_LOG" 2>/dev/null && echo "https://github.com/example/project/pull/7"; exit 0 ;;
  "pr create") echo "https://github.com/example/project/pull/7" ;;
  "repo view") echo "${FAKE_GH_PERMISSION:-WRITE}" ;;
esac
'''


def sh(cwd, *args):
    return subprocess.run(list(args), cwd=str(cwd), check=True, capture_output=True, text=True).stdout.strip()


class Sandbox(FailureCaptureMixin, unittest.TestCase):
    """A sample project with a bare remote, a stand-in qk and gh, and helpers; no tests of its own."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.tmp = Path(directory.name).resolve()
        upstream = self.tmp / "qk"
        sha = fake_qk.make_repo(upstream)
        self.lock = self.tmp / "qk.lock"
        self.lock.write_text(json.dumps({"repo": str(upstream), "tag": "v9.9.9", "sha": sha, "contract": 1}))
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(GH)
        (bin_dir / "gh").chmod(0o755)
        self.gh_log = self.tmp / "gh.log"
        settings = mock.patch.dict(os.environ, dict(
            IDENTITY, QK_HARNESS_STATE_DIR=str(self.tmp / "state"), FAKE_QK_AGENT=str(AGENT), FAKE_AGENT="",
            FAKE_GH_LOG=str(self.gh_log), PATH=str(bin_dir) + os.pathsep + os.environ["PATH"]))
        settings.start()
        self.addCleanup(settings.stop)
        # In-process runs see an idle host, so pace never kicks in; `python -m harness` subprocesses still read the real one.
        idle = mock.patch.object(coordinator, "host_readings", return_value=(1 << 40, 0.0, 8))
        idle.start()
        self.addCleanup(idle.stop)
        self.remote = self.tmp / "remote.git"
        sh(self.tmp, "git", "init", "-q", "--bare", str(self.remote))
        self.repo = self.tmp / "project"
        (self.repo / "tests").mkdir(parents=True)
        (self.repo / "README.md").write_text("project\n")
        (self.repo / "tests" / "test_base.py").write_text(
            "import unittest\n\n\nclass Base(unittest.TestCase):\n    def test_ok(self):\n        pass\n")
        for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-qm", "base"),
                     ("remote", "add", "origin", str(self.remote))):
            sh(self.repo, "git", *args)
        self.qk = qk_cli.open_locked(self.lock)

    def new(self, size="medium"):
        job_id = state.new_job(self.repo, "Add a greeting API and CLI", size, "main", "codex:", "claude:",
                               task_review=True)["id"]
        self._diagnostic_context = {"job": job_id}
        return job_id

    def run_cap(self, job_id, capability, target=None, **flags):
        self._diagnostic_context = {"job": job_id, "capability": capability, "target": target}
        reply = capabilities.run(job_id, capability, self.qk, target, **flags)
        self._diagnostic_context.update({key: reply[key] for key in
                                         ("reason", "operation", "returncode", "signal", "timed_out", "cleanup",
                                          "head", "authority_hash", "evidence", "artifacts", "stdout", "stderr")
                                         if key in reply})
        return reply

    def advance(self, job_id, until=None, agent=""):
        """Run `next` until a person must act, `until` matches, or the job is done; return the last reply."""
        reply = {}
        with mock.patch.dict(os.environ, {"FAKE_AGENT": agent}):
            for _ in range(40):
                step = policy.next_step(state.load(job_id))
                if until and step.startswith(until) or not step.split()[0] in policy.CAPABILITIES:
                    return step, reply
                words = step.split()
                target = next((word for word in words[2:] if not word.startswith("--")), None)
                reply = self.run_cap(job_id, words[0], target, expect_red="--expect-red" in words,
                                     fix="--fix" in words)
                if reply["status"] != "done":
                    return step, reply
        self.fail("the job did not settle")


class CapabilityTests(Sandbox):
    # --- end to end

    def test_unlocked_success_reasons_in_replies_and_log(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id, until=f"build.run {job_id} api")
        build = self.run_cap(job_id, "build.run", "api")
        self.assertEqual((build["status"], build["reason"], build["next"]),
                         ("done", "", f"verify.run {job_id} api"))
        self.assertTrue(build["commit"])
        self.run_cap(job_id, "verify.run", "api")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["--lock", str(self.lock), "review.run", job_id, "api"]), 0)
        review = json.loads(output.getvalue())
        self.assertEqual((review["status"], review["reason"], review["next"]),
                         ("done", "", f"build.run {job_id} cli"))
        job = state.load(job_id)
        self.assertEqual(job["tasks"]["api"]["commit"], build["commit"])
        self.assertEqual(job["tasks"]["api"]["review"]["commit"], build["commit"])
        self.assertNotIn("running", job["tasks"]["api"])
        for capability in ("build.run", "review.run"):
            entry = next(entry for entry in job["log"] if entry["capability"] == capability)
            self.assertEqual((entry["status"], entry["reason"]), ("done", ""))
            receipt = next(entry for entry in job["usage"]
                           if entry["capability"] == capability and entry["target"] == "api")
            self.assertEqual((receipt["status"], receipt["terminal"]), ("done", True))
            self.assertIn("finished_at", receipt)

    def test_unlocked_failures_preserve_reasons_and_recovery(self):
        cases = (("blocked", capabilities.Blocked("blocked detail")),
                 ("limited", capabilities.Limited("limited detail", {"runtime": "codex", "reset_at": None})),
                 ("unknown", RuntimeError("unexpected detail")),
                 ("recovery", capabilities.Blocked("supervisor lost")))
        for capability, action in (("build.run", "build_run"), ("review.run", "review_run")):
            for kind, error in cases:
                with self.subTest(capability=capability, kind=kind):
                    job_id = self.new()
                    self.advance(job_id)
                    capabilities.approve(job_id, "plan")
                    self.advance(job_id, until=f"{capability} {job_id} api")

                    def fail(work, *args, **kwargs):
                        if kind == "recovery":
                            work["recovery_required"] = {"reason": "execution uncertain"}
                        raise error

                    with mock.patch.object(capabilities, action, side_effect=fail):
                        if kind == "unknown":
                            with self.assertRaisesRegex(RuntimeError, "unexpected detail"):
                                self.run_cap(job_id, capability, "api")
                        else:
                            reply = self.run_cap(job_id, capability, "api")
                            self.assertEqual((reply["status"], reply["reason"]),
                                             ("blocked" if kind == "recovery" else kind, str(error)))
                    job = state.load(job_id)
                    entry = job["log"][-1]
                    self.assertEqual((entry["capability"], entry["status"], entry["reason"]),
                                     (capability, "blocked" if kind == "recovery" else kind, str(error)))
                    if kind != "limited":
                        self.assertTrue((state.job_dir(job_id) / entry["diagnostic_ref"]).is_file())
                    if kind in ("unknown", "recovery"):
                        self.assertEqual(job["recovery_required"]["reason"],
                                         str(error) if kind == "unknown" else "execution uncertain")
                        self.assertIn("running", job["tasks"]["api"])
                    else:
                        self.assertNotIn("recovery_required", job)
                        self.assertNotIn("running", job["tasks"]["api"])
                    if kind == "limited":
                        self.assertIn("codex", job["limits"])

    def test_medium_job_runs_to_one_pull_request_with_one_gate(self):
        job_id = self.new()
        step, _ = self.advance(job_id)
        self.assertEqual(step, f"approve {job_id} plan")
        self.assertEqual(capabilities.approve(job_id, "plan")["status"], "done")
        step, reply = self.advance(job_id)
        self.assertTrue(step.startswith("done: a person reviews and merges"), (step, reply))
        job = state.load(job_id)
        self.assertEqual(job["pr_url"], "https://github.com/example/project/pull/7")
        self.assertTrue(job["contract"]["red"])
        self.assertEqual(sorted(job["tasks"]), ["api", "cli"])
        pushed = sh(self.remote, "git", "log", "--format=%s", f"qk/{job['slug']}").splitlines()
        self.assertEqual(pushed[:2], ["merge task cli", "merge task api"])
        self.assertEqual(sorted(pushed[2:]), sorted([f"feat: api for {job['slug']}", f"feat: cli for {job['slug']}",
                                                     f"test: contract for {job['slug']}", "base"]))
        self.assertIn("pr create --base main --head qk/" + job["slug"], self.gh_log.read_text())
        self.assertEqual(sh(self.repo, "git", "status", "--porcelain"), "")  # the user's checkout is untouched
        self.assertEqual(sh(self.repo, "git", "rev-parse", "--abbrev-ref", "HEAD"), "main")

    # --- order and refusals (A6)

    def test_every_capability_called_too_early_is_refused_with_the_next_step(self):
        job_id = self.new()
        for capability, target in (("contract.write", None), ("contract.review", None), ("build.run", "api"),
                                   ("verify.run", "integration"), ("review.run", "integration"),
                                   ("integrate.run", None), ("pr.open", None)):
            with self.subTest(capability=capability):
                reply = self.run_cap(job_id, capability, target)
                self.assertEqual((reply["status"], reply["next"]), ("refused", f"plan.write {job_id}"))
                self.assertTrue(reply["reason"])
        self.run_cap(job_id, "plan.write")
        reply = self.run_cap(job_id, "contract.write")
        self.assertEqual((reply["status"], reply["reason"], reply["next"]),
                         ("refused", "the plan is not approved", f"approve {job_id} plan"))
        refused = [entry for entry in state.load(job_id)["log"] if entry["status"] == "refused"]
        self.assertEqual(len(refused), 8)
        self.assertEqual(state.load(job_id)["contract"], None)  # nothing ran

    def test_a_manual_call_gets_the_same_refusal_as_the_coordinator(self):
        job_id = self.new()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status = cli.main(["--lock", str(self.lock), "build.run", job_id, "api"])
        reply = json.loads(output.getvalue())
        self.assertEqual((status, reply["status"], reply["next"]), (2, "refused", f"plan.write {job_id}"))

    def test_build_is_refused_until_the_contract_is_reviewed_and_red(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id, until=f"contract.review")
        reply = self.run_cap(job_id, "build.run", "api")
        self.assertEqual((reply["status"], reply["reason"]), ("refused", "the contract has not passed its review"))
        self.run_cap(job_id, "contract.review")
        reply = self.run_cap(job_id, "build.run", "api")
        self.assertEqual(reply["reason"], "the contract tests were not shown to fail before the build")
        self.assertEqual(reply["next"], f"verify.run {job_id} integration --expect-red")

    # --- gates (A12)

    def test_large_job_stops_after_each_stage_and_pr_needs_the_integration_approval(self):
        job_id = self.new("large")
        stops = []
        for stage in ("plan", "contract", "build", "integrate"):
            step, _ = self.advance(job_id)
            stops.append(step)
            if stage == "integrate":
                reply = self.run_cap(job_id, "pr.open")
                self.assertEqual((reply["status"], reply["reason"]),
                                 ("refused", "the integration stage is not approved"))
            self.assertEqual(capabilities.approve(job_id, stage)["status"], "done")
        self.assertEqual(stops, [f"approve {job_id} {stage}" for stage in ("plan", "contract", "build", "integrate")])
        step, _ = self.advance(job_id)
        self.assertTrue(step.startswith("done:"), step)

    def test_large_build_waits_for_the_contract_approval(self):
        job_id = self.new("large")
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id)
        reply = self.run_cap(job_id, "build.run", "api")
        self.assertEqual((reply["status"], reply["reason"], reply["next"]),
                         ("refused", "the contract stage is not approved", f"approve {job_id} contract"))

    def test_approvals_follow_the_job_size_and_readiness(self):
        job_id = self.new()
        self.assertEqual(capabilities.approve(job_id, "plan")["reason"], "there is no plan to approve yet")
        self.advance(job_id)
        reply = capabilities.approve(job_id, "contract")
        self.assertEqual(reply["status"], "refused")
        self.assertIn("has no contract gate", reply["reason"])
        large = self.new("large")
        self.advance(large)
        self.assertIn("contract must pass its review", capabilities.approve(large, "contract")["reason"])

    def test_an_approval_holds_only_for_the_plan_it_was_given_on(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        plan = Path(state.load(job_id)["plan"]["file"])
        plan.write_text(plan.read_text() + "\nOne more requirement.\n")
        reply = self.run_cap(job_id, "contract.write")
        self.assertEqual(reply["status"], "refused")
        self.assertIn("changed after it was written", reply["reason"])

    # --- limits enforced in code

    def test_a_contract_that_already_passes_stops_the_job(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        step, reply = self.advance(job_id, agent="weak-contract")
        self.assertEqual(reply["red"], False)
        self.assertIn("already pass before any build", step)
        self.assertEqual(self.run_cap(job_id, "build.run", "api")["status"], "refused")

    def test_workers_may_not_leave_their_paths_or_commit(self):
        for deviation, reason in (("outside", "does not own: README.md"), ("commit", "only the harness commits")):
            with self.subTest(deviation=deviation):
                job_id = self.new()
                self.advance(job_id)
                capabilities.approve(job_id, "plan")
                step, reply = self.advance(job_id, agent=deviation)
                self.assertEqual(reply["status"], "blocked")
                self.assertIn(reason, reply["reason"])
                self.assertIsNone(state.load(job_id)["tasks"]["api"]["commit"])

    def test_one_fix_round_then_a_person_decides(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        step, _ = self.advance(job_id, until=f"build.run {job_id} api --fix", agent="broken")
        self.assertEqual(step, f"build.run {job_id} api --fix")
        step, reply = self.advance(job_id, agent="findings")
        self.assertEqual(step, "a person decides: task api has serious review findings that a fix round cannot take")
        task = state.load(job_id)["tasks"]["api"]
        self.assertEqual(task["fix_rounds"], 1)
        self.assertEqual(self.run_cap(job_id, "build.run", "api", fix=True)["reason"],
                         "task api has no fix round left or nothing to fix")

    def test_a_person_can_grant_one_more_fix_round(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id, until=f"build.run {job_id} api --fix", agent="broken")
        step, _ = self.advance(job_id, agent="findings")
        self.assertTrue(step.startswith("a person decides: task api"), step)
        for target, reason in (("nope", "no task 'nope' in the plan"),
                               ("cli", "task cli has nothing a fix round can take"),
                               ("integration", "the integrated branch has nothing a fix round can take")):
            with self.subTest(target=target):
                reply = capabilities.grant_fix(job_id, target)
                self.assertEqual((reply["status"], reply["reason"]), ("refused", reason))
        reply = capabilities.grant_fix(job_id, "api", reason="the findings are worth one more try")
        self.assertEqual((reply["status"], reply["next"]), ("done", f"build.run {job_id} api --fix"))
        job = state.load(job_id)
        self.assertEqual(job["log"][-1]["capability"], "grant-fix api")
        self.assertEqual(job["log"][-1]["reason"], "the findings are worth one more try")
        self.assertEqual(capabilities.grant_fix(job_id, "api")["reason"], "task api can still take a fix round")
        step, reply = self.advance(job_id, agent="refix")
        self.assertNotIn("a person decides", step, reply)
        task = state.load(job_id)["tasks"]["api"]
        self.assertEqual((task["fix_rounds"], task["granted_rounds"]), (2, 1))
        self.assertTrue(policy.review_ok(task["review"]))

    def test_grant_fix_is_refused_when_the_job_cannot_use_it(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id, until=f"build.run {job_id} api --fix", agent="broken")
        self.advance(job_id, agent="findings")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.main(["grant-fix", job_id, "cli"]), 2)
        self.assertEqual(json.loads(out.getvalue())["status"], "refused")
        plan = Path(state.load(job_id)["plan"]["file"])
        text = plan.read_text()
        plan.write_text(text + "\nchanged\n")
        self.assertEqual(capabilities.grant_fix(job_id, "api")["reason"],
                         "the plan changed after it was written; restore it first")
        plan.write_text(text)
        with state.locked(job_id) as job:
            job["integration"]["merged"] = True
        self.assertEqual(capabilities.grant_fix(job_id, "api")["reason"],
                         "the tasks are already integrated; only the integrated branch can take a fix round now")
        with state.locked(job_id) as job:  # a round granted before integration cannot be spent after it
            job["tasks"]["api"]["granted_rounds"] = 1
            self.assertFalse(policy.next_step(job).startswith(f"build.run {job_id} api"), policy.next_step(job))
        for capability in ("build.run", "verify.run", "review.run"):
            self.assertEqual(self.run_cap(job_id, capability, "api", fix=capability == "build.run")["reason"],
                             "the tasks are already integrated; work on the integrated branch")
        coordinator.abort(job_id, "enough")
        self.assertEqual(capabilities.grant_fix(job_id, "api")["reason"], "the job is aborted")

    # --- accepting the contract's review findings

    def contract_decision(self, size="medium"):
        """A job whose contract review still fails after its revision round: a person decides."""
        job_id = self.new(size)
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        step, _ = self.advance(job_id, agent="contract-twice")
        self.assertTrue(step.startswith("a person decides: the contract review did not pass"), step)
        return job_id

    def test_accept_contract_is_refused_while_the_revision_round_is_left(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id, until=f"contract.write {job_id} --fix", agent="contract-twice")
        reply = capabilities.accept_contract(job_id, "good enough")
        self.assertEqual((reply["status"], reply["reason"]),
                         ("refused", f"the contract still has its revision round; run contract.write {job_id} --fix"))
        self.assertNotIn("accepted", state.load(job_id)["contract"])

    def test_accept_contract_is_refused_when_the_review_passed(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id, until=f"verify.run {job_id} integration --expect-red")
        reply = capabilities.accept_contract(job_id, "good enough")
        self.assertEqual((reply["status"], reply["reason"]),
                         ("refused", "the contract passed its review; there is nothing to accept"))

    def test_accept_contract_needs_a_reason(self):
        job_id = self.contract_decision()
        reply = capabilities.accept_contract(job_id, "   ")
        self.assertEqual((reply["status"], reply["reason"]), ("refused", "--reason must not be blank"))
        self.assertNotIn("accepted", state.load(job_id)["contract"])
        reply = capabilities.accept_contract(job_id, 1)
        self.assertEqual((reply["status"], reply["reason"]), ("refused", "--reason must not be blank"))
        self.assertNotIn("accepted", state.load(job_id)["contract"])

    def test_a_person_can_accept_the_contract_findings_and_the_job_goes_on(self):
        job_id = self.contract_decision()
        step = policy.next_step(state.load(job_id))
        self.assertIn(f"contract.review {job_id}", step)
        self.assertIn(f"accept-contract {job_id} --reason", step)
        reason = "stricter than the plan; accepted"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["accept-contract", job_id, "--reason", reason]), 0)
        job = state.load(job_id)
        contract = job["contract"]
        self.assertEqual(contract["accepted"]["reason"], reason)
        self.assertTrue(contract["accepted"]["findings"])
        self.assertEqual(contract["accepted"]["findings"], policy.serious(contract["review"]))
        self.assertEqual({key: job["log"][-1][key] for key in ("capability", "status", "reason")},
                         {"capability": "accept-contract", "status": "done", "reason": reason})
        self.assertEqual(policy.next_step(job), f"verify.run {job_id} integration --expect-red")
        reply = self.run_cap(job_id, "verify.run", "integration", expect_red=True)
        self.assertEqual((reply["status"], reply["red"]), ("done", True))
        reply = capabilities.accept_contract(job_id, reason)
        self.assertEqual((reply["status"], reply["reason"]),
                         ("refused", "the contract was already checked red; it can no longer change"))
        step, reply = self.advance(job_id)
        self.assertTrue(step.startswith("done:"), (step, reply))

    def test_an_accepted_large_contract_still_waits_for_its_gate(self):
        job_id = self.contract_decision("large")
        self.assertEqual(capabilities.accept_contract(job_id, "accepted")["status"], "done")
        step, _ = self.advance(job_id)
        self.assertEqual(step, f"approve {job_id} contract")
        reply = self.run_cap(job_id, "build.run", "api")
        self.assertEqual((reply["status"], reply["reason"]), ("refused", "the contract stage is not approved"))
        self.assertEqual(capabilities.approve(job_id, "contract")["status"], "done")

    def test_a_new_contract_review_clears_the_acceptance(self):
        job_id = self.contract_decision()
        self.assertEqual(capabilities.accept_contract(job_id, "accepted")["status"], "done")
        with mock.patch.dict(os.environ, {"FAKE_AGENT": "contract-twice"}):
            self.assertEqual(self.run_cap(job_id, "contract.review")["status"], "done")
        job = state.load(job_id)
        self.assertNotIn("accepted", job["contract"])
        self.assertTrue(policy.next_step(job).startswith("a person decides: the contract review did not pass"))

    def test_plans_must_be_checkable_and_split_cleanly(self):
        for deviation, reason in (("no-verify", "no non-empty ```qk-verify``` block"),
                                  ("overlap", "tasks own overlapping paths: api and cli")):
            with self.subTest(deviation=deviation):
                job_id = self.new()
                _, reply = self.advance(job_id, agent=deviation)
                self.assertEqual(reply["status"], "blocked")
                self.assertIn(reason, reply["reason"])
                self.assertIsNone(state.load(job_id)["plan"])

    def test_agent_turns_never_get_a_directory_that_holds_worktrees(self):
        log = self.tmp / "qk-calls.jsonl"
        job_id = self.new()
        with mock.patch.dict(os.environ, {"FAKE_QK_LOG": str(log)}):
            self.advance(job_id)
            capabilities.approve(job_id, "plan")
            self.advance(job_id)
        job = state.load(job_id)
        worktrees = [Path(job["integration"]["worktree"])] + [Path(t["worktree"]) for t in job["tasks"].values()]
        turns = [json.loads(line)["argv"] for line in log.read_text().splitlines()]
        added = [Path(argv[i + 1]) for argv in turns if argv[:2] == ["agent", "run"]
                 for i, word in enumerate(argv) if word == "--add-dir"]
        self.assertTrue(added)
        for directory in added:
            for worktree in worktrees:
                self.assertNotIn(directory, [worktree, *worktree.parents], (directory, worktree))

    def test_build_prompts_name_the_tasks_own_checks(self):
        log = self.tmp / "qk-calls.jsonl"
        job_id = self.new()
        with mock.patch.dict(os.environ, {"FAKE_QK_LOG": str(log)}):
            self.advance(job_id)
            capabilities.approve(job_id, "plan")
            self.advance(job_id)
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        tasks = state.load(job_id)["tasks"]
        for name, task in tasks.items():
            with self.subTest(task=name):
                prompts = [call["stdin"] for call in calls if call["argv"][:2] == ["agent", "run"]
                           and f"to build task `{name}`" in call["stdin"]]
                self.assertTrue(prompts)
                self.assertTrue(task["checks"])
                for prompt in prompts:
                    self.assertIn(f"This task is checked only by: {'; '.join(task['checks'])}.", prompt)
                    self.assertIn("other tasks may fail in this worktree", prompt)
                    self.assertIn("name it in your summary instead", prompt)

    def test_contract_writes_only_under_its_paths(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        _, reply = self.advance(job_id, agent="contract-outside")
        self.assertEqual(reply["status"], "blocked")
        self.assertIn("outside its paths: src/helper.py", reply["reason"])
        self.assertIsNone(state.load(job_id)["contract"])

    def test_expect_red_is_only_for_the_contract_on_the_integration_branch(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id, until=f"verify.run {job_id} api")
        reply = self.run_cap(job_id, "verify.run", "api", expect_red=True)
        self.assertEqual(reply["status"], "refused")
        self.assertIn("--expect-red only checks the contract", reply["reason"])
        self.assertTrue(state.load(job_id)["contract"]["red"])

    def test_integrate_merges_only_the_reviewed_commit(self):
        job_id = self.new()
        self.advance(job_id)
        capabilities.approve(job_id, "plan")
        self.advance(job_id, until=f"integrate.run {job_id}")
        worktree = Path(state.load(job_id)["tasks"]["api"]["worktree"])
        (worktree / "src" / "api" / "late.py").write_text("LATE = 1\n")
        sh(worktree, "git", "add", "-A")
        sh(worktree, "git", "commit", "-qm", "after review")
        reply = self.run_cap(job_id, "integrate.run")
        self.assertEqual(reply["status"], "blocked")
        self.assertIn("not the commit", reply["reason"])
        self.assertFalse(state.load(job_id)["integration"]["merged"])

    def test_changed_paths_names_both_sides_of_a_rename(self):
        (self.repo / "old.txt").write_text("x\n")
        sh(self.repo, "git", "add", "old.txt")
        sh(self.repo, "git", "commit", "-qm", "old")
        (self.repo / "old.txt").rename(self.repo / "src.txt")
        sh(self.repo, "git", "add", "-N", "src.txt")  # intent-to-add: the rename shows in the worktree column
        self.assertEqual(gitops.changed_paths(self.repo), ["old.txt", "src.txt"])
        sh(self.repo, "git", "add", "-A")  # staged rename
        self.assertEqual(gitops.changed_paths(self.repo), ["old.txt", "src.txt"])

    def test_owned_paths_must_be_normalised(self):
        self.assertIsNone(capabilities.clean_paths(["src/../README.md"]))
        self.assertIsNone(capabilities.clean_paths(["./src/"]))
        self.assertIsNone(capabilities.clean_paths(["/abs"]))
        self.assertEqual(capabilities.clean_paths(["src/api/", "tests"]), ["src/api/", "tests"])

    def test_plan_write_refuses_a_dirty_checkout(self):
        (self.repo / "README.md").write_text("edited\n")
        reply = self.run_cap(self.new(), "plan.write")
        self.assertEqual(reply["status"], "blocked")
        self.assertIn("uncommitted changes", reply["reason"])

    def test_start_refuses_a_reviewer_from_the_implementer_family(self):
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
            status = cli.main(["--lock", str(self.lock), "start", "--repo", str(self.repo), "--task", "x",
                               "--impl", "claude:", "--review", "claude:opus"])
        self.assertEqual(status, 2)
        self.assertIn("same model family", errors.getvalue())

    def test_status_reports_the_next_step(self):
        job_id = self.new()
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(["status", job_id]), 0)
        self.assertEqual(json.loads(output.getvalue())["next"], f"plan.write {job_id}")


class TurnTimingTests(unittest.TestCase):
    def test_turn_timing_persisted_for_terminal_and_unknown(self):
        cases = [
            (qk_cli.Result(0, {"contract": 1, "status": "done", "result": {}, "seconds": 3}, ""), "done"),
            (qk_cli.Result(2, {"contract": 1, "status": "blocked"}, ""), "blocked"),
            (qk_cli.Result(2, {"contract": 1, "status": "needs_input"}, ""), "needs_input"),
            (qk_cli.Result(2, {"contract": 1, "status": "blocked", "limit": {"runtime": "test"}}, ""),
             "limited"),
            (qk_cli.Result(0, {"contract": 1, "status": "done"}, ""), "unknown"),
            (qk_cli.Result(0, {"contract": 1, "status": "running"}, ""), "unknown"),
            (qk_cli.QkError("transport"), "unknown"),
            (OSError("transport"), "unknown"),
        ]
        for parallel in (False, True):
            for reply, expected in cases:
                with self.subTest(parallel=parallel, expected=expected, reply=repr(reply)):
                    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory:
                        root = Path(directory)
                        job = {"id": "20260101-000000-abcdef", "version": state.VERSION,
                               "tasks": {"task": {"running": {}}}, "usage": []}
                        if parallel:
                            job.update(_unlocked_turn=True, _target="task")
                        observed = []
                        with mock.patch.object(state, "job_dir", return_value=root):
                            state.save(job)

                            def agent_run(*args, **kwargs):
                                observed.append(json.loads((root / "state.json").read_text())["usage"][-1])
                                if isinstance(reply, Exception):
                                    raise reply
                                return reply

                            agent = mock.Mock(agent_run=agent_run)
                            try:
                                capabilities.turn(agent, job, "test:model", root.parent, "prompt", write=False)
                            except capabilities.Blocked:
                                pass
                            saved = json.loads((root / "state.json").read_text())["usage"][-1]
                        self.assertEqual(len(observed), 1)
                        pending = observed[0]
                        start = datetime.fromisoformat(pending["started_at"])
                        self.assertIsNotNone(start.utcoffset())
                        self.assertEqual(pending["status"], "running")
                        self.assertIsNone(pending.get("finished_at"))
                        self.assertEqual(saved["started_at"], pending["started_at"])
                        self.assertEqual(saved["status"], expected)
                        if expected == "unknown":
                            self.assertIsNone(saved.get("finished_at"))
                        else:
                            finish = datetime.fromisoformat(saved["finished_at"])
                            self.assertIsNotNone(finish.utcoffset())
                            self.assertGreaterEqual(finish, start)
                        if expected == "done":
                            self.assertEqual(saved["seconds"], 3)

    def test_turn_timing_clock_moves_backwards(self):
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]) as directory:
            root = Path(directory)
            job = {"id": "20260101-000000-abcdef", "version": state.VERSION, "usage": []}
            reply = qk_cli.Result(0, {"contract": 1, "status": "done", "result": {}}, "")
            with mock.patch.object(state, "job_dir", return_value=root), \
                    mock.patch.object(capabilities, "datetime") as clock:
                clock.now.side_effect = [start, start - timedelta(seconds=1)]
                capabilities.turn(mock.Mock(agent_run=mock.Mock(return_value=reply)), job,
                                  "test:model", root.parent, "prompt", write=False)
                saved = json.loads((root / "state.json").read_text())["usage"][-1]
            self.assertEqual(saved["started_at"], start.isoformat())
            self.assertEqual(saved["finished_at"], start.isoformat())


if __name__ == "__main__":
    unittest.main()
