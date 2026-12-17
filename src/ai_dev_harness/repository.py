"""Read-only Git inventory and content-bound verification snapshots."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import stat
import subprocess

from .errors import HarnessError


def git(root: Path, *args: str, allow_failure: bool = False) -> bytes:
    try:
        result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HarnessError(f"Cannot inspect Git repository: {exc}") from exc
    if result.returncode and not allow_failure:
        raise HarnessError(result.stderr.decode(errors="replace").strip() or "Git command failed")
    return result.stdout


def require_root(root: Path) -> Path:
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise HarnessError(f"Project root is not a directory: {root}")
    top = git(root, "rev-parse", "--show-toplevel").decode().strip()
    if Path(top).resolve() != root:
        raise HarnessError("Project root must be the Git checkout root (a worktree is also supported)")
    return root


def snapshot(root: Path) -> dict:
    root = require_root(root)
    staged = git(root, "ls-files", "--stage", "-z")
    if any(entry.startswith(b"160000 ") for entry in staged.split(b"\0")):
        raise HarnessError("Git submodules are not supported by content verification yet")
    names = sorted(set(filter(None, git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z").split(b"\0"))))
    if len(names) > 50000:
        raise HarnessError("Snapshot exceeds 50,000 files; use a focused checkout and ignore generated files")
    head = git(root, "rev-parse", "--verify", "HEAD", allow_failure=True).decode().strip() or "unborn"
    digest = hashlib.sha256(head.encode() + b"\0" + staged)
    total = 0
    for raw in names:
        digest.update(b"\0path\0" + raw + b"\0")
        path = root / os.fsdecode(raw)
        # Resolve parents, not a terminal symlink: hash symlink targets without reading them.
        if not path.parent.resolve().is_relative_to(root):
            raise HarnessError(f"File parent escapes checkout: {os.fsdecode(raw)}")
        try:
            mode = path.lstat().st_mode
            digest.update(str(stat.S_IMODE(mode)).encode() + b"\0")
            if stat.S_ISLNK(mode):
                digest.update(b"symlink\0" + os.fsencode(os.readlink(path)))
            elif stat.S_ISREG(mode):
                digest.update(b"file\0")
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        total += len(chunk)
                        if total > 256 * 1024 * 1024:
                            raise HarnessError("Snapshot exceeds 256 MiB; ignore generated/binary data or use a focused checkout")
                        digest.update(chunk)
            else:
                raise HarnessError(f"Unsupported file type in checkout: {os.fsdecode(raw)}")
        except FileNotFoundError:
            digest.update(b"deleted")
    return {"digest": digest.hexdigest(), "head": head, "file_count": len(names), "bytes": total}
