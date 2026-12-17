# Repository guidance

- This is a public, standalone Python 3.11+ project. Do not add customer names, internal paths, private schemas, credentials, or copied proprietary material.
- Keep the CLI and examples aligned with `README.md` and `docs/architecture.md`. Update documentation when behavior changes.
- Preserve the native-app workflow: users can request a task packet, edit in their usual coding agent, then run deterministic checks and a fresh review.
- Keep task state outside registered Git repositories. A ready task must not be accepted after its code or explicit context changes, even when context is Git-ignored or truncated in a prompt.
- Bound generation attempts and operation wall time across repeated invocations. A running sibling task blocks checkout mutations until recovery. Recovery requires stopped local runner and child processes; missing child metadata requires human verification and `--confirm-stopped`. Provider conversations are never restored.
- Avoid provider calls in default tests. Use fake adapters or temporary Git projects for tests. Do not require users to install provider CLIs to run tests.
- Do not add automatic Git push, deployment, GUI, daemon, scheduler, or concurrent writer management without an explicit design and request.
- Before finishing a code change, run `uv run python -m unittest discover -s tests -v` and report the result.
