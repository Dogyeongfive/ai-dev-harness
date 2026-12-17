"""A small CLI intended for humans and existing coding-agent sessions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .errors import HarnessError
from .workflow import Harness


def path(value: str) -> Path:
    return Path(value).expanduser().resolve()


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(prog="harness", description="Native coding agents with persistent task context and verified results")
    result.add_argument("--version", action="version", version=__version__)
    result.add_argument("--home", type=path, help="Private state directory outside project checkouts (or HARNESS_HOME)")
    groups = result.add_subparsers(dest="group", required=True)
    groups.add_parser("doctor", help="Inspect local executables and state path; does not call a model")
    project = groups.add_parser("project").add_subparsers(dest="action", required=True)
    add = project.add_parser("add", help="Register a Git checkout and copy its TOML contract into private state")
    add.add_argument("name")
    add.add_argument("--root", type=path, required=True)
    add.add_argument("--config", type=path, required=True)
    project.add_parser("list")
    task = groups.add_parser("task").add_subparsers(dest="action", required=True)
    new = task.add_parser("new", help="Capture a task specification; prints the task ID")
    new.add_argument("project")
    new.add_argument("--title", required=True)
    new.add_argument("--spec", type=path, required=True)
    task.add_parser("list")
    for action in ("context", "check", "review", "run", "status", "accept", "recover"):
        sub = task.add_parser(action)
        sub.add_argument("id")
        if action == "context":
            sub.add_argument("--role", choices=("lead", "generator", "evaluator"), default="lead")
        if action in ("run", "review"):
            sub.add_argument("--provider", choices=("codex", "claude"))
        if action == "run":
            sub.add_argument("--review-provider", choices=("codex", "claude"))
        if action == "recover":
            sub.add_argument("--confirm-stopped", action="store_true",
                             help="Confirm you checked that all child processes stopped when launch metadata is missing")
    return result


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        harness = Harness(args.home)
        if args.group == "doctor":
            output = harness.doctor()
        elif args.group == "project":
            output = (harness.add_project(args.name, args.root, args.config)
                      if args.action == "add" else harness.projects())
        elif args.action == "new":
            print(harness.new_task(args.project, args.title, args.spec)["id"])
            return 0
        elif args.action == "list":
            output = harness.tasks()
        elif args.action == "context":
            print(harness.context(args.id, args.role), end="")
            return 0
        elif args.action == "run":
            output = harness.run(args.id, args.provider, args.review_provider)
        elif args.action == "review":
            output = harness.review(args.id, args.provider)
        elif args.action == "recover":
            output = harness.recover(args.id, confirm_stopped=args.confirm_stopped)
        else:
            output = getattr(harness, args.action)(args.id)
        print(json.dumps(output, ensure_ascii=False, indent=2))
        if args.group == "task" and args.action in {"check", "review", "run"}:
            return 0 if output["status"] in {"checked", "ready", "accepted"} else 1
        return 0
    except (HarnessError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Interrupted. Task state was saved; inspect task status before continuing.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
