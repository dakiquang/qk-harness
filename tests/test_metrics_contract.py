"""Contract for durable turn timing and completeness of reported metrics."""

import json
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from harness import capabilities, evaluate, qk_cli, state


class TurnTimingContract(unittest.TestCase):
    def run_turn(self, reply, *, parallel=False):
        # Exercise the real state persistence, with only the agent boundary replaced.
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
            return observed[0], saved

    def timestamp(self, value):
        self.assertIsInstance(value, str)
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        self.assertIsNotNone(parsed.utcoffset())
        return parsed

    def test_terminal_receipts_have_stable_durable_timing(self):
        cases = [
            (0, {"contract": 1, "status": "done", "result": {}, "seconds": 3}),
            (2, {"contract": 1, "status": "blocked", "seconds": 3}),
            (2, {"contract": 1, "status": "needs_input", "seconds": 3}),
            (2, {"contract": 1, "status": "blocked", "seconds": 3,
                 "limit": {"runtime": "test", "reset_at": None}}),
        ]
        for parallel in (False, True):
            for code, data in cases:
                with self.subTest(parallel=parallel, status=data["status"], limit=data.get("limit")):
                    pending, saved = self.run_turn(qk_cli.Result(code, data, ""), parallel=parallel)
                    self.assertEqual(pending["status"], "running")
                    start = self.timestamp(pending.get("started_at"))
                    self.assertIsNone(pending.get("finished_at"))
                    self.assertEqual(saved.get("started_at"), pending["started_at"])
                    self.assertGreaterEqual(self.timestamp(saved.get("finished_at")), start)
                    self.assertEqual(saved["seconds"], 3)

    def test_unknown_execution_never_claims_finish(self):
        cases = [qk_cli.QkError("transport failed"), OSError("transport failed"),
                 qk_cli.Result(0, {"contract": 1, "status": "done"}, ""),
                 qk_cli.Result(0, {"contract": 1, "status": "running"}, "")]
        for parallel in (False, True):
            for reply in cases:
                with self.subTest(parallel=parallel, reply=repr(reply)):
                    pending, saved = self.run_turn(reply, parallel=parallel)
                    self.timestamp(pending.get("started_at"))
                    self.assertIsNone(pending.get("finished_at"))
                    self.assertEqual(saved.get("started_at"), pending["started_at"])
                    self.assertEqual(saved["status"], "unknown")
                    self.assertIsNone(saved.get("finished_at"))


class TotalsCompletenessContract(unittest.TestCase):
    def test_missing_null_zero_and_partial_sums(self):
        result = evaluate.totals({"usage": [
            {"usage": {"input": 10, "cached": 4, "output": 3, "cost_usd": 1.25}, "seconds": 2},
            {"usage": {"input": 2, "cached": 1, "output": 5, "cost_usd": 0}, "seconds": 0},
            {"usage": {"input": 1, "cached": 0, "output": 1, "cost_usd": None}, "seconds": None},
            {"usage": {"input": 0, "cached": 0, "output": 1}, "seconds": 4},
            {"usage": None},
            {},
        ]})
        expected = {"turns": 6, "input": 13, "cached": 5, "output": 10, "tokens": 23,
                    "unreported": 2, "cost_usd": 1.25, "seconds": 6,
                    "cost_unreported": 4, "seconds_unreported": 3}
        for key, value in expected.items():
            with self.subTest(metric=key):
                self.assertEqual(result[key], value)

    def test_zero_is_reported_and_empty_totals_are_complete(self):
        for entries in ([], [{"usage": {"cost_usd": 0}, "seconds": 0}]):
            with self.subTest(entries=entries):
                result = evaluate.totals({"usage": entries})
                self.assertEqual(result["cost_usd"], 0)
                self.assertEqual(result["seconds"], 0)
                self.assertEqual(result["cost_unreported"], 0)
                self.assertEqual(result["seconds_unreported"], 0)

    def test_missing_values_can_produce_zero_partial_sums(self):
        result = evaluate.totals({"usage": [{"usage": None, "seconds": None}, {}]})
        self.assertEqual(result["cost_usd"], 0)
        self.assertEqual(result["seconds"], 0)
        self.assertEqual(result["cost_unreported"], 2)
        self.assertEqual(result["seconds_unreported"], 2)
        self.assertEqual(result["unreported"], 2)


if __name__ == "__main__":
    unittest.main()
