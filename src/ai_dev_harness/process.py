"""Bounded subprocess execution with file-backed output and process-group cleanup."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import threading
import time
from typing import Any


class _TerminationRequested(BaseException):
    def __init__(self, signum: int) -> None:
        self.signum = signum


def _write_process_metadata(path: Path, data: dict[str, Any]) -> None:
    """Publish a complete, private JSON document without exposing partial writes."""
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent,
            prefix=f".{path.name}.", suffix=".tmp", delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            json.dump(data, stream, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _signal_group(process: subprocess.Popen[Any], signum: int) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signum)
        elif process.poll() is None:
            if signum == signal.SIGTERM:
                process.terminate()
            else:
                process.kill()
    except ProcessLookupError:
        pass


def _cleanup(process: subprocess.Popen[Any]) -> None:
    """Terminate the group, then kill remaining descendants even if the leader exited."""
    _signal_group(process, signal.SIGTERM)
    try:
        process.wait(timeout=0.5)
    except subprocess.TimeoutExpired:
        pass
    finally:
        # Waiting only for the leader misses children that ignore SIGTERM.
        _signal_group(process, signal.SIGKILL)
    try:
        process.wait(timeout=1.0)
    except subprocess.TimeoutExpired:
        # SIGKILL has already been delivered; do not wait indefinitely for the OS.
        pass


def run_command(
    argv: list[str],
    *,
    cwd: Path,
    timeout_seconds: float,
    stdout_path: Path,
    stderr_path: Path,
    input_text: str | None = None,
) -> dict[str, Any]:
    """Run an argv without a shell; keep full output in files, never output buffers.

    In the main thread, SIGTERM cleans up the owned process group and exits with
    status 143. KeyboardInterrupt is cleaned up and re-raised. Timeout returns a
    result with ``timed_out=True``. Launch/file errors propagate to the caller.
    A sibling ``*.process.json`` records PID/group ownership before communication
    begins and is marked finished only after process-group cleanup.
    """
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or not math.isfinite(timeout_seconds)
        or timeout_seconds <= 0
    ):
        raise ValueError("timeout_seconds must be a positive finite number")
    if not argv or any(not isinstance(part, str) or "\x00" in part for part in argv):
        raise ValueError("argv must be a nonempty list of strings without NUL bytes")
    cwd = Path(cwd).resolve()
    stdout_path = Path(stdout_path).resolve()
    stderr_path = Path(stderr_path).resolve()
    if stdout_path == stderr_path:
        raise ValueError("stdout_path and stderr_path must differ")
    stdout_path.parent.mkdir(parents=True, exist_ok=True)
    stderr_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    process: subprocess.Popen[Any] | None = None
    metadata_path = stdout_path.with_suffix(".process.json")
    metadata: dict[str, Any] | None = None
    timed_out = False
    installed_handler = threading.current_thread() is threading.main_thread()
    previous_handler = None

    def terminate(signum: int, _frame: Any) -> None:
        raise _TerminationRequested(signum)

    if installed_handler:
        previous_handler = signal.signal(signal.SIGTERM, terminate)
    try:
        with stdout_path.open("wb") as stdout_file, stderr_path.open("wb") as stderr_file:
            process = subprocess.Popen(
                argv,
                cwd=cwd,
                stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                shell=False,
                start_new_session=os.name == "posix",
            )
            metadata = {
                "pid": process.pid,
                # start_new_session makes the process the POSIX group leader.
                "pgid": process.pid if os.name == "posix" else None,
                "host": socket.gethostname(),
                "started_at": datetime.now(timezone.utc).isoformat(),
                "finished": False,
            }
            _write_process_metadata(metadata_path, metadata)
            try:
                process.communicate(
                    input=None if input_text is None else input_text.encode("utf-8"),
                    timeout=max(0.0, timeout_seconds - (time.monotonic() - started)),
                )
            except subprocess.TimeoutExpired:
                timed_out = True
    except _TerminationRequested as exc:
        raise SystemExit(128 + exc.signum) from None
    finally:
        try:
            if process is not None:
                # Always clean up, including launch-metadata failures and children
                # left behind by an already-exited group leader.
                _cleanup(process)
                if process.stdin is not None:
                    try:
                        process.stdin.close()
                    except BrokenPipeError:
                        pass
                if metadata is not None:
                    metadata["finished"] = True
                    metadata["finished_at"] = datetime.now(timezone.utc).isoformat()
                    _write_process_metadata(metadata_path, metadata)
        finally:
            if installed_handler:
                signal.signal(signal.SIGTERM, previous_handler)

    return {
        "argv": list(argv),
        "returncode": process.returncode,
        "timed_out": timed_out,
        "duration_seconds": round(time.monotonic() - started, 6),
        "stdout_path": str(stdout_path),
        "stderr_path": str(stderr_path),
    }
