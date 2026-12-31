# Using Selvedge with the pre-commit framework

Selvedge ships hook definitions for [pre-commit](https://pre-commit.com), so any repo that uses Selvedge can gate commits on the health of its `.selvedge/` store with three lines of config. Both hooks run deterministic local checks without LLM calls. Initial pre-commit environment creation installs Selvedge and its dependencies. Normal CLI startup can run a background PyPI version check and an opt-in heartbeat (off by default). To disable those two requests for hook runs, set `SELVEDGE_NO_UPDATE_CHECK=1` and `SELVEDGE_TELEMETRY=0` in the environment.

> Availability: the hook definitions live in `.pre-commit-hooks.yaml` at the repo root. Both v0.3.10 and v0.3.22 contain that file. The examples below use the published v0.3.22 release; pin a reviewed release tag or commit SHA containing the definitions.

## Quickstart

Add to your repo's `.pre-commit-config.yaml`:

```yaml
repos:
  - repo: https://github.com/masondelan/selvedge
    rev: v0.3.22  # or a reviewed commit SHA containing .pre-commit-hooks.yaml
    hooks:
      - id: selvedge-verify
```

Then:

```bash
pre-commit install
pre-commit run selvedge-verify --all-files   # try it now
```

The pre-commit framework pip-installs Selvedge into an isolated virtualenv at the pinned `rev` — you don't need `selvedge` on your global PATH for the hook to run. Python >= 3.10 is required.

## The hooks

### `selvedge-verify` — store correctness (recommended default)

Runs [`selvedge verify`](architecture.md), the same command the docs recommend wiring into CI "without `|| true` on day one." Two tiers:

- **must_fail** — SQLite corruption, schema mismatch, invariant violations (empty entity paths, unknown change types, bad timestamps). These block the commit.
- **should_warn** — soft signals: singleton changesets, and events past the backfill window with **no `git_commit`** (the provenance gap — changes were logged but never tied back to a commit; `selvedge install-hook` fixes the cause). Warnings never block the commit by default.

Escalate warnings to failures once your team is comfortable:

```yaml
      - id: selvedge-verify
        args: ["--strict"]
```

**Note on empty stores:** a missing DB file is a *must-fail*, by design — a correctness gate that silently passes on a nonexistent store isn't a gate. Run `selvedge init` (or `selvedge setup`) before enabling the hook, and don't enable it on repos that don't use Selvedge.

### `selvedge-doctor` — ambient health check

Runs [`selvedge doctor`](architecture.md): DB path resolution, schema version (including downgrade detection), post-commit hook presence and silent hook failures, recorded local tool activity (not proof of task completion or MCP wiring), backup freshness, `tool_calls` table size. Exits non-zero **only on FAIL rows**, so the (more numerous) WARN/INFO rows never block anyone.

Doctor checks more surface area than a per-commit gate strictly needs, so consider running it less often than every commit:

```yaml
      - id: selvedge-doctor
        stages: [pre-push]        # or [manual], then: pre-commit run selvedge-doctor --hook-stage manual
```

## Full example

```yaml
repos:
  - repo: https://github.com/masondelan/selvedge
    rev: v0.3.22
    hooks:
      - id: selvedge-verify           # every commit: store must be sound
      - id: selvedge-doctor           # every push: check ambient state
        stages: [pre-push]
```

## Behavior notes

- Both hooks set `pass_filenames: false` and `always_run: true` — they check the store, not the staged files, so they run on every commit regardless of which paths changed.
- The store is resolved through Selvedge's normal precedence chain: `SELVEDGE_DB` env var first, then walking up from the working directory to the nearest existing `.selvedge/selvedge.db` file, then the home-directory fallback `~/.selvedge/selvedge.db`. Set `SELVEDGE_DB` to the intended existing project database before running hooks in CI; a healthy unrelated fallback store is not proof that this project's store was checked.
- Exit codes are the documented CLI contract: `selvedge verify` — 0 clean or warn-only, 1 on any must-fail (or any warn with `--strict`); `selvedge doctor` — 0 unless a check FAILs.
- For commit-coverage *reporting* (what fraction of commits have logged events nearby), use `selvedge stats --json` in a scheduled CI job rather than a commit gate — coverage is a trailing metric, not a per-commit invariant.
