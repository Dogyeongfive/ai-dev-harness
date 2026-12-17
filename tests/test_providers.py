"""Exercise CLI contracts with local fakes, never authenticated agent invocations."""

from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from ai_dev_harness.process import run_command
from ai_dev_harness.providers import run_agent


class ProviderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.env = mock.patch.dict(os.environ, {"PATH": str(self.bin) + os.pathsep + os.environ["PATH"]})
        self.env.start()
        self.addCleanup(self.env.stop)

    def fake(self, provider: str, body: str) -> None:
        path = self.bin / provider
        path.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8")
        path.chmod(0o755)

    def run_fake(self, provider: str = "codex", role: str = "generator", **kwargs):
        return run_agent(
            provider, role, "한국어 prompt; $(no shell)", cwd=self.root,
            output_dir=self.root / "result", timeout_seconds=kwargs.pop("timeout_seconds", 3),
            **kwargs,
        )

    def test_codex_contract_stdin_and_sandbox(self) -> None:
        self.fake("codex", """
import json, pathlib, sys
args = sys.argv[1:]
assert args[:4] == ['--ask-for-approval', 'never', 'exec', '--sandbox']
assert args[4] == 'workspace-write'
assert '--ephemeral' in args and '--json' not in args and args[-1] == '-'
assert args[args.index('--model') + 1] == 'test-model'
schema = json.loads(pathlib.Path(args[args.index('--output-schema') + 1]).read_text())
assert schema['additionalProperties'] is False
assert sys.stdin.read() == '한국어 prompt; $(no shell)'
print(json.dumps({'summary':'saved', 'verdict':'implemented', 'findings':[]}))
""")
        result = self.run_fake(model="test-model")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["verdict"], "implemented")
        self.assertEqual(result["process"]["returncode"], 0)

    def test_evaluator_is_fresh_read_only_and_rejection_is_valid(self) -> None:
        self.fake("codex", """
import json, sys
args = sys.argv[1:]
assert args[args.index('--sandbox') + 1] == 'read-only'
assert 'resume' not in args
print(json.dumps({'summary':'needs fixes', 'verdict':'changes_requested', 'findings':['missing case']}))
""")
        result = self.run_fake(role="evaluator")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["findings"], ["missing case"])

    def test_claude_tools_and_structured_envelope(self) -> None:
        for role, allowed, verdict in [
            ("generator", "Read,Edit,Write,Glob,Grep", "implemented"),
            ("evaluator", "Read,Glob,Grep", "approve"),
        ]:
            with self.subTest(role=role):
                self.fake("claude", f"""
import json, sys
args = sys.argv[1:]
assert args[args.index('--tools') + 1] == {allowed!r}
assert args[args.index('--allowedTools') + 1] == {allowed!r}
assert args[args.index('--permission-mode') + 1] == 'dontAsk'
assert args[args.index('--max-turns') + 1] == '7'
assert not any(x in args for x in ['--resume', '--continue', '--dangerously-skip-permissions'])
assert sys.stdin.read()
print(json.dumps({{'is_error':False, 'subtype':'success', 'structured_output':{{
    'summary':'done', 'verdict':{verdict!r}, 'findings':[]}}}}))
""")
                result = self.run_fake("claude", role, max_turns=7)
                self.assertTrue(result["ok"], result)

    def test_bad_outputs_fail_closed(self) -> None:
        cases = [
            ("codex", "not json"),
            ("codex", '{"summary":"ok","verdict":"approve","findings":[]}'),
            ("codex", '{"summary":"ok","verdict":"implemented","findings":[1]}'),
            ("codex", '{"summary":"ok","verdict":"implemented","findings":[],"extra":true}'),
            ("codex", '{"summary":"ok","verdict":"implemented","findings":[]}\n{}'),
            ("codex", '{"summary":"ok","verdict":"changes_requested","verdict":"implemented","findings":[]}'),
            ("claude", '{"is_error":true,"structured_output":{"summary":"ok","verdict":"implemented","findings":[]}}'),
            ("claude", '{"is_error":false,"subtype":"error_max_turns","structured_output":{"summary":"ok","verdict":"implemented","findings":[]}}'),
            ("claude", '{"is_error":false,"result":"looks good"}'),
            ("claude", '{"structured_output":{"summary":"ok","verdict":"implemented","findings":[]}}'),
        ]
        for provider, output in cases:
            with self.subTest(provider=provider, output=output):
                self.fake(provider, f"print({output!r})\n")
                result = self.run_fake(provider)
                self.assertFalse(result["ok"], result)
                self.assertEqual(result["verdict"], "changes_requested")

    def test_nonzero_exit_overrides_valid_json(self) -> None:
        self.fake("codex", "import sys\nprint('{\"summary\":\"ok\",\"verdict\":\"implemented\",\"findings\":[]}')\nsys.exit(7)\n")
        result = self.run_fake()
        self.assertFalse(result["ok"])
        self.assertEqual(result["process"]["returncode"], 7)

    def test_timeout_fails_closed_and_preserves_output_files(self) -> None:
        self.fake("codex", "import sys,time\nprint('partial',flush=True)\nprint('diagnostic',file=sys.stderr,flush=True)\ntime.sleep(30)\n")
        result = self.run_fake(timeout_seconds=0.2)
        self.assertFalse(result["ok"])
        self.assertTrue(result["process"]["timed_out"])
        self.assertEqual((self.root / "result/stdout.log").read_text(), "partial\n")
        self.assertEqual((self.root / "result/stderr.log").read_text(), "diagnostic\n")

    def test_oversized_response_fails_closed(self) -> None:
        self.fake("codex", "import json\nprint(json.dumps({'summary':'a'*2200000,'verdict':'implemented','findings':[]}))\n")
        result = self.run_fake()
        self.assertFalse(result["ok"])
        self.assertIn("2 MiB", result["error"])

    def test_missing_cli_fails_closed(self) -> None:
        with mock.patch.dict(os.environ, {"PATH": str(self.bin)}):
            result = self.run_fake()
        self.assertFalse(result["ok"])
        self.assertIn("FileNotFoundError", result["error"])

    def test_invalid_parameters_do_not_launch(self) -> None:
        with mock.patch("ai_dev_harness.providers.run_command") as command:
            for kwargs in [{"max_turns": 0}, {"max_turns": True}, {"model": ""}]:
                self.assertFalse(self.run_fake(**kwargs)["ok"])
            command.assert_not_called()
        result = run_agent("bad", "generator", "", cwd=self.root, output_dir=self.root, timeout_seconds=1)
        self.assertFalse(result["ok"])


class ProcessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def run_python(self, code: str, timeout: float = 3):
        return run_command(
            [sys.executable, "-c", code], cwd=self.root, timeout_seconds=timeout,
            stdout_path=self.root / "out", stderr_path=self.root / "err",
        )

    def test_rejects_invalid_deadlines(self) -> None:
        for timeout in [0, -1, float("inf"), float("nan"), True]:
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                self.run_python("pass", timeout)

    def test_large_output_streams_to_files(self) -> None:
        result = self.run_python("import sys; sys.stdout.write('a'*3000000); sys.stderr.write('b'*3000000)")
        self.assertEqual(result["returncode"], 0)
        self.assertNotIn("stdout", result)
        self.assertEqual((self.root / "out").stat().st_size, 3000000)
        self.assertEqual((self.root / "err").stat().st_size, 3000000)

    def test_process_metadata_records_running_then_finished(self) -> None:
        code = """
import json, os, pathlib, time
metadata = pathlib.Path('out.process.json')
deadline = time.monotonic() + 3
while not metadata.exists() and time.monotonic() < deadline:
    time.sleep(0.01)
data = json.loads(metadata.read_text())
assert data['finished'] is False
assert data['pid'] == os.getpid()
print(json.dumps(data))
"""
        result = self.run_python(code)
        self.assertEqual(result["returncode"], 0, (self.root / "err").read_text())
        during = json.loads((self.root / "out").read_text())
        after = json.loads((self.root / "out.process.json").read_text())
        self.assertIs(after["finished"], True)
        self.assertEqual(after["host"], socket.gethostname())
        self.assertEqual(after["pid"], during["pid"])
        self.assertEqual(after["started_at"], during["started_at"])
        self.assertIn("finished_at", after)
        if os.name == "posix":
            self.assertEqual(after["pgid"], after["pid"])
        self.assertEqual(list(self.root.glob(".*.tmp")), [])

    def test_metadata_write_failure_still_cleans_up(self) -> None:
        from ai_dev_harness import process as module

        real_popen = subprocess.Popen
        launched = []

        def capture(*args, **kwargs):
            process = real_popen(*args, **kwargs)
            launched.append(process)
            return process

        with mock.patch.object(module.subprocess, "Popen", side_effect=capture), mock.patch.object(
            module, "_write_process_metadata", side_effect=OSError("disk unavailable")
        ), self.assertRaisesRegex(OSError, "disk unavailable"):
            self.run_python("import time; time.sleep(30)")
        self.assertEqual(len(launched), 1)
        self.assertIsNotNone(launched[0].poll())

    @staticmethod
    def alive(pid: int) -> bool:
        # Linux zombies have exited and cannot run; their reaping belongs to init.
        stat = Path(f"/proc/{pid}/stat")
        if stat.exists():
            try:
                if stat.read_text().rsplit(")", 1)[1].strip().split()[0] == "Z":
                    return False
            except FileNotFoundError:
                return False
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    def assert_stopped(self, pid: int) -> None:
        deadline = time.monotonic() + 3
        while self.alive(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(self.alive(pid), f"process {pid} survived cleanup")

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_timeout_kills_descendant_ignoring_term(self) -> None:
        code = """
import pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(30)'])
pathlib.Path('child.pid').write_text(str(child.pid))
time.sleep(30)
"""
        result = self.run_python(code, timeout=0.3)
        self.assertTrue(result["timed_out"])
        self.assert_stopped(int((self.root / "child.pid").read_text()))
        self.assertIs(json.loads((self.root / "out.process.json").read_text())["finished"], True)

    @unittest.skipUnless(os.name == "posix", "requires POSIX signals")
    def test_interrupt_and_sigterm_clean_up_and_preserve_exit_semantics(self) -> None:
        package_root = str(Path(__file__).resolve().parents[1] / "src")
        for signum, expected_exit in [(signal.SIGINT, 91), (signal.SIGTERM, 143)]:
            with self.subTest(signum=signum):
                pid_file = self.root / f"child-{signum}.pid"
                child_code = (
                    "import pathlib,os,signal,time; "
                    "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
                    f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid())); "
                    "time.sleep(30)"
                )
                runner = f"""
import pathlib,sys
sys.path.insert(0,{package_root!r})
from ai_dev_harness.process import run_command
try:
    run_command([sys.executable,'-c',{child_code!r}],cwd=pathlib.Path({str(self.root)!r}),timeout_seconds=30,stdout_path=pathlib.Path({str(self.root / 'signal.out')!r}),stderr_path=pathlib.Path({str(self.root / 'signal.err')!r}))
except KeyboardInterrupt:
    sys.exit(91)
"""
                proc = subprocess.Popen([sys.executable, "-c", runner], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                try:
                    deadline = time.monotonic() + 5
                    while not pid_file.exists() and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertTrue(pid_file.exists())
                    os.kill(proc.pid, signum)
                    _, stderr = proc.communicate(timeout=5)
                    self.assertEqual(proc.returncode, expected_exit, stderr.decode())
                    self.assert_stopped(int(pid_file.read_text()))
                    self.assertIs(json.loads((self.root / "signal.process.json").read_text())["finished"], True)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                    if proc.stderr is not None:
                        proc.stderr.close()

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_sigkill_leaves_unfinished_metadata_for_recovery(self) -> None:
        package_root = str(Path(__file__).resolve().parents[1] / "src")
        runner = f"""
import pathlib,sys
sys.path.insert(0,{package_root!r})
from ai_dev_harness.process import run_command
run_command([sys.executable,'-c','import time; time.sleep(30)'],cwd=pathlib.Path({str(self.root)!r}),timeout_seconds=30,stdout_path=pathlib.Path({str(self.root / 'killed.out')!r}),stderr_path=pathlib.Path({str(self.root / 'killed.err')!r}))
"""
        proc = subprocess.Popen([sys.executable, "-c", runner], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        metadata_path = self.root / "killed.process.json"
        metadata = None
        try:
            deadline = time.monotonic() + 5
            while not metadata_path.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(metadata_path.exists())
            metadata = json.loads(metadata_path.read_text())
            proc.kill()
            proc.wait(timeout=5)
            self.assertIs(json.loads(metadata_path.read_text())["finished"], False)
            self.assertTrue(self.alive(metadata["pid"]))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            if metadata is not None:
                try:
                    os.killpg(metadata["pgid"], signal.SIGKILL)
                except ProcessLookupError:
                    pass
                self.assert_stopped(metadata["pid"])


if __name__ == "__main__":
    unittest.main()
