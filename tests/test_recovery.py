"""Unknown execution cannot acquire fresh model/writer authority, including manual jobs."""

import os
import time
from unittest import mock

from test_capabilities import Sandbox
from harness import capabilities, coordinator, gitops, qk_cli, state


class OwnerLivenessTests(Sandbox):
    """A PID can be reused after a reboot; the recorded start time tells the old owner from a new process."""

    def test_owner_needs_matching_start_time_when_one_was_recorded(self):
        live = os.getppid()
        self.assertTrue(state.owner_alive({"pid": os.getpid(), "started": gitops.process_started(os.getpid())}))
        self.assertFalse(state.owner_alive({"pid": live, "started": "Thu Jan  1 00:00:00 1970"}))
        self.assertTrue(state.owner_alive({"pid": live}))  # markers from older versions: PID only
        self.assertFalse(state.owner_alive({"pid": 999999, "started": "x"}))

    def test_start_time_does_not_depend_on_the_reader_time_zone(self):
        marker = {"pid": os.getpid(), "started": gitops.process_started(os.getpid())}
        zone = os.environ.get("TZ")
        self.addCleanup(lambda: (os.environ.update(TZ=zone) if zone else os.environ.pop("TZ", None), time.tzset()))
        for other in ("America/New_York", "Australia/Sydney"):
            os.environ["TZ"] = other
            time.tzset()
            self.assertTrue(state.owner_alive(marker), other)

    def test_unreadable_start_time_falls_back_to_the_pid(self):
        # Both paths: /proc present but unreadable (Linux), and no /proc with ps failing (macOS).
        for exists, patch in ((True, mock.patch.object(gitops.Path, "read_text", side_effect=OSError("denied"))),
                              (False, mock.patch.object(gitops.subprocess, "run", side_effect=OSError("no ps")))):
            with self.subTest(proc=exists), mock.patch.object(gitops.Path, "exists", return_value=exists), patch:
                self.assertIsNone(gitops.process_started(os.getpid()))
                self.assertTrue(state.owner_alive({"pid": os.getppid(), "started": "Thu Jan  1 00:00:00 1970"}))

    def test_linux_start_time_is_the_starttime_field_of_proc_stat(self):
        # Fields after the command name: state is field 3, starttime is field 22; a ")" in the name must not shift them.
        line = "4242 (odd) name) S " + " ".join(str(n) for n in range(4, 22)) + " 987654 23 24\n"
        with mock.patch.object(gitops.Path, "exists", return_value=True), \
                mock.patch.object(gitops.Path, "read_text", return_value=line):
            self.assertEqual(gitops.process_started(4242), "ticks:987654")

    def test_reused_pid_reports_the_stopped_task(self):
        job_id = self.new()
        with state.locked(job_id) as job:
            job["tasks"] = {"api": {"owns": ["api"], "running": {
                "capability": "build.run", "pid": os.getppid(), "started": "Thu Jan  1 00:00:00 1970"}}}
        self.assertIn("task api stopped", state.recovery_reason(state.load(job_id)))


class RecoveryTests(Sandbox):
    def test_manual_pending_receipt_is_on_disk_before_model_and_unknown_is_not_retried(self):
        job_id = self.new()
        def interrupted(*args, **kwargs):
            pending = state.load(job_id)
            self.assertEqual(pending["usage"][-1]["status"], "running")
            self.assertIn("active_step", pending)
            raise qk_cli.QkError("supervisor disappeared")
        with mock.patch.object(self.qk, "agent_run", side_effect=interrupted) as agent:
            reply = self.run_cap(job_id, "plan.write")
        self.assertEqual(reply["status"], "blocked")
        self.assertEqual(agent.call_count, 1)
        job = state.load(job_id)
        self.assertEqual(job["usage"][-1]["status"], "unknown")
        self.assertIn("recovery_required", job)
        self.assertTrue((state.job_dir(job_id) / job["diagnostic_ref"]).is_file())
        with mock.patch.object(self.qk, "agent_run") as agent:
            self.assertEqual(coordinator.run(job_id, self.qk)["stopped"], "blocked")
            self.assertEqual(self.run_cap(job_id, "plan.write")["status"], "refused")
            agent.assert_not_called()

    def test_missing_or_malformed_done_reply_is_unknown_not_free_failed(self):
        for data in (None, {"status": "done"}, {"status": "nonsense"},
                     {"contract": 2, "status": "done", "result": {"status": "done"}},
                     {"contract": True, "status": "done", "result": {"status": "done"}}):
            with self.subTest(data=data):
                job_id = self.new()
                with mock.patch.object(self.qk, "agent_run", return_value=qk_cli.Result(0, data, "")):
                    reply = self.run_cap(job_id, "plan.write")
                self.assertEqual(reply["status"], "blocked")
                self.assertEqual(state.load(job_id)["usage"][-1]["status"], "unknown")
                self.assertIn("recovery_required", state.load(job_id))

    def test_native_write_timeout_keeps_evidence_and_blocks_direct_retry(self):
        job_id = self.new()
        timeout = gitops.GitError("write outcome unknown", operation="git push", timed_out=True, effect="write")
        with mock.patch.dict(capabilities.ACTIONS, {"plan.write": mock.Mock(side_effect=timeout)}):
            self.assertEqual(self.run_cap(job_id, "plan.write")["status"], "blocked")
        job = state.load(job_id)
        self.assertEqual(job["recovery_required"]["operation"], "git push")
        self.assertTrue((state.job_dir(job_id) / job["diagnostic_ref"]).exists())
        with mock.patch.object(self.qk, "agent_run") as agent:
            self.assertEqual(self.run_cap(job_id, "plan.write")["status"], "refused")
            agent.assert_not_called()

    def test_legacy_failed_turn_and_interrupted_serial_step_are_not_cleared_by_pid(self):
        for kind in ("failed", "step"):
            with self.subTest(kind=kind):
                job_id = self.new()
                with state.locked(job_id) as job:
                    if kind == "failed":
                        job["usage"] = [{"spec": "codex:", "status": "failed", "usage": None}]
                    else:
                        job["active_step"] = {"pid": 999999, "capability": "plan.write"}
                with mock.patch.object(self.qk, "agent_run") as agent:
                    self.assertEqual(coordinator.run(job_id, self.qk)["stopped"], "blocked")
                    agent.assert_not_called()
                if kind == "step":
                    self.assertIn("active_step", state.load(job_id))

    def test_completed_codex_unknown_usd_is_not_unknown_execution(self):
        job_id = self.new()
        reply = self.run_cap(job_id, "plan.write")
        self.assertEqual(reply["status"], "done", reply)
        job = state.load(job_id)
        self.assertTrue(job["usage"][-1]["terminal"])
        self.assertFalse(state.recovery_reason(job))
        self.assertNotIn("active_step", job)

    def test_blocked_reply_and_capsule_redact_inherited_credentials(self):
        job_id = self.new()
        value = "private-inherited-test-credential"
        with mock.patch.dict("os.environ", GH_TOKEN=value), \
                mock.patch.dict(capabilities.ACTIONS, {"plan.write": mock.Mock(side_effect=capabilities.Blocked(value))}):
            reply = self.run_cap(job_id, "plan.write")
        self.assertNotIn(value, reply["reason"])
        job = state.load(job_id)
        self.assertNotIn(value, job["log"][-1]["reason"])
        self.assertNotIn(value, (state.job_dir(job_id) / job["diagnostic_ref"]).read_text())
