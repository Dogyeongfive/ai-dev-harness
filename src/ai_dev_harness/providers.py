"""Fresh, permission-constrained CLI invocations with fail-closed JSON validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .process import run_command


OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "verdict": {"type": "string", "enum": ["implemented", "approve", "changes_requested"]},
        "findings": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "verdict", "findings"],
    "additionalProperties": False,
}
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON field: {key}")
        result[key] = value
    return result


def _failure(error: str, process: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "ok": False,
        "summary": "",
        "verdict": "changes_requested",
        "findings": [],
        "process": process or {},
        "error": error,
    }


def _validate_output(value: Any, role: str) -> str | None:
    if not isinstance(value, dict) or set(value) != {"summary", "verdict", "findings"}:
        return "structured output must contain exactly summary, verdict, and findings"
    if not isinstance(value["summary"], str):
        return "summary must be a string"
    if not isinstance(value["verdict"], str) or value["verdict"] not in {
        "implemented", "approve", "changes_requested"
    }:
        return "verdict must be implemented, approve, or changes_requested"
    if not isinstance(value["findings"], list) or any(
        not isinstance(item, str) for item in value["findings"]
    ):
        return "findings must be a list of strings"
    if role == "generator" and value["verdict"] != "implemented":
        return "generator must return implemented"
    if role == "evaluator" and value["verdict"] == "implemented":
        return "evaluator must return approve or changes_requested"
    return None


def run_agent(
    provider: str,
    role: str,
    prompt: str,
    *,
    cwd: Path,
    output_dir: Path,
    timeout_seconds: float,
    model: str | None = None,
    max_turns: int = 20,
) -> dict[str, Any]:
    """Run codex/claude once, inheriting local authentication without copying it.

    A valid evaluator rejection has ``ok=True, verdict='changes_requested'``;
    invocation/protocol failures have ``ok=False``. Interrupts propagate.
    """
    if provider not in {"codex", "claude"}:
        return _failure("provider must be codex or claude")
    if role not in {"generator", "evaluator"}:
        return _failure("role must be generator or evaluator")
    if not isinstance(prompt, str):
        return _failure("prompt must be a string")
    if isinstance(max_turns, bool) or not isinstance(max_turns, int) or max_turns <= 0:
        return _failure("max_turns must be a positive integer")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        return _failure("model must be a nonempty string when supplied")

    output_dir = Path(output_dir).resolve()
    process: dict[str, Any] | None = None
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        stdout_path = output_dir / "stdout.log"
        stderr_path = output_dir / "stderr.log"
        schema_json = json.dumps(OUTPUT_SCHEMA, ensure_ascii=False)
        if provider == "codex":
            schema_path = output_dir / "output.schema.json"
            schema_path.write_text(schema_json + "\n", encoding="utf-8")
            argv = [
                "codex", "--ask-for-approval", "never", "exec",
                "--sandbox", "workspace-write" if role == "generator" else "read-only",
                "--ephemeral", "--color", "never", "--output-schema", str(schema_path),
            ]
            if model is not None:
                argv.extend(["--model", model])
            argv.append("-")
        else:
            tool_names = "Read,Edit,Write,Glob,Grep" if role == "generator" else "Read,Glob,Grep"
            argv = [
                "claude", "-p", "--output-format", "json", "--json-schema", schema_json,
                "--max-turns", str(max_turns), "--permission-mode", "dontAsk",
                "--tools", tool_names, "--allowedTools", tool_names,
            ]
            if model is not None:
                argv.extend(["--model", model])

        process = run_command(
            argv, cwd=Path(cwd), timeout_seconds=timeout_seconds,
            stdout_path=stdout_path, stderr_path=stderr_path, input_text=prompt,
        )
        if process["timed_out"]:
            return _failure("agent exceeded its time limit", process)
        if process["returncode"] != 0:
            return _failure(f"agent exited with status {process['returncode']}", process)
        if stdout_path.stat().st_size > MAX_RESPONSE_BYTES:
            return _failure("agent output exceeds the 2 MiB structured-response limit", process)
        # json.load rejects truncated output and extra events/text after the result.
        with stdout_path.open(encoding="utf-8") as stream:
            result = json.load(stream, object_pairs_hook=_unique_object)
        if provider == "claude":
            if not isinstance(result, dict) or result.get("is_error") is not False:
                return _failure("Claude did not report is_error=false", process)
            if result.get("subtype") not in {None, "success"}:
                return _failure("Claude did not report a successful result", process)
            result = result.get("structured_output")
        validation_error = _validate_output(result, role)
        if validation_error:
            return _failure(validation_error, process)
        return {"ok": True, **result, "process": process}
    except (OSError, ValueError, TypeError) as exc:
        return _failure(f"{type(exc).__name__}: {exc}", process)
