"""Small, validated TOML contracts. No shell command interpolation."""
from __future__ import annotations

import math
from pathlib import Path
import tomllib

from .errors import HarnessError

PROVIDERS = {"codex", "claude"}


def positive(value, label: str, *, integer: bool = False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HarnessError(f"{label} must be a positive number")
    if not math.isfinite(value) or value <= 0 or (integer and not isinstance(value, int)):
        raise HarnessError(f"{label} must be a positive {'integer' if integer else 'number'}")
    return value


def within(root: Path, relative: str) -> Path:
    if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
        raise HarnessError("Context paths must be nonempty paths relative to the project root")
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HarnessError(f"Context file is missing or outside the project: {relative}")
    return path


def normalize(data: dict, root: Path) -> dict:
    if not isinstance(data, dict) or type(data.get("version")) is not int or data["version"] != 1:
        raise HarnessError("Project config requires version = 1")
    context = data.get("context", [])
    if not isinstance(context, list) or any(not isinstance(p, str) for p in context):
        raise HarnessError("context must be an array of relative file paths")
    for path in context:
        within(root, path)
    limits = data.get("limits", {})
    agents = data.get("agents", {})
    checks = data.get("checks", {})
    if not all(isinstance(x, dict) for x in (limits, agents, checks)):
        raise HarnessError("limits, agents and checks must be TOML tables")
    if not checks:
        raise HarnessError("At least one verification check is required; no checks cannot pass")
    result = {
        "version": 1,
        "context": context,
        "context_max_chars": positive(data.get("context_max_chars", 16000), "context_max_chars", integer=True),
        "limits": {
            "max_attempts": positive(limits.get("max_attempts", 2), "max_attempts", integer=True),
            "max_run_seconds": positive(limits.get("max_run_seconds", 900), "max_run_seconds"),
            "agent_timeout_seconds": positive(limits.get("agent_timeout_seconds", 300), "agent_timeout_seconds"),
        },
        "agents": {}, "checks": {},
    }
    for role in ("generator", "evaluator"):
        agent = agents.get(role, {})
        if not isinstance(agent, dict):
            raise HarnessError(f"agents.{role} must be a table")
        provider = agent.get("provider", "codex")
        if provider not in PROVIDERS:
            raise HarnessError(f"Unknown provider for {role}: {provider}")
        model = agent.get("model")
        if model is not None and (not isinstance(model, str) or not model.strip()):
            raise HarnessError("model must be a nonempty string")
        result["agents"][role] = {
            "provider": provider, "model": model,
            "max_turns": positive(agent.get("max_turns", 20), "max_turns", integer=True),
        }
    for name, check in checks.items():
        if not isinstance(name, str) or not name or not isinstance(check, dict):
            raise HarnessError("Each check needs a name and a table")
        argv = check.get("argv")
        if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or not a or "\0" in a for a in argv):
            raise HarnessError(f"checks.{name}.argv must be a nonempty array of nonempty strings")
        result["checks"][name] = {
            "argv": argv,
            "timeout_seconds": positive(check.get("timeout_seconds", 60), f"checks.{name}.timeout_seconds"),
        }
    return result


def read_config(path: Path, root: Path) -> dict:
    try:
        with path.open("rb") as stream:
            return normalize(tomllib.load(stream), root)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise HarnessError(f"Cannot read project config: {exc}") from exc
