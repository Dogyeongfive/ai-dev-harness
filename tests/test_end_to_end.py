"""Exercise the real CLI, subprocess adapters, checks, review and acceptance offline."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.project = self.base / "project with spaces"
        self.project.mkdir()
        subprocess.run(["git", "init", "-q", str(self.project)], check=True)
        (self.project / "calculator.py").write_text("def add(a, b):\n    return a + b + 1\n")
        (self.project / "check.py").write_text("from calculator import add\nassert add(2, 3) == 5\nassert add(-2, 2) == 0\n")
        (self.project / ".gitignore").write_text("__pycache__/\n")
        self.config = self.base / "project.toml"
        self.config.write_text('version=1\ncontext=["calculator.py"]\n[limits]\nmax_attempts=2\n[checks.unit]\nargv=["{python}","check.py"]\n')
        self.spec = self.base / "task.md"
        self.spec.write_text("Fix add so it returns the sum. Keep the checks intact.")
        self.bin = self.base / "bin"
        self.bin.mkdir()
        fake = self.bin / "codex"
        fake.write_text("#!" + sys.executable + '\n' + '''import json, os, pathlib, sys
prompt = sys.stdin.read()
assert "Fix add so it returns the sum" in prompt
args = sys.argv
role = "generator" if args[args.index("--sandbox") + 1] == "workspace-write" else "evaluator"
assert "--ephemeral" in args
assert "--dangerously-bypass-approvals-and-sandbox" not in args
with open(os.environ["FAKE_CALLS"], "a") as stream:
    stream.write(role + "\\n")
if role == "generator":
    if os.environ.get("FAKE_NO_EDIT") != "1":
        pathlib.Path("calculator.py").write_text("def add(a, b):\\n    return a + b\\n")
    result = {"summary": "Implemented sum", "verdict": "implemented", "findings": []}
else:
    assert "Previous verification feedback" not in prompt
    assert "return a + b + 1" not in pathlib.Path("calculator.py").read_text()
    result = {"summary": "Inspected sum and check results", "verdict": "approve", "findings": []}
print(json.dumps(result))
''')
        fake.chmod(0o755)
        self.calls = self.base / "calls.log"
        self.env = {**os.environ, "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", ""),
                    "FAKE_CALLS": str(self.calls)}
        self.command = [sys.executable, "-m", "ai_dev_harness", "--home", str(self.base / "state")]
        self.cli("project", "add", "demo", "--root", str(self.project), "--config", str(self.config))
        self.task = self.cli("task", "new", "demo", "--title", "Fix sum", "--spec", str(self.spec)).stdout.strip()

    def cli(self, *args, expected=0):
        result = subprocess.run([*self.command, *args], env=self.env, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def test_offline_implementation_to_acceptance(self):
        run = json.loads(self.cli("task", "run", self.task).stdout)
        self.assertEqual(run["status"], "ready")
        self.assertEqual(self.calls.read_text().splitlines(), ["generator", "evaluator"])
        self.assertEqual(json.loads(self.cli("task", "accept", self.task).stdout)["status"], "accepted")
        self.assertTrue((self.base / "state" / "runs" / self.task / "HANDOFF.md").is_file())
        self.assertEqual({p.name for p in self.project.iterdir()} - {".git", "__pycache__"},
                         {"calculator.py", "check.py", ".gitignore"})

    def test_failed_checks_exhaust_attempts_without_reviewer_or_acceptance(self):
        self.env["FAKE_NO_EDIT"] = "1"
        run = json.loads(self.cli("task", "run", self.task, expected=1).stdout)
        self.assertEqual(run["status"], "needs_attention")
        self.assertEqual(run["attempts"], 2)
        self.assertEqual(self.calls.read_text().splitlines(), ["generator", "generator"])
        self.cli("task", "accept", self.task, expected=2)
        self.cli("task", "run", self.task, expected=2)
        self.assertEqual(self.calls.read_text().splitlines(), ["generator", "generator"])


if __name__ == "__main__":
    unittest.main()
