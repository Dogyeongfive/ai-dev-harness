"""Private local state, atomic records, and process-lifetime workspace locks."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile

from .errors import HarnessError


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def default_home() -> Path:
    if os.environ.get("HARNESS_HOME"):
        return Path(os.environ["HARNESS_HOME"]).expanduser()
    if os.environ.get("XDG_DATA_HOME"):
        return Path(os.environ["XDG_DATA_HOME"]) / "ai-dev-harness"
    if sys.platform == "darwin":
        return Path.home() / "Library/Application Support/ai-dev-harness"
    return Path.home() / ".local/share/ai-dev-harness"


def validate_name(name: str) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", name):
        raise HarnessError("Project name: use 1–64 letters, digits, '.', '_' or '-'; start with a letter/digit")
    return name


def validate_id(task_id: str) -> str:
    if not isinstance(task_id, str) or not re.fullmatch(r"[a-f0-9]{12}", task_id):
        raise HarnessError("Task ID must be the 12-character ID printed by task new")
    return task_id


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".writing-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path: Path) -> dict:
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(result, dict):
            raise ValueError("record is not an object")
        return result
    except (OSError, ValueError) as exc:
        raise HarnessError(f"Cannot read state {path.name}: {exc}") from exc


class Store:
    def __init__(self, home: Path | None = None):
        self.home = (home or default_home()).expanduser().resolve()
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        for folder in ("projects", "tasks", "runs", "locks"):
            (self.home / folder).mkdir(exist_ok=True, mode=0o700)

    def project_path(self, name: str) -> Path:
        return self.home / "projects" / f"{validate_name(name)}.json"

    def read_project(self, name: str) -> dict:
        return read_json(self.project_path(name))

    def task_path(self, task_id: str) -> Path:
        return self.home / "tasks" / f"{validate_id(task_id)}.json"

    def read_task(self, task_id: str) -> dict:
        return read_json(self.task_path(task_id))

    def write_task(self, task: dict) -> None:
        task["updated_at"] = now()
        write_json(self.task_path(task["id"]), task)

    def artifacts(self, task_id: str) -> Path:
        path = self.home / "runs" / validate_id(task_id)
        path.mkdir(exist_ok=True, mode=0o700)
        return path

    @contextmanager
    def project_lock(self, root: Path):
        # Aliases for the same checkout share one lock within this local store.
        key = hashlib.sha256(str(root.resolve()).encode()).hexdigest()
        path = self.home / "locks" / f"{key}.lock"
        with path.open("a+") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise HarnessError("Another harness operation holds this project lock") from exc
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
