"""State-machine regressions: a task cannot become ready on weak evidence."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from ai_dev_harness import process
from ai_dev_harness.errors import HarnessError
from ai_dev_harness.repository import snapshot
from ai_dev_harness.store import now, write_json
from ai_dev_harness.workflow import Harness


def config_text(check_argv: str = '["{python}", "-c", "print(\'ok\')"]') -> str:
    return f'''version = 1
context = ["context.md"]
context_max_chars = 16000

[limits]
max_attempts = 2
max_run_seconds = 900
agent_timeout_seconds = 300

[agents.generator]
provider = "codex"
max_turns = 20

[agents.evaluator]
provider = "codex"
max_turns = 20

[checks.unit]
argv = {check_argv}
timeout_seconds = 10
'''


class WorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "project"
        self.root.mkdir()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, capture_output=True)
        (self.root / "context.md").write_text("Project context\n", encoding="utf-8")
        self.config = self.root / "harness.toml"
        self.config.write_text(config_text(), encoding="utf-8")
        self.spec = self.root / "spec.md"
        self.spec.write_text("Build answer.py.\n", encoding="utf-8")
        self.harness = Harness(self.base / "harness-home")

    def task(self) -> str:
        self.harness.add_project("sample", self.root, self.config)
        return self.harness.new_task("sample", "Example", self.spec)["id"]

    def _agent(self, provider: str, role: str, prompt: str, **kwargs: object) -> dict:
        if role == "generator":
            (self.root / "answer.py").write_text("ANSWER = 42\n", encoding="utf-8")
            return {"ok": True, "summary": "implemented", "verdict": "implemented", "findings": [], "process": {}}
        return {"ok": True, "summary": "reviewed", "verdict": "approve", "findings": [], "process": {}}

    def test_successful_run_requires_fresh_evaluator_and_accepts_unchanged_bytes(self) -> None:
        task_id = self.task()
        calls: list[str] = []

        def agent(provider: str, role: str, prompt: str, **kwargs: object) -> dict:
            calls.append(role)
            return self._agent(provider, role, prompt, **kwargs)

        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=agent):
            result = self.harness.run(task_id)
        self.assertEqual(result["status"], "ready", result)
        self.assertEqual(calls, ["generator", "evaluator"])
        accepted = self.harness.accept(task_id)
        self.assertEqual(accepted["status"], "accepted", accepted)

    def test_runner_ownership_is_persisted_before_each_subprocess_call(self) -> None:
        task_id = self.task()
        observed: list[str] = []
        real_run_command = process.run_command

        def agent(provider: str, role: str, prompt: str, **kwargs: object) -> dict:
            runner = self.harness.store.read_task(task_id)["runner"]
            self.assertEqual(runner["phase"], role)
            self.assertEqual(Path(runner["process_metadata"]), Path(kwargs["output_dir"]) / "stdout.process.json")
            observed.append(role)
            return self._agent(provider, role, prompt, **kwargs)

        def check_command(argv: list[str], **kwargs: object) -> dict:
            runner = self.harness.store.read_task(task_id)["runner"]
            self.assertEqual(runner["phase"], "checks")
            self.assertEqual(Path(runner["process_metadata"]), Path(kwargs["stdout_path"]).with_suffix(".process.json"))
            observed.append("checks")
            return real_run_command(argv, **kwargs)

        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=agent):
            with patch("ai_dev_harness.workflow.process.run_command", side_effect=check_command):
                result = self.harness.run(task_id)
        self.assertEqual(result["status"], "ready", result)
        self.assertEqual(observed, ["generator", "checks", "evaluator"])

    def test_terminal_state_is_saved_with_charged_elapsed_time(self) -> None:
        task_id = self.task()
        terminal_saves: list[float] = []
        original_save = self.harness._save

        def save(task: dict) -> None:
            if task["status"] == "ready":
                terminal_saves.append(task["elapsed_seconds"])
            original_save(task)

        with patch.object(self.harness, "_save", side_effect=save):
            with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent):
                result = self.harness.run(task_id)
        self.assertEqual(result["status"], "ready", result)
        self.assertEqual(len(terminal_saves), 1)
        self.assertGreater(terminal_saves[0], 0)
        self.assertEqual(terminal_saves[0], self.harness.store.read_task(task_id)["elapsed_seconds"])

    def test_exhausted_run_does_not_erase_an_already_ready_result(self) -> None:
        self.config.write_text(config_text().replace("max_attempts = 2", "max_attempts = 1"), encoding="utf-8")
        task_id = self.task()
        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent):
            result = self.harness.run(task_id)
        self.assertEqual(result["status"], "ready", result)
        with patch("ai_dev_harness.workflow.providers.run_agent") as agent:
            with self.assertRaises(HarnessError):
                self.harness.run(task_id)
        agent.assert_not_called()
        status = self.harness.status(task_id)
        self.assertEqual(status["status"], "ready", status)
        self.assertTrue(status["evidence_current"], status)
        self.assertEqual(self.harness.accept(task_id)["status"], "accepted")

    def test_manual_check_then_review_is_required_before_accept(self) -> None:
        task_id = self.task()
        (self.root / "answer.py").write_text("ANSWER = 42\n", encoding="utf-8")
        checked = self.harness.check(task_id)
        self.assertEqual(checked["status"], "checked", checked)
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)
        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent) as agent:
            reviewed = self.harness.review(task_id)
        self.assertEqual(reviewed["status"], "ready", reviewed)
        self.assertEqual(agent.call_count, 1)
        self.assertEqual(agent.call_args.args[1], "evaluator")
        self.assertEqual(self.harness.accept(task_id)["status"], "accepted")

    def test_manual_review_refuses_stale_checks_without_agent_call(self) -> None:
        task_id = self.task()
        self.assertEqual(self.harness.check(task_id)["status"], "checked")
        (self.root / "answer.py").write_text("ANSWER = 42\n", encoding="utf-8")
        with patch("ai_dev_harness.workflow.providers.run_agent") as agent:
            with self.assertRaises(HarnessError):
                self.harness.review(task_id)
        agent.assert_not_called()
        self.assertNotEqual(self.harness.status(task_id)["status"], "ready")

    def test_failed_check_cannot_become_ready_or_accepted(self) -> None:
        self.config.write_text(config_text('["{python}", "-c", "raise SystemExit(7)"]'), encoding="utf-8")
        task_id = self.task()
        calls: list[str] = []

        def agent(provider: str, role: str, prompt: str, **kwargs: object) -> dict:
            calls.append(role)
            return self._agent(provider, role, prompt, **kwargs)

        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=agent):
            result = self.harness.run(task_id)
        self.assertNotEqual(result["status"], "ready", result)
        self.assertNotIn("evaluator", calls)
        self.assertLessEqual(result["attempts"], 2)
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)
        with patch("ai_dev_harness.workflow.providers.run_agent") as agent:
            with self.assertRaises(HarnessError):
                self.harness.run(task_id)
        agent.assert_not_called()
        self.assertEqual(self.harness.store.read_task(task_id)["attempts"], 2)

    def test_reviewer_rejection_cannot_become_ready(self) -> None:
        task_id = self.task()

        def agent(provider: str, role: str, prompt: str, **kwargs: object) -> dict:
            result = self._agent(provider, role, prompt, **kwargs)
            if role == "evaluator":
                result.update(verdict="changes_requested", findings=["More work needed"])
            return result

        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=agent):
            result = self.harness.run(task_id)
        self.assertNotEqual(result["status"], "ready", result)
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)

    def test_malformed_reviewer_result_cannot_become_ready(self) -> None:
        task_id = self.task()

        def agent(provider: str, role: str, prompt: str, **kwargs: object) -> dict:
            if role == "evaluator":
                # Even if an adapter incorrectly reports success, incomplete
                # structured output must not authorize acceptance.
                return {"ok": True, "verdict": "approve", "findings": [], "process": {}}
            return self._agent(provider, role, prompt, **kwargs)

        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=agent):
            result = self.harness.run(task_id)
        self.assertNotEqual(result["status"], "ready", result)
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)

    def test_reviewer_file_edit_invalidates_prior_checks(self) -> None:
        task_id = self.task()

        def agent(provider: str, role: str, prompt: str, **kwargs: object) -> dict:
            result = self._agent(provider, role, prompt, **kwargs)
            if role == "evaluator":
                (self.root / "answer.py").write_text("ANSWER = 99\n", encoding="utf-8")
            return result

        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=agent):
            result = self.harness.run(task_id)
        self.assertNotEqual(result["status"], "ready", result)
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)

    def test_changed_code_invalidates_ready_verification(self) -> None:
        task_id = self.task()
        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent):
            result = self.harness.run(task_id)
        self.assertEqual(result["status"], "ready", result)
        (self.root / "answer.py").write_text("ANSWER = 43\n", encoding="utf-8")
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)

    def test_changed_stored_config_invalidates_ready_verification(self) -> None:
        task_id = self.task()
        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent):
            result = self.harness.run(task_id)
        self.assertEqual(result["status"], "ready", result)
        project = self.harness.store.read_project("sample")
        project["config"]["agents"]["generator"]["max_turns"] = 21
        write_json(self.harness.store.project_path("sample"), project)
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)

    def test_changed_stored_spec_invalidates_ready_verification(self) -> None:
        task_id = self.task()
        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent):
            result = self.harness.run(task_id)
        self.assertEqual(result["status"], "ready", result)
        task = self.harness.store.read_task(task_id)
        task["spec"] = "Build answer.py with a different value."
        self.harness.store.write_task(task)
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)

    def test_check_that_changes_repository_cannot_pass(self) -> None:
        mutation = '["{python}", "-c", "from pathlib import Path; Path(\'tampered.txt\').write_text(\'x\')"]'
        self.config.write_text(config_text(mutation), encoding="utf-8")
        task_id = self.task()
        try:
            result = self.harness.check(task_id)
        except HarnessError:
            result = self.harness.status(task_id)
        self.assertNotEqual(result["status"], "ready", result)
        self.assertFalse(result.get("verification", {}).get("passed", False), result)

    def test_no_checks_config_is_rejected(self) -> None:
        self.config.write_text(config_text().split("[checks.unit]")[0], encoding="utf-8")
        with self.assertRaises(HarnessError):
            self.harness.add_project("sample", self.root, self.config)

    def test_aliases_of_same_checkout_share_lock(self) -> None:
        first = self.harness.add_project("one", self.root, self.config)
        second = self.harness.add_project("two", self.root, self.config)
        with self.harness.store.project_lock(Path(first["root"])):
            with self.assertRaises(HarnessError):
                with self.harness.store.project_lock(Path(second["root"])):
                    self.fail("An aliased checkout acquired its own lock")

    def test_sibling_running_record_blocks_all_mutations_across_aliases(self) -> None:
        self.harness.add_project("one", self.root, self.config)
        self.harness.add_project("two", self.root, self.config)
        owner = self.harness.new_task("one", "Owner", self.spec)["id"]
        run_id = self.harness.new_task("two", "Run", self.spec)["id"]
        check_id = self.harness.new_task("two", "Check", self.spec)["id"]
        accept_id = self.harness.new_task("two", "Accept", self.spec)["id"]
        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent):
            self.assertEqual(self.harness.run(accept_id)["status"], "ready")
        review_id = self.harness.new_task("two", "Review", self.spec)["id"]
        self.assertEqual(self.harness.check(review_id)["status"], "checked")
        self._mark_running(owner, 999999999)

        for action, task_id in (
            (self.harness.run, run_id),
            (self.harness.check, check_id),
            (self.harness.review, review_id),
            (self.harness.accept, accept_id),
        ):
            with self.subTest(action=action.__name__):
                before = self.harness.store.read_task(task_id)
                with patch("ai_dev_harness.workflow.providers.run_agent") as agent:
                    with self.assertRaises(HarnessError):
                        action(task_id)
                agent.assert_not_called()
                after = self.harness.store.read_task(task_id)
                self.assertEqual(after["status"], before["status"])
                self.assertEqual(after["review"], before["review"])

    def test_ignored_context_change_stales_ready_evidence(self) -> None:
        (self.root / ".gitignore").write_text("context.md\n", encoding="utf-8")
        task_id = self.task()
        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent):
            self.assertEqual(self.harness.run(task_id)["status"], "ready")
        old_snapshot = snapshot(self.root)
        (self.root / "context.md").write_text("Updated project context\n", encoding="utf-8")
        self.assertEqual(snapshot(self.root), old_snapshot, "Test context must be ignored by Git inventory")
        self.assertEqual(self.harness.status(task_id)["status"], "stale")
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)

    def test_ignored_context_change_beyond_embedding_limit_stales_evidence(self) -> None:
        (self.root / ".gitignore").write_text("context.md\n", encoding="utf-8")
        self.config.write_text(config_text().replace("context_max_chars = 16000", "context_max_chars = 8"), encoding="utf-8")
        (self.root / "context.md").write_text("A" * 128, encoding="utf-8")
        task_id = self.task()
        with patch("ai_dev_harness.workflow.providers.run_agent", side_effect=self._agent):
            self.assertEqual(self.harness.run(task_id)["status"], "ready")
        old_snapshot = snapshot(self.root)
        (self.root / "context.md").write_text("A" * 100 + "B" + "A" * 27, encoding="utf-8")
        self.assertEqual(snapshot(self.root), old_snapshot, "Test context must be ignored by Git inventory")
        self.assertEqual(self.harness.status(task_id)["status"], "stale")
        with self.assertRaises(HarnessError):
            self.harness.accept(task_id)

    def _mark_running(
        self, task_id: str, pid: int, host: str | None = None,
        *, phase: str = "run", process_metadata: Path | None = None,
    ) -> None:
        task = self.harness.store.read_task(task_id)
        task["status"] = "running"
        task["runner"] = {
            "pid": pid, "host": host or socket.gethostname(),
            "phase": phase, "started_at": now(),
        }
        if process_metadata is not None:
            task["runner"]["process_metadata"] = str(process_metadata)
        self.harness.store.write_task(task)

    def test_recover_dead_runner_preserves_remaining_budget(self) -> None:
        task_id = self.task()
        self._mark_running(task_id, 999999999)
        with patch("ai_dev_harness.workflow.os.kill", side_effect=ProcessLookupError):
            result = self.harness.recover(task_id)
        self.assertEqual(result["status"], "needs_attention", result)
        self.assertIsNone(result["runner"])
        self.assertIsNone(result["verification"])
        self.assertIsNone(result["review"])
        self.assertGreater(self.harness.status(task_id)["remaining_seconds"], 0)

    def test_recover_refuses_live_runner(self) -> None:
        task_id = self.task()
        self._mark_running(task_id, os.getpid())
        with self.assertRaises(HarnessError):
            self.harness.recover(task_id, confirm_stopped=True)
        self.assertEqual(self.harness.store.read_task(task_id)["status"], "running")

    def test_recover_refuses_live_child_group_after_runner_died(self) -> None:
        task_id = self.task()
        metadata = self.harness.store.artifacts(task_id) / "checks-old" / "0.stdout.process.json"
        write_json(metadata, {"finished": False, "host": socket.gethostname(), "pgid": 424242})
        self._mark_running(task_id, 999999999, phase="checks", process_metadata=metadata)
        with patch("ai_dev_harness.workflow.os.kill", side_effect=ProcessLookupError):
            with patch("ai_dev_harness.workflow.os.killpg", return_value=None):
                with self.assertRaises(HarnessError):
                    self.harness.recover(task_id, confirm_stopped=True)
        self.assertEqual(self.harness.store.read_task(task_id)["status"], "running")

    def test_missing_current_process_metadata_requires_explicit_confirmation(self) -> None:
        task_id = self.task()
        artifacts = self.harness.store.artifacts(task_id)
        old = artifacts / "generator-old" / "stdout.process.json"
        write_json(old, {"finished": True, "host": socket.gethostname(), "pgid": 12345})
        missing_current = artifacts / "generator-current" / "stdout.process.json"
        self._mark_running(task_id, 999999999, phase="generator", process_metadata=missing_current)
        with patch("ai_dev_harness.workflow.os.kill", side_effect=ProcessLookupError):
            with self.assertRaises(HarnessError):
                self.harness.recover(task_id)
        self.assertEqual(self.harness.store.read_task(task_id)["status"], "running")
        with patch("ai_dev_harness.workflow.os.kill", side_effect=ProcessLookupError):
            recovered = self.harness.recover(task_id, confirm_stopped=True)
        self.assertEqual(recovered["status"], "needs_attention")

    def test_recover_refuses_other_host(self) -> None:
        task_id = self.task()
        self._mark_running(task_id, 999999999, "other-host.example")
        with self.assertRaises(HarnessError):
            self.harness.recover(task_id)
        self.assertEqual(self.harness.store.read_task(task_id)["status"], "running")


if __name__ == "__main__":
    unittest.main()
