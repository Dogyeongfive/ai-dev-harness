"""Black-box checks for the public command-line contract."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import unittest


PYTHON = sys.executable
SOURCE = Path(__file__).resolve().parents[1] / "src"
TASK_ID = re.compile(r"\b[0-9a-f]{12}\b")


def config_text(context: str = "context.md") -> str:
    return f'''version = 1
context = ["{context}"]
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
argv = ["{{python}}", "-c", "print('ok')"]
timeout_seconds = 60
'''


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.home = self.base / "harness-home"
        self.project = self.base / "project"
        self.project.mkdir()
        (self.project / "context.md").write_text("Project context\n", encoding="utf-8")
        (self.project / "config.toml").write_text(config_text(), encoding="utf-8")
        (self.project / "task.md").write_text("Implement the requested change.\n", encoding="utf-8")
        subprocess.run(["git", "init", "-q", str(self.project)], check=True, capture_output=True)
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = str(SOURCE)
        self.env.pop("HARNESS_HOME", None)

    def cli(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [PYTHON, "-m", "ai_dev_harness", "--home", str(self.home), *args],
            cwd=cwd or self.base,
            env=self.env,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )

    def add_project(self, config: str | None = None) -> subprocess.CompletedProcess[str]:
        return self.cli(
            "project", "add", "sample", "--root", str(self.project),
            "--config", config or str(self.project / "config.toml"),
        )

    def test_project_task_and_context_commands(self) -> None:
        added = self.add_project()
        self.assertEqual(added.returncode, 0, added.stderr)

        listed = self.cli("project", "list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("sample", listed.stdout)

        created = self.cli("task", "new", "sample", "--title", "Example", "--spec", str(self.project / "task.md"))
        self.assertEqual(created.returncode, 0, created.stderr)
        match = TASK_ID.search(created.stdout)
        self.assertIsNotNone(match, created.stdout)
        task_id = match.group()

        status = self.cli("task", "status", task_id)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertIn(task_id, status.stdout)

        tasks = self.cli("task", "list")
        self.assertEqual(tasks.returncode, 0, tasks.stderr)
        self.assertIn(task_id, tasks.stdout)

        context = self.cli("task", "context", task_id, "--role", "lead")
        self.assertEqual(context.returncode, 0, context.stderr)
        self.assertIn("Implement the requested change", context.stdout)

    def test_relative_config_path_resolves_from_cwd(self) -> None:
        nested = self.project / "settings"
        nested.mkdir()
        (nested / "harness.toml").write_text(config_text(), encoding="utf-8")
        result = self.add_project("project/settings/harness.toml")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_invalid_task_reports_error_without_traceback(self) -> None:
        result = self.cli("task", "status", "deadbeef0000")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_failed_check_exits_nonzero_without_traceback(self) -> None:
        (self.project / "config.toml").write_text(
            config_text().replace("print('ok')", "raise SystemExit(7)"), encoding="utf-8",
        )
        self.assertEqual(self.add_project().returncode, 0)
        created = self.cli("task", "new", "sample", "--title", "Example", "--spec", str(self.project / "task.md"))
        self.assertEqual(created.returncode, 0, created.stderr)
        task_id = TASK_ID.search(created.stdout).group()
        checked = self.cli("task", "check", task_id)
        self.assertNotEqual(checked.returncode, 0)
        self.assertIn("needs_attention", checked.stdout)
        self.assertNotIn("Traceback", checked.stdout + checked.stderr)

    def test_home_inside_project_is_rejected(self) -> None:
        self.home = self.project / ".harness-state"
        result = self.add_project()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stdout + result.stderr)

    def test_recover_requires_explicit_confirmation_for_missing_launch_metadata(self) -> None:
        self.assertEqual(self.add_project().returncode, 0)
        created = self.cli("task", "new", "sample", "--title", "Example", "--spec", str(self.project / "task.md"))
        self.assertEqual(created.returncode, 0, created.stderr)
        match = TASK_ID.search(created.stdout)
        self.assertIsNotNone(match, created.stdout)
        task_id = match.group()
        record_path = self.home / "tasks" / f"{task_id}.json"
        record = json.loads(record_path.read_text(encoding="utf-8"))
        record["status"] = "running"
        record["runner"] = {
            "pid": 999999999,
            "host": socket.gethostname(),
            "phase": "generator",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "process_metadata": str(self.home / "runs" / task_id / "generator-new" / "stdout.process.json"),
        }
        record_path.write_text(json.dumps(record), encoding="utf-8")
        denied = self.cli("task", "recover", task_id)
        self.assertNotEqual(denied.returncode, 0)
        self.assertNotIn("Traceback", denied.stdout + denied.stderr)
        confirmed = self.cli("task", "recover", task_id, "--confirm-stopped")
        self.assertEqual(confirmed.returncode, 0, confirmed.stderr)
        self.assertIn("needs_attention", confirmed.stdout)

    def test_context_file_cannot_escape_project(self) -> None:
        (self.base / "secret.txt").write_text("out of scope\n", encoding="utf-8")
        (self.project / "config.toml").write_text(config_text("../secret.txt"), encoding="utf-8")
        result = self.add_project()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
