# Selvedge — architecture & roadmap

> Internal docs: data model, MCP tool reference, CLI reference, phase plan, non-goals.
> User-facing docs live in [`README.md`](../README.md). Agent rules and conventions live in [`CLAUDE.md`](../CLAUDE.md).

---

## Current release and next work

**Updated November 1, 2026, for v0.3.18.** The
[CHANGELOG](../CHANGELOG.md) records delivered behavior; the phase numbers below
identify design work, not a release schedule. Earlier assignments of Phases
2.18–2.24 to v0.3.12–v0.3.18 are retired. Unfinished phases have no assigned
release; the v0.4.x sections are proposed breaking-change groupings, not dates
or promises. The current sequence below supersedes older MCP-first and
hosted-platform assumptions; historical design notes remain for context.

| Release | Delivered |
| --- | --- |
| v0.3.12 | Explicit setup for six clients, corrected MCP configuration and a disposable decision-memory demo. |
| v0.3.13 | Stale-decision and startup-summary corrections; explicit supersession remains the way to reopen a decision. |
| v0.3.14 | MCP query-window parity, including an explicit seven-day `prior_attempts` window. |
| v0.3.15 | Five additional native hook adapters, preserving setup merges and the published 48-trial synthetic pilot. |
| v0.3.16 | Read-only agent/session ledger, optional trusted-base PR review Action, project hook diagnostics and the published 24-trial injection pilot. |
| v0.3.17 | MCP save/restart/retrieve demo, Markdown digest drift checks, clearer rejection labels and literal CLI output; includes the published 18-attempt synthetic coding pilot. |
| v0.3.18 | Compact decision-first GitHub review context, quiet healthy no-match runs and a core isolation regression check. |

The current core uses SQLite and **eight MCP tools**. `summary` is a library
helper, not a ninth tool. The ledger's actor labels are self-reported; chain
verification does not authenticate them. The review Action is opt-in and uses
publication-approved base history. Neither an authenticated remote service nor
cross-repo queries ship in v0.3.17. See [review context](review-context.md).

**v0.3.18 scope:** compact review presentation,
quiet GitHub reporting when there is no matching history, the standing
lightweight standard and core isolation checks. Native GitHub validation, human usefulness evidence and an editor
integration remain future work.

**Next work:** keep a small local core shared by the Python library, CLI, MCP
and optional integrations (Phase 2.25); improve proposed-change review on GitHub
first (Phase 2.26); then bring the same useful context into one editor
(Phase 2.27). MCP is one route to the core, not a prerequisite for using it.
The current package still installs MCP dependencies; making those optional
requires a separate compatibility assessment. These phases add no release dates
or promise of new commands.

Validate the workflow and its cost before expanding it. Native lifecycle
validation (2.23) and broader evaluation (2.24) remain open. Remote access becomes
implementation work only when an actual sharing need cannot be served by the
local workflow. Its design must then settle transport, actor identity, project
permissions and concurrent storage. It is not a prerequisite for GitHub review
or the first editor, and does not make a hosted account the default.

**Still open:** Git Notes import and provenance work (2.18), opt-in local
cross-repo reads (2.19/2.20), conditional salvage (2.21), and reporting commands
(2.22). The v0.3.16 ledger and Action address part of the review workflow; they
do not implement `audit`, `digest` or `pr-comment`. Standards participation
remains a separate follow-up after the review workflow, with no version assigned.

The pilots are evidence about small synthetic tasks. The
[48-trial pilot](../bench/decision_memory/results/2026-09-25/) tied Selvedge,
decision-file and inline-fact conditions; the
[24-trial pilot](../bench/decision_memory/results/2026-10-01/) observed 4/6
eligible rejected-path repeats without memory and 0/6 with injected records.
The [18-attempt coding pilot](../bench/coding_memory/results/2026-10-10/README.md)
tied at 6/6 for no memory, maintained Markdown and Selvedge-injected history.
It used three author-written function tasks with two draws per task and arm,
not 18 independent projects; there were no no-memory failures to reduce.
None establishes general coding performance, native hook delivery or superiority
over maintained files. The remaining evaluation gates are in Phase 2.24.

---

## What this is

Selvedge is an open-source local decision store for developers and compatible
agents. Its Python library, CLI and MCP interface share recorded reasons,
rejected approaches and entity history. It answers questions like:

- "When was `users.stripe_customer_id` added and why?"
- "What changed in the auth module in the last 30 days?"
- "Which agent added the payments table and what was the reasoning?"

The core insight: with human-written code, intent leaked into commit messages and PR descriptions. With AI-written code, intent lives in a prompt that evaporates when the session ends. Selvedge captures it before it's gone.

**Direction:** a lightweight, useful local core that fits existing developer
workflows. GitHub change review comes first, followed by one editor using the
same core. The earlier pandas analogy and hosted-platform destination are
historical positioning, not implementation requirements. DuckDB's simple local
use and optional extensions are a design reference for the
[lightweight standard](engineering-standards.md#lightweight-and-powerful), not
a claim of equivalent features, performance or certification.

---

## Product values

These values apply across design, code, documentation, the website, reviews,
tests and releases; follow the [engineering standards](engineering-standards.md).
Three values gate every phase addition. New bullets in the phase plan
must defensibly serve at least one of these; bullets that serve none
of them are deferred to the "Future work" appendix.

**Easy to use** — minimal install friction (one-command setup,
doctor-driven self-diagnosis), conventions over configuration
(sensible defaults, no required flags for happy-path use),
discoverable inside the developer's existing tooling through the library, CLI,
MCP or an optional integration. The user shouldn't have to learn Selvedge before
Selvedge becomes useful.

**Robust** — data integrity over feature breadth (the events table
never silently loses or corrupts data), failure modes are observable
(`selvedge doctor`, namespaced logs, structured errors with stable
keys), runtime safe under concurrency. Robustness is what makes the
captured intent worth trusting six months later — without it the
product is decoration.

**Dev focused** — built for developers in their existing toolchain,
not enterprise procurement. CLI + MCP + git hooks. No SSO,
no dashboards-as-the-product, no cloud tier as a paywall, and no
telemetry unless the user opts in. The interactive CLI may make a
bounded PyPI version check, documented in `SECURITY.md`. MIT-licensed end to
end. The buyer-of-record
is a developer; if the feature would only be discovered through a
procurement deck, it doesn't belong in v0.x.

**Discipline:** every new phase bullet's prose must make plain which
value(s) it serves. Reviewers (= the maintainer) reject vague
additions; "nice to have" is not a value. When a feature serves
*multiple* values, that's a signal it's a strong addition. When the
only justification is competitive parity, name the competitive risk
explicitly in the bullet and cross-link to the "Competitive narrative
drift" cross-cutting entry.

**Does this make Selvedge more useful without making everyone’s experience heavier?**
Apply this standing question to product and engineering decisions. For substantial
changes, name the user task, the benefit over the existing workflow and the added
default versus optional cost. Measure the affected costs, keep output and
background work bounded, and avoid making people who do not use an integration
pay its setup or service cost. The [engineering standard](engineering-standards.md#lightweight-and-powerful)
defines the evidence expected; routine prose corrections need no new measurement
exercise.

---

## Architecture

```
selvedge/
├── selvedge/
│   ├── __init__.py       version string
│   ├── models.py         ChangeEvent dataclass, ChangeType + EntityType enums
│   ├── config.py         DB path resolution (env → walk-up → ~/.selvedge)
│   ├── storage.py        SelvedgeStorage — SQLite CRUD layer + entity-path canonicalization
│   ├── aggregates.py     summary() — schema-versioned digest library (no LLM, no tool)
│   ├── server.py         FastMCP server — 8 tools exposed to AI agents
│   ├── importers.py      Migration file parsers — SQL DDL + Alembic
│   └── cli.py            Click + Rich CLI — init, status, diff, blame, history, search, log, migrate-paths, import, export, install-hook
├── scripts/
│   └── coverage_check.py cross-references git log vs Selvedge events
├── tests/
│   ├── test_storage.py
│   ├── test_server.py
│   ├── test_cli.py
│   └── test_importers.py
├── docs/
│   ├── getting-started.md
│   └── architecture.md   (this file)
├── pyproject.toml
├── CHANGELOG.md
├── README.md
└── CLAUDE.md
```

### Tech stack
- **Python 3.10+** — matches pandas positioning (Python-first)
- **mcp** — official Anthropic MCP Python SDK (FastMCP)
- **SQLite** — zero-config local storage; WAL mode for concurrency
- **Click** — CLI framework
- **Rich** — terminal output formatting
- **Hatchling** — build backend
- **pytest** — test runner

---

## Data model

### ChangeEvent

The central entity. Every recorded change is one row in the `events` table.

| Field | Type | Description |
|-------|------|-------------|
| `id` | TEXT PK | UUID4 |
| `timestamp` | TEXT | UTC ISO 8601 |
| `entity_type` | TEXT | column, table, file, function, class, endpoint, dependency, env_var, index, schema, config, other |
| `entity_path` | TEXT | Dot/slash notation path (see conventions below) |
| `change_type` | TEXT | Validated `ChangeType` values: add, remove, modify, rename, retype, create, delete, index_add, index_remove, migrate, supersede, revert, reject |
| `diff` | TEXT | The actual change — SQL migration, code diff, or description |
| `reasoning` | TEXT | Why the change was made — the captured intent |
| `agent` | TEXT | Agent or tool name (free text; use `human` for manual entries) |
| `session_id` | TEXT | Agent session/conversation ID |
| `git_commit` | TEXT | Git commit hash this change lands in |
| `project` | TEXT | Repository/project name |
| `changeset_id` | TEXT | Groups related changes into a named feature/task (e.g. `"add-stripe-billing"`) |
| `metadata` | TEXT | JSON blob for extensibility |

### entity_path conventions

```
users.email           → DB column (table.column)
users                 → DB table
src/auth.py::login    → function in file (path::symbol)
src/auth.py           → file
api/v1/users          → API route
deps/stripe           → dependency
env/STRIPE_SECRET_KEY → environment variable
```

Prefix queries work everywhere: `users` matches `users`, `users.email`, `users.created_at`.

---

## MCP Server tools

The MCP server (`selvedge/server.py`) exposes these 7 tools to AI agents:

### `log_change`
Record a change. Call this immediately after making any meaningful change.

**Required:** `entity_path`, `change_type`
**Optional:** `diff`, `entity_type`, `reasoning`, `agent`, `session_id`, `git_commit`, `project`, `changeset_id`, `rename_from`

The `reasoning` field is validated at write time — the server returns a `warnings` array if it's empty, too short (< 20 chars), or a generic placeholder like `"user request"` or `"done"`. The `entity_path` is also shape-checked per `entity_type` (e.g. a `function` path without `::`) — a soft warning, never a rejection. Aim for a full sentence describing intent.

The `changeset_id` field groups related events under a shared slug (e.g. `"add-stripe-billing"`). All events in a changeset can be retrieved together via the `changeset` tool.

The `rename_from` field (with `change_type="rename"`) records a rename as the dual-event pattern — a `rename` event on the old path plus a `create` event on the new path with `metadata.renamed_from` set — so blame/diff/`prior_attempts` on the new path keep the history. Rename is a `log_change` parameter, not a separate tool.

`entity_path` is canonicalized on write (strip `./`, collapse `//`, normalize separators to `/`, trim; **case preserved**) at a single storage chokepoint shared by the MCP and CLI write paths, so `src/auth.py::login` and `./src/auth.py::login` resolve to the same entity. The `selvedge migrate-paths` CLI backfills existing rows.

### `diff`
Get change history for an entity or entity prefix. Returns list of events, newest first.

### `blame`
Get the most recent change to an exact entity path — what, when, who, why.

### `history`
Filtered history across all entities. Supports `since` (ISO or relative like `7d`, `30d`, `1y`), `entity_path`, `project`, `limit`.

### `changeset`
Get all events belonging to a `changeset_id`, oldest first. Use to reconstruct the full scope of a feature or task across multiple entities.

### `search`
Full-text substring search across `entity_path`, `diff`, `reasoning`, `agent`.

### `prior_attempts`
Given an `entity_path` or a free-text `description`, return prior change attempts on that entity, each annotated with an inferred `outcome` (`reverted` / `reopened` / `active`), a `confidence` (`proximity_high` / `proximity_low`), `outcome_reasoning` (why a reverted attempt was rejected), and — since v0.3.9.1 — the supersede-trail fields `superseded_by`, `supersede_reasoning`, `current_status`, plus `match_type` / `similarity`. Outcome is inferred from add→remove proximity within a configurable window, upgraded by explicit `revert` events (v0.3.9.1) and explicit supersede links; the `reject` type arrives in v0.3.11. An optional `fuzzy` query adds semantically similar records via the `selvedge[semantic]` extra (substring fallback with a note when absent). Conservative-recall: `min_confidence` defaults to `proximity_high`, so an empty list is the preferred answer over a false positive. Templated, no LLM in core, pull-only.

### `stale_decisions`
Two surfacing rules since v0.3.9.1, both deterministic. **Date-based** (`flag="revisit_due"`, v0.3.8): events whose `revisit_after` has passed AND whose entity is still in active use — queried (`blame` / `diff` / `prior_attempts`) at or after the decision, or the decision's `changeset_id` saw later sibling activity; **pure age alone never surfaces**, which is the noise defense against old-but-correct decisions. **Condition-based** (`flag="review_suggested"`, v0.3.9.1): events whose `stale_when` text keyword-overlaps a *later* change event (≥2 meaningful tokens) — the named invalidation evidence may have happened; surfacing only, the follow-up is an explicit `supersede`. Filterable by `entity_path`, `project`, `agent`. Each result is the event plus `flag`, `revisit_due`, `days_overdue`, `active_use_signals`, `matched_terms`, `matched_event_id`, and a templated `stale_reason`. `expires_when` evaluation arrives in v0.3.11. Templated, no LLM.

---

## CLI commands

```bash
selvedge init                              # init .selvedge/ in current dir
selvedge status                            # summary + recent events
selvedge diff users.email                  # history for an entity
selvedge diff users --limit 50             # all users.* columns, 50 entries
selvedge blame payments.amount             # most recent change + context
selvedge history                           # all history
selvedge history --since 7d                # last 7 days
selvedge history --entity users --since 30d
selvedge history --project my-api
selvedge search "billing"                  # full-text search
selvedge prior-attempts users.auth_token   # prior attempts + inferred outcome (CLI parity, v0.3.8)
selvedge prior-attempts -d "sso token" --all  # free-text mode, widened recall
selvedge prior-attempts --fuzzy "payment tokens"  # semantic recall (v0.3.9.1, selvedge[semantic])
selvedge supersede payments.card_token -r "Provider vaults cards now."  # re-open a reverted decision (v0.3.9.1)
selvedge index                             # build/update the optional embeddings index (v0.3.9.1)
selvedge stale                             # decisions due: revisit_after passed, or stale_when matched (v0.3.9.1)
selvedge stale --json                      # cron / Slack-friendly
selvedge log users.phone add --reasoning "2FA" --agent me  # manual entry
selvedge log users table add --revisit-after 90d --reasoning "..."  # dated decision (v0.3.8)
selvedge log new.path rename --rename-from old.path        # dual-event rename
selvedge log payments add --constraint "..." --stale-when "..."  # structured decision fields (v0.3.9.1)
selvedge migrate-paths                     # dry-run re-canonicalization + collisions report
selvedge migrate-paths --apply             # write canonical entity_paths (backfill)
selvedge stats                             # tool call coverage (per-tool, per-agent, missing-reasoning)
selvedge doctor                            # PASS/WARN/FAIL health check (DB path, schema, hook, MCP wiring)
selvedge doctor --agent codex              # project hook configuration; client activation remains unverified
selvedge ledger --json                     # read-only decision snapshot with attribution and chain checks
selvedge import ./migrations/              # backfill from SQL/Alembic migration files
selvedge import ./migrations/ --dry-run   # preview without writing
selvedge import --from-git --since v0.3.0  # seed pre-Selvedge reverts from git history (v0.3.9.1)
selvedge export --since 30d --output history.json
selvedge install-hook                      # install git post-commit hook
selvedge backfill-commit --hash abc123     # manually backfill a git commit hash
```

Read commands support `--json` for machine-readable output; check each command's `--help` for its options.

---

## DB path resolution

Order of precedence:
1. `SELVEDGE_DB` environment variable
2. Walk up from CWD looking for an existing `.selvedge/` directory
3. `~/.selvedge/selvedge.db` (global fallback)

This means `selvedge init` in a project root locks that project to its own DB.
The global fallback ensures agents always have somewhere to write even before `init` is run.

---

## Running the MCP server

```bash
# After pip install
selvedge-server

# Or directly
python -m selvedge.server
```

### Local stdio MCP configuration

Register `selvedge-server` in your client's MCP settings. This common JSON
shape is illustrative; use the settings format and location your client expects.
```json
{
  "mcpServers": {
    "selvedge": {
      "command": "selvedge-server"
    }
  }
}
```

### With a project-specific DB
```json
{
  "mcpServers": {
    "selvedge": {
      "command": "selvedge-server",
      "env": {
        "SELVEDGE_DB": "/path/to/your/project/.selvedge/selvedge.db"
      }
    }
  }
}
```

### Opt-in query-only MCP profile

The default server still registers all eight tools. With the query-only
startup profile, a separate FastMCP server is constructed with an explicit
allowlist of the seven query functions; the writer is never registered on
that server. The same function implementations and tool schemas are reused.
New full-server tools are not automatically exposed in the restricted
profile. Startup selects the profile once; it cannot be switched through an
MCP request.

This controls tool capability, not storage immutability. Existing query
functions can initialize or migrate the database and write local access
records, and other processes are not restricted. See
[query-only setup and limits](getting-started.md#optional-query-only-mcp-sessions).

---

## System prompt / end-user agent instructions

Add this to the agent's system prompt or project instruction file:

```
Use Selvedge for change tracking through its CLI or optional MCP connection
(MCP server: selvedge). Both use the same local store. Use whichever route is
available in the current workflow.

Rules:
- Call selvedge.log_change immediately after adding, modifying, or removing
  any DB column, table, function, API endpoint, dependency, or env variable.
- Set `reasoning` to the user's original request or the problem being solved.
  Write at least one full sentence — the server will warn on empty, very short,
  or generic values like "user request" or "done".
  Good example: "User asked to add 2FA — needs phone number to send SMS codes."
- Set `agent` to a stable name for the agent or tool making the change.
- Set `session_id` if you have access to the current session/conversation ID.
- Set `git_commit` to the commit hash once you know it.
- For multi-entity changes (e.g. adding a whole feature), set a shared `changeset_id`
  on all related log_change calls — use a short slug like "add-stripe-billing".
  This lets anyone query the full scope of the change with selvedge.changeset().
- Before editing an entity, call selvedge.prior_attempts on it — if the same change
  was tried before and reverted, you'll see the prior reasoning and why it was
  rejected, and can change your plan instead of repeating a rejected approach.
  (Where a compatible edit-gate hook is installed and active, watched edits
  require this lookup. Hook capabilities and activation depend on the client.)
- A reverted decision is not a permanent ban. If the constraint that killed it
  no longer holds, re-open it explicitly with change_type="supersede" (never
  re-apply a reverted change without superseding it first). Use
  change_type="revert" when you roll a change back — clearer than a plain remove.
- Then call selvedge.diff or selvedge.blame for the entity's broader history before
  conflicting with past decisions.

The same operations are on your shell. The CLI and MCP interface use the same
local store (selvedge is on your PATH after install). The CLI does not require
a running MCP server. Use the route that fits the current workflow and keeps
context light:
- Check an entity first: selvedge prior-attempts <entity>, then selvedge blame /
  selvedge diff for its broader history.
- Log a change: selvedge log <entity> <change_type> --reasoning "<why>"
  (for a rename add --rename-from <old>).
- Re-open a reverted decision: selvedge supersede <entity> --reasoning "<why>".
- Find things: selvedge search "<query>", selvedge history --since 7d,
  selvedge stale (decisions now due for a revisit).
Add --json to any read command; selvedge <command> --help gives detail on demand.
```

> Kept in lockstep with `selvedge/prompt.py`'s `PROMPT_BLOCK` (the canonical
> block `selvedge prompt` / `selvedge setup` install). Change one, change the
> other — `tests/test_prompt.py` asserts the CLI section is present.

---

## Phase plan

> **Keeping this accurate:** The source of truth for what's shipped is `CHANGELOG.md`.
> If checkboxes here drift from reality, trust the changelog and update this file.
> Reconcile this plan against the changelog at each release. The current-status
> section above takes precedence over historical sequencing notes.

### Phase 1 — Core (DONE ✓ · v0.1.0)
- [x] MCP server with 5 tools (log_change, diff, blame, history, search) — `changeset` added in v0.2.1; the current eight-tool surface also includes `prior_attempts` and `stale_decisions`
- [x] SQLite storage with WAL mode
- [x] CLI (init, status, diff, blame, history, search, log, stats)
- [x] Local tool call telemetry + `scripts/coverage_check.py`
- [x] PyPI package with entry points
- [x] Test suite — storage, server, CLI (57 tests)

### Phase 2 — Integrations (DONE ✓ · v0.2.0)
- [x] Git hook: `selvedge install-hook` — post-commit hook auto-backfills `git_commit`
- [x] `selvedge backfill-commit --hash HASH` — manual git hash backfill
- [x] Migration file parser (`importers.py`) — raw SQL DDL + Alembic Python files
- [x] `selvedge import PATH` — CLI command with `--dry-run`, `--json`, `--format`, `--project`
- [x] `selvedge export` — dump history as JSON/CSV with full filter support

### Phase 2.5 — Quality + Grouping (DONE ✓ · v0.2.1)
- [x] `changeset_id` field on ChangeEvent — groups related changes under a named slug
- [x] `changeset` MCP tool — retrieve all events in a changeset, oldest first
- [x] `storage.list_changesets()` — summary view of all changesets with event counts
- [x] Reasoning quality validator in `log_change` — warns on empty, short, or generic reasoning

### Phase 2.6 — Correctness pass (DONE ✓ · v0.3.0)
- [x] `selvedge.timeutil` module — shared relative-time parser and UTC normalizer
- [x] `m` = minutes / `mo` = months (was: `m` = months, contradicting every CLI convention)
- [x] Unparseable `--since` raises rather than silently returning empty results
- [x] `LIKE` queries escape `_` and `%` (was: underscore matched any char in search/prefix queries)
- [x] All timestamps normalized to UTC `...Z` form on write (was: mixed-tz sorted by ASCII order)
- [x] `CREATE TABLE` importer emits per-column events (was: zero events for inline columns → blame failed)
- [x] `RENAME TABLE` / `RENAME COLUMN` emit two events so blame works under both old and new names
- [x] `ChangeEvent.__post_init__` validates `entity_path`, `change_type`, `entity_type`
- [x] `get_db_path` requires the DB file (not just dir), warns on global fallback
- [x] `backfill_git_commit` window 10 → 60 min; `selvedge status` shows missing-commit count
- [x] `storage.log_event_batch()` for atomic, fast bulk imports
- [x] `selvedge log` CLI uses `click.Choice` for `change_type`
- [x] `tests/test_adversarial.py` — 25 tests locking in the new behavior
- [x] README "What's new in v0.3.0" section + outdated docs fixed (`m`/`mo`, `changeset` CLI)

### Phase 2.7 — Hardening (DONE ✓ · v0.3.1)
- [x] Concurrency safety: connection-with-retry on `database is locked`,
      exponential backoff, `PRAGMA busy_timeout = 5000`, multi-threaded
      writer test
- [x] `_session()` context manager fixes the long-standing connection leak
      (`with self._connect()` managed the transaction but never closed)
- [x] `selvedge.migrations` — explicit `schema_migrations` table, atomic
      per-migration transactions, bootstrap detection for pre-versioning DBs
- [x] `selvedge.logging_config` — `SELVEDGE_LOG_LEVEL` env var, namespaced
      `selvedge.*` loggers, entry-point-only `configure_logging()`
- [x] `selvedge.validation` — shared reasoning-quality validator used by
      both `server.log_change` and CLI `selvedge log`
- [x] Fixed regex bug in generic-reasoning patterns (`^fixed?$` matched
      "fixe"/"fixed", not "fix"/"fixed"; same for add/remove/update/change)
- [x] Public API exports in `__init__.py` with `__all__` and frozen-surface
      test (`tests/test_public_api.py`)
- [x] CI gates: ruff, mypy (pragmatic strict), pytest-cov ≥85%; 92% at that milestone
- [x] MCP protocol smoke tests (`tests/test_mcp_protocol.py`) — boots real
      `selvedge-server` subprocess and round-trips every tool over stdio

### Phase 2.8 — Observability polish (DONE ✓ · v0.3.2)
- [x] **`selvedge doctor` command** — single health-check that walks the
      ambient state agents run into and reports each one PASS/WARN/FAIL/INFO:
      DB path resolution (with precedence step), `.selvedge/` existence,
      schema migration version, post-commit hook status, last hook failure,
      last `tool_calls` timestamp, `SELVEDGE_LOG_LEVEL` validity. `--json`
      for machine output, exits 1 on any FAIL.
- [x] **Hook failure surfacing** — post-commit hook now writes to
      `.selvedge/hook.log` on failure (shell PATH missing, backfill error),
      and both `selvedge status` and `selvedge doctor` surface the most
      recent failure line.
- [x] **`selvedge stats` upgrades**: per-agent breakdown (catches
      under-instrumented agents) and `missing_reasoning` count (events
      whose validator-flagged reasoning was logged anyway). `--since`
      filter already shipped in v0.3.0.
- [x] **CI matrix for SQLite versions** — `sqlite-matrix` job builds
      SQLite 3.37.2 / 3.42.0 / 3.45.3 from source and runs the suite
      against each via LD_PRELOAD; verifies the swap took before running.
      Python matrix expanded to 3.10–3.13 with bundled-SQLite version
      printed per row.

### Phase 2.9 — Discoverability + ergonomics (DONE ✓ · v0.3.3)
> Originally scoped as "First-run that just works" — but a stronger
> need surfaced mid-cycle around MCP tool schema completeness for
> directory scoring (Smithery quality score 78/100, blocking the
> verified badge). The first-run wizard work moved to Phase 2.10; this
> phase shipped as a discoverability + DX-polish release. No new tools,
> no behavior changes that affect stored data.

- [x] **Per-parameter descriptions on every MCP tool.** All 6 tools
      now declare each parameter via `Annotated[T, Field(description=...)]`,
      populating `inputSchema.properties.<param>.description` in the
      live tool listing. Coverage went 0/21 → 21/21. Helps any agent
      reading `tools/list` to pick the right tool — Claude Code,
      Cursor, Copilot, MCP Inspector all surface these at decision
      time. Knock-on benefit for every directory that introspects the
      live server (Smithery, Glama, PulseMCP).
- [x] **MCP tool annotations on every tool.** `readOnlyHint`,
      `destructiveHint`, `idempotentHint`, `openWorldHint`, and a
      human-friendly `title`. `log_change` is the only writer
      (append-only, not idempotent). The five readers are all
      read-only + idempotent. None are open-world. Lets MCP clients
      gate or surface tools appropriately.
- [x] **`outputSchema` on `log_change` and `blame`.** New
      `LogChangeResult` and `BlameResult` TypedDicts in
      `selvedge.server` give the JSON-RPC layer concrete output
      schemas to advertise. The four list-returning tools already had
      auto-generated schemas; this brings the dict returners in line
      so all 6 tools advertise their output.
- [x] **Stable response shapes.** `log_change` always returns `id`,
      `timestamp`, `status`, `error`, and `warnings` — empty values
      when not applicable, easier to type-check without branching.
      `blame` does the same on miss: every event field empty, `error`
      carries the "no history found" message. The `isError` convention
      (empty-history → `{"error": "..."}` with protocol-level
      `isError: false`) is now codified in the module docstring so
      the decision is intentional, not accidental.
- [x] **Custom server icon.** "Stitched timeline" mark — a horizontal
      running stitch where each visible stitch is a captured change
      event. Originally lived at `assets/icon.svg` and a 512×512
      `assets/icon.png`, shipped in the Smithery bundle. Replaces the
      auto-generated mosaic. *(Superseded post-v0.3.6: redesigned to
      a minimalist 'S' + selvedge edge stitch mark; current art lives
      at `docs/icon.png` and is referenced by `manifest.json`. See
      [Unreleased] in `CHANGELOG.md`.)*
- [x] **Tool-level descriptions dedented at startup.** Each tool's
      docstring runs through `inspect.cleandoc` once at import time so
      `tools/list` doesn't leak the function-body indent.
- [x] **`CLAUDE.md` ↔ `docs/architecture.md` split.** `CLAUDE.md` is
      now a thin agent-instructions file (sources of truth, code
      conventions, version bump checklist). The architecture, data
      model, MCP tool reference, full CLI reference, phase plan, and
      non-goals all moved to `docs/architecture.md`. Reduces noise on
      every agent session boot and gives the architecture doc a stable
      home.
- [x] **MCP Inspector smoke test in CI parity.** The new test helper
      in `tests/test_mcp_protocol.py::_payload` handles all three
      FastMCP response shapes (list-wrapped, dict-direct, content-only),
      so the round-trip suite works against the new TypedDict returns.
- [x] **Naming (+6pt) — deferred to v0.4.x.** Smithery flags `diff`,
      `history`, `search` as too-generic tool names. Adding a
      `selvedge_` prefix would clear it but is a breaking change for
      users with existing `CLAUDE.md` instructions referencing
      `selvedge.diff` etc. Wait for v0.4.x where breaking changes are
      already on the table.

Outcome: projected Smithery quality score 78 → ~94, clearing the >80
threshold for the **verified** badge (the only other verification
route — TXT record on homepage host — is blocked while homepage is
github.com).

### Phase 2.10 — First-run that just works (DONE ✓ · v0.3.4)
> The biggest user-funnel cliff today is first-run: pip install, edit
> `~/.claude/config.json`, restart agent, `selvedge init`, copy-paste a
> system prompt, install the git hook — six steps and three of them are
> documentation lookups. Goal: collapse this to one command and make the
> agent integration discoverable instead of memorized. (Originally
> scoped as Phase 2.9 / v0.3.3; deferred when v0.3.3 became a
> discoverability-only release.)

- [x] **`selvedge setup` interactive wizard** — detects installed AI
      tooling (Claude Code, Cursor, Copilot) by looking for their config
      files, offers to install the MCP entry into each one in place,
      runs `selvedge init` if not already done, prompts to install the
      post-commit hook, and offers to drop the recommended agent prompt
      block into `CLAUDE.md` / `.cursorrules`. `--non-interactive` for
      scripted installs (CI bootstrap, devcontainer postCreate).
- [x] **`selvedge prompt` command** — prints the canonical agent
      instructions paragraph; `--install <file>` writes the block to a
      target file (idempotent, preserves the rest of the file). Lets
      users keep the prompt in source control without copy-paste drift.
- [x] **`selvedge watch`** — live-tail of new events as they're logged.
      Trust-but-verify for users who want to see what their agent is
      capturing in real time, and a much better debugging surface than
      "run `selvedge status` repeatedly." Should respect `--since`,
      `--entity`, `--project`, and `--agent` filters.
- [x] **Better first-run errors** — replace "no tool calls recorded yet"
      with a one-liner that points at `selvedge setup`. Detect the
      common "MCP entry exists but agent not restarted" case from
      `tool_calls` being empty for ≥5 minutes after install.
- [x] **Onboarding test coverage** — `tests/test_setup.py` covering the
      detect/install paths for each agent type (uses tmp_path config
      fixtures, no real config touched).

> **Release-scope rule (codified 2026-05-10):** Every v0.3.x and
> v0.4.x phase below is sized as one focused unit of work — one
> coherent theme, ~3-5 features, ≤30 new tests, ~400-800 LoC, one
> focused week. When a theme grew larger than that during planning,
> it was split across multiple phases. The cost is more releases;
> the win is smaller blast radius per ship and tighter feedback
> loops. See "Release scope discipline" in the cross-cutting risk
> register.

### Phase 2.11 — Recovery basics (v0.3.5)
> v0.3.1 made the runtime safe; v0.3.2 made problems visible; v0.3.5
> ships the *minimum viable* "what happens when something has gone
> wrong" surface. Verify so users can detect corruption. Backup so
> they have a known-good snapshot to fall back to. The retention
> half ships separately in v0.3.6; salvage (`selvedge repair`)
> remains conditional in Phase 2.21, only if reported corruption incidents
> warrant it. Theme: *find out what's wrong, take a safe snapshot.*

- [x] **`selvedge verify` command** — runs SQLite's
      `PRAGMA integrity_check`, validates the `schema_migrations` set
      against `MIGRATIONS`, and walks both tables for invariants
      (entity_path non-empty, change_type in valid set, timestamp
      parseable, no orphaned tool_calls). **Two-tier exit codes:**
      must-fail conditions (corruption, schema violation, unknown
      change_type values found in the store) exit non-zero.
      Should-warn conditions (orphan `changeset_id` references,
      missing `git_commit` past the backfill window) print warnings
      but exit 0 by default; pass `--strict` to escalate warnings to
      failures. Categorization lives in `selvedge.verify.CHECK_TIERS`
      and is locked in by `tests/test_verify.py`.
- [x] **`selvedge backup` command** — produces a known-good copy of
      `.selvedge/selvedge.db` via SQLite's online backup
      (`VACUUM INTO`), default destination
      `.selvedge/backups/selvedge-YYYYMMDD-HHMMSS.db`. Hardcoded
      `keep_last=7` for this release; the setting becomes
      `backup_keep_last` in `.selvedge/config.toml` when that file
      lands in v0.3.10. `.selvedge/backups/` added to the `.gitignore`
      template applied by `selvedge init`; existing repos get the
      same line on first `selvedge backup` run.
- [x] **Doctor — minimal expansion**: `last_backup` row (INFO when
      fresh, WARN >7 days, FAIL when no backups exist and the events
      table has ≥10k rows) plus `schema_migrations`-downgrade
      detection (FAIL when `schema_migrations` contains a version
      not in the current `MIGRATIONS` tuple). Bigger doctor curation
      pass deferred to v0.3.8 when more checks are stacking up.
- [x] **Release-cycle checklist** — already landed in this doc and
      in `CLAUDE.md` via the prior planning pass. No code work; the
      v0.3.5 ship just exercises it for the first time: pyproject +
      `__init__.py` + manifest.json + server.json bumped together,
      `actions/checkout` / `setup-python` / `action-gh-release` to
      Node-20-supported majors (deadline 2026-06-02), README
      "What's new" stack-cap at 2, Smithery hand-zip + publish,
      paired PR against the website repo.
- [x] **Tests** — `test_verify.py` (13), `test_backup.py` (7),
      `test_doctor.py` extension (4). Total: 24 new tests (within ≤25 budget).

#### Risks acknowledged & mitigations

- **`selvedge verify` as a CI gate becoming `|| true`**: defended
  with the must-fail vs. should-warn tiering and `--strict` to opt
  into hard-failure mode. Users can wire verify into CI on day one
  without turning it off the first time a warning fires.
- **`integrity_check` slow on large DBs**: documented in `--help`;
  a `--quick` mode lands in a later release if telemetry shows it's
  needed.
- **Backups accidentally committed to git**: defended by adding
  `.selvedge/backups/` to `.gitignore` on first init and on first
  backup run in existing repos.

### Phase 2.12 — Retention basics (v0.3.6)
> The orthogonal half of the recovery-and-retention theme: keep the
> noise table from growing forever. Standalone, single-theme. No
> destructive operations on the events table in this release — the
> events-prune path requires `.selvedge/config.toml` (v0.3.10) and
> ships then. Theme: *bound the noise.*
>
> **Shipped combined with the stay-current work as v0.3.6** — a
> one-time exception to the single-theme-per-release discipline
> locked in on 2026-05-10. Single-theme resumes at v0.3.7.

- [x] **`selvedge prune` command** — prunes `tool_calls` only in this
      release. Hardcoded default of 90 days; CLI flag `--days N`
      overrides. **No `--include-events` flag in v0.3.6** — the
      destructive path waits for `config.toml` in v0.3.10. Every
      prune writes a one-liner to `.selvedge/prune.log` (timestamp,
      count pruned, days threshold) so the pattern is visible later.
- [x] **Doctor — `prune.log` tail row + oversized-`tool_calls`
      warning** (WARN at row-count >100k for `tool_calls`; threshold
      revisitable once v0.3.5 telemetry has bedded in).
- [x] **Tests** — `test_prune.py` (~8), `test_doctor.py` extension
      (~2). Soft budget: ≤15 new tests.

#### Risks acknowledged & mitigations

- **Cron prune racing with `selvedge log`**: defended by WAL +
  `busy_timeout` already in place since v0.3.1. Prune's DELETE
  transaction won't deadlock with a concurrent insert.
- **Default retention too aggressive**: 90 days is long enough that
  the previous month's agents are still in the data. Surfaced
  explicitly in `selvedge prune --help`.

### Phase 2.13 — `prior_attempts` wedge + entity foundation (v0.3.7)
> Brand-defining release. `prior_attempts` is the MCP tool that makes
> Selvedge's MCP-first / decision-archaeology positioning legible —
> an agent about to attempt X gets told "this was tried before and
> rejected, here's why." `prior_attempts` queries by entity, so this
> release first ships the entity-canonicalization foundation it sits
> on top of: fixing the silent history-split problem (where
> `src/auth.py::login` and `./src/auth.py::login` resolve to
> different entities) before a feature whose quality depends on
> accurate entity matching makes the bug user-visible. Ships *with*
> the positioning artifacts (demo, comparison page, README) because
> shipping the tool without making the wedge visible wastes the
> cycle. Supporting CLI surface (`audit` / `digest` / `pr-comment`)
> remains proposed in Phase 2.22 (deferred from v0.3.9, which was
> reassigned to the Agent Trace exporter). Theme: *make the wedge
> legible — and
> the entity matching it relies on canonical.*

#### Entity foundation (lands first within the release)

- [x] **Entity-path canonicalization on write** — the storage write
      path normalizes `entity_path` deterministically: strip leading
      `./`, collapse `//`, normalize separators to `/`, trim
      whitespace. **Case preservation is intentional** — filesystems
      vary (case-insensitive on macOS/Windows by default,
      case-sensitive on most Linux), and silent case-folding would
      collapse entities that are genuinely distinct on case-sensitive
      hosts. The cross-platform stance is documented; lint suggests
      case-collision watch in `selvedge doctor` as a should-warn row
      when sibling paths differ only by case. Canonicalization lives
      in `selvedge.storage.canonicalize_entity_path` and is the
      single chokepoint exercised by both the MCP write and the CLI.
- [x] **`selvedge migrate-paths` one-shot backfill** — re-canonicalizes
      existing rows. **`--dry-run` is default-on** (must pass
      `--apply` to write) and prints a collisions report:
      pre-canonicalization paths that would converge to the same
      value, letting the user inspect before the merge collapses
      history. Idempotent — re-running after `--apply` is a no-op.
      One audit row per run goes to a new `path_migrations` table
      so the operation is visible to `doctor` and to future
      releases.
- [x] **Rename support via `log_change` extension** (no new MCP
      tool). Add a `rename_from` parameter to `log_change`; when
      set together with `change_type="rename"`, the storage layer
      emits the same dual-event pattern the SQL DDL importer already
      uses internally — rename event on the old path, create event
      on the new path with `metadata.renamed_from` set. **Tool-
      surface discipline call**: rename is the same write primitive
      as `log_change` with one extra parameter, not a genuinely new
      shape. Folding here keeps the v0.3.7 MCP surface at +1 tool
      (`prior_attempts` only) instead of +3, and agents discover
      the rename pattern through the existing `log_change`
      docstring (worked rename example added in the same PR).
- [x] **Soft validation warnings in `log_change`** — pattern-shape
      checks per `entity_type` that warn but never reject:
      `function`/`method` paths without `::`, `column` paths without
      `.`, `file` paths without a separator or extension. Consistent
      with the v0.3.4 reasoning-quality validator pattern (nudge,
      not gate). Patterns live in `selvedge.validate.ENTITY_PATTERNS`
      so they can be extended without touching the write path.
- [x] **Explicit non-goal — no code parser, no AST.** Selvedge does
      not extract entities from source code; it stores what the
      agent tells it, canonicalized and queryable. AST work is
      language-specific, drags in dependencies, and fights the
      dependency-free-core rule. Documented in the release notes
      and added to the cross-cutting non-goals section so the
      boundary survives roadmap pressure.

#### Wedge

- [x] **`prior_attempts` MCP tool** — given a description or
      `entity_path`, returns prior change events at the same path or
      shape with their `reasoning`, `change_type`, and inferred
      outcome. v0.3.7 infers outcome from add→remove proximity
      (within a configurable window) because explicit
      `reject`/`revert` change_types don't ship until v0.3.11.
      **Conservative-recall posture**: each result carries a
      `confidence` field (`proximity_high` | `proximity_low`),
      default returns only `proximity_high`; callers must pass
      `min_confidence="proximity_low"` to see the noisy long tail.
      Empty result preferred over false positives — one shot at the
      agent's trust budget. Pull-model only. Templated output, no
      LLM calls.
- [x] **Aggregate helper ships as a library, not an MCP tool.**
      The grouped-digest logic (changesets touched, agents
      involved, top entities by activity) lands in
      `selvedge.aggregates.summary()` as a pure Python function
      that the proposed `selvedge audit` and `selvedge digest`
      commands in Phase 2.22 would consume directly. **Tool-surface discipline call**: an
      MCP `summary` tool would be a genuinely new shape (aggregate
      vs. event-list), but the agent-facing use case is thin —
      agents calling `prior_attempts` already get the relevant
      events and can roll up client-side if they want. Promote
      to MCP later only if usage telemetry shows agents actually
      reach for an aggregate primitive. Schema-versioned via
      `summary_version` in the dataclass so the shape can be
      lifted to MCP without breaking future CLI consumers.
- [x] **Positioning artifacts (release-blocker, not optional polish):**
    * `docs/comparison.html` update naming `prior_attempts` as the
      "alternatives tried, rejected paths" capability the
      line-attribution competitors don't have. Site PR in the
      website repo mirrors this.
    * 60–120-second demo recording — Claude Code session that calls
      `prior_attempts` mid-task, sees a past rejection, changes its
      plan — saved to `docs/demos/prior-attempts.mp4` with a
      checked-in transcript at `docs/demos/prior-attempts.md`.
    * Worked-example section in `README.md` (counts toward the
      "What's new" stack cap for this release).
- [x] **Tests** — `test_entity_canonicalize.py` for the
      canonicalization function and its invariants (~6),
      `test_migrate_paths.py` for the backfill including the
      dry-run collisions report (~6), `test_server.py` /
      `test_mcp_protocol.py` extensions covering `prior_attempts`
      and the rename extension to `log_change` (~10),
      `test_aggregates.py` for the library-level digest helper
      (~6), `test_prior_attempts.py` for confidence-tier +
      proximity-window behavior (~8). Soft budget: ≤40 new tests
      (overrun vs. the standard ≤30 because the entity foundation
      lands in the same release as the wedge; release notes call
      this out explicitly per the budget-overrun discipline).

#### Risks acknowledged & mitigations

- **`prior_attempts` false-positive trust erosion**: defended with
  the conservative-recall default (`proximity_high` only). One shot
  at the agent's trust budget; empty result preferred over wrong
  result. The exact classifier in v0.3.11 (`reject`/`revert`)
  upgrades the high-confidence tier without changing the API.
- **`summary` LLM-pressure**: templated is intentionally generic so
  consumers do their own downstream rendering. Schema versioned to
  defend against future shape changes pretextually justifying an
  LLM hop.
- **Wedge demo bit-rot**: transcript checked in (not just the .mp4),
  version-tagged recordings (`prior-attempts-v1.mp4`, etc.), and a
  doctor INFO line if the `prior_attempts` response shape changes
  so we know to re-record.
- **`migrate-paths` collapsing genuinely-distinct entities**:
  defended by `--dry-run` default-on plus the collisions report
  that surfaces converging paths *before* the write. The
  `path_migrations` audit table makes the operation reversible by
  inspection (which row was rewritten from what) even if the v3.x
  line doesn't ship a programmatic undo.
- **Case-folding pressure from contributors on macOS**: documented
  cross-platform stance — we preserve case so Linux installs don't
  get silent collisions. `doctor` should-warn row surfaces
  sibling paths that differ only by case so case-collisions stay
  visible without being silently merged.
- **Tool-count growth in the active-memory arc**: v0.3.7 adds
  one new tool (`prior_attempts`) → 7 total; v0.3.8 adds one
  more (`stale_decisions`) → 8 total. Two earlier candidates
  (`log_rename`, `summary`) were dropped from the MCP surface in
  favor of folds — rename as a `log_change` extension, summary
  as a `selvedge.aggregates` library helper — after a
  consolidation review on 2026-05-10. The v0.4.0 consolidation
  review still happens but with a lighter list; its main target
  becomes the `diff` / `blame` / `history` overlap that's been
  the real decision-fatigue surface since Phase 1.
- **`summary` library-only ships under-served if agents *do*
  want an aggregate MCP primitive**: defended by the
  `summary_version` field on the dataclass — schema-versioned
  from day one so lifting it to MCP later doesn't break future
  CLI consumers. Promotion criterion is telemetry signal,
  not a roadmap commitment.
- **Keep-separate decision for `prior_attempts` (and v0.3.8's
  `stale_decisions`) deserves to be documented, not just
  defaulted**: both are *wedge primitives* whose discoverability
  in the agent's tool listing is the point. Folding either into
  `history(prior_attempts=True)` / `history(stale=True)` would
  preserve the capability but lose the legibility, which is the
  asset. Reviewed and reaffirmed 2026-05-10 alongside the
  `log_rename` / `summary` folds. Any future "why not just fold
  these too?" pressure bounces against this paragraph.
- **Entity foundation scope leaking into a code-extraction roadmap**:
  the explicit-non-goal bullet plus the cross-cutting non-goals
  section update is the durable defense. Any future "wouldn't it
  be cool if Selvedge parsed Python" PR is bounced against this
  line.

### Phase 2.14 — Active memory v1 / date-based (v0.3.8)
> Selvedge's append-only log learns to know when its own data is
> stale. v0.3.8 ships the *date-based* half — a `revisit_after`
> column and a stale-decisions surface that consumes it. The
> pattern-based half (`expires_when` grammar, `reject`/`revert`
> change_types) ships in v0.3.11. **The v3 schema migration in this
> release adds *both* nullable columns** (`revisit_after` and
> `expires_when`) even though the `expires_when` evaluator doesn't
> land until v0.3.11 — adding both nullable columns in one
> migration avoids a second migration two releases later. Theme:
> *decisions can carry an expiry date.*

- [x] **Schema migration v3** — adds two nullable TEXT columns to
      `events`: `revisit_after` (ISO-8601 date or relative offset
      from `timestamp`, e.g. `90d`) and `expires_when` (closed
      grammar, evaluator deferred to v0.3.11). Existing events get
      NULL on both. **Perf-regression test** runs the v3 migration
      against synthetic DBs at 10k, 100k, and 1M events with bounded
      time gates. Release notes call out the one-time migration
      cost on multi-million-event installs.
- [x] **`stale_decisions` MCP tool** — returns events whose
      `revisit_after` has passed. **Active-use weighting**: pure age
      does not surface as stale; an additional signal is required
      (recent `blame`/`diff` query of the entity OR sibling
      `changeset_id` activity OR `prior_attempts` lookup). Filterable
      by `entity_path`, `project`, `agent`. Date-based only in
      v0.3.8; `expires_when` evaluation lands in v0.3.11. Templated
      output, no LLM calls.
- [x] **`selvedge stale` CLI command** — same data surface,
      terminal-formatted, `--json` for cron / Slack jobs. Composes
      with the proposed `selvedge digest` (Phase 2.22) so the morning report can
      include "decisions that aged out yesterday."
- [x] **Reasoning-quality validator nudge** — when `change_type` is
      in `{add, modify, create, migrate}` and `entity_type` looks
      architectural (table, schema, dependency, config), the
      validator suggests setting `revisit_after`. Soft warning only,
      doesn't block writes.
- [x] **Doctor — signal-to-noise pass + stale-decisions check**.
      Curation pass deferred from earlier phases lands here: review
      every existing doctor row, demote ones that no longer fire
      usefully to INFO, retire any that have become wallpaper. Net
      warning count should not monotonically grow.
- [x] **Tests** — `test_active_memory.py` for schema migration v3
      backfill and stale-decision query semantics (~20),
      `test_migrations_perf.py` for the v3 perf gates (4),
      `test_public_api.py` update for the new `ChangeEvent` fields
      (+2). Soft budget: ≤25 new tests — **exceeded** this release, see
      below. The active-memory core lands within budget; the overage is
      the two bundled items (the `prior-attempts` CLI parity command and
      the CLI-awareness agent-block, each with its own tests).

#### Risks acknowledged & mitigations

- **`stale_decisions` noise from old-but-correct decisions**:
  defended with active-use weighting. Pure age does not surface as
  stale.
- **Schema migration v3 on large DBs**: `test_migrations_perf.py`
  asserts bounded time at 10k / 100k / 1M events.
- **Doctor warning fatigue**: signal-to-noise curation pass paired
  with the new stale-decisions row. Each new check requires a
  review of existing checks.
- **`expires_when` column unused until v0.3.11**: deliberate. The
  column add is in v0.3.8 so v0.3.11's evaluator landing doesn't
  require a second migration. Documented in v0.3.8's release notes.

### Phase 2.15 — Agent Trace export interop (v0.3.9)
> Selvedge becomes a **producer** of [Agent Trace](https://agent-trace.dev/),
> the open RFC (Cursor, Jan 2026) for AI code
> attribution traces. **Pulled forward from Phase 3.2 (v0.4.2).** The
> exporter was originally scheduled for the post-backend window, but the
> standard gained backing (Cloudflare, Vercel, Google Jules, Amp,
> OpenCode, git-ai) and shipping the producer early is a distribution
> wedge worth more than the wait. Non-breaking, opt-in, additive — the
> native model, the 8-tool MCP surface, and SQLite storage are untouched.
> **The originally-planned developer-ergonomics CLI surface (`audit` /
> `digest` / `pr-comment`) was displaced by this pull-forward and now
> remains proposed in Phase 2.22, without a release assignment.** Full mapping in
> `docs/agent-trace-interop.md`. Theme: *compatible producer, not
> competitor — shipped early.*

- [x] **`selvedge export --format agent-trace`** — emits Agent Trace
      **v0.1.0** records from the local event store, one per change
      event. Honors `--since` / `--entity` / `--project` filters; adds
      `--ndjson` (one record per line for large histories) and
      `--collapse-by-session` (merge events sharing a `session_id` into
      one record). Default JSON form is a self-describing bundle
      (`{agent_trace_version, producer, note, records: [...]}`).
- [x] **Conforms to the real v0.1.0 spec.** Line ranges live in
      `files[].conversations[].ranges[]`; `contributor` is typed
      `ai` / `unknown` (no `model_id` fabricated — Selvedge stores an
      agent name, not a models.dev id); `tool = {name: "selvedge", ...}`;
      `vcs` from `git_commit`. **All Selvedge-specific data lands under
      the reverse-domain `metadata["dev.selvedge"]` namespace** — NOT the
      `extensions.selvedge.*` shape the earlier draft assumed, which
      predated the published spec.
- [x] **`selvedge import --format agent-trace`** — lossless round-trip of
      a Selvedge export (entity, change_type, reasoning survive in
      `dev.selvedge` metadata); best-effort ingest of foreign producers
      (`change_type="modify"`, empty reasoning, validator warns).
- [x] **`range_unknown` honesty preamble** — entity-level events (DB
      column, env var, dependency) and migration-imported events have no
      line range, so they carry `metadata["dev.selvedge"].range_unknown:
      true` and an empty `files[]` rather than a fabricated `[1, 1]`
      placeholder. The export bundle's preamble explains the fidelity
      profile to consumers up front.
- [x] **`selvedge.exporters.agent_trace`** — the pure, dependency-free,
      no-LLM converter behind both directions (`event_to_trace_record`,
      `trace_record_to_event`, `extract_line_ranges`,
      `events_to_trace_records`, `validate_trace_record`) plus a vendored
      v0.1.0 JSON Schema (`selvedge/exporters/agent_trace_schema.json`).
- [x] **Tests** — `test_agent_trace_export.py` (35): round-trip, non-file
      entity preservation, line-range extraction, collapse-by-session,
      reasoning-quality passthrough, schema validation, CLI integration.
      Over the ≤20 Phase 3.2 budget by 15 — called out in the CHANGELOG.

#### Risks acknowledged & mitigations

- **AT export low-fidelity perception (`range_unknown`)**: preamble
  language explains the source of the flag; the interop doc and compare
  page document the fidelity profile so consumers aren't surprised.
- **AT spec movement**: shipped against the published v0.1.0 shape (not
  the pre-spec draft); `docs/agent-trace-interop.md` documents the
  mapping per version, and further drift is handled additively.
- **Pulling Phase 3.2 forward**: kept strictly non-breaking and opt-in,
  so it carries none of the v0.4.x backend/rename risk. The displaced
  developer-ergonomics surface is re-homed in Phase 2.22, not dropped.

### Phase 2.16 — Config + delivery (v0.3.10)
> **A deliberate two-theme release — the second exception to the
> single-theme rule and, like v0.3.6, explicitly not precedent.**
> The config half was already queued here: first-class
> `.selvedge/config.toml`, paired with the destructive prune path
> (which needs somewhere to read events retention from) and
> event-size bounds (which need somewhere to read truncation limits
> from). All three chain on config.toml; deferring config.toml from
> v0.3.5 lets the grammar settle in one release rather than
> expanding it across five.
>
> The delivery half responds to the strongest external critique of
> the read path: two independent 2026 papers — "Delivery, Not
> Storage" (arXiv 2607.20972) and PROJECTMEM (arXiv 2606.12329) —
> measured pull-model memory tools going unused (zero voluntary
> memory operations in 114 turns, pre-seeded store) while
> deterministic injection landed every time. Selvedge already ships
> the gate half: the v0.3.9.1 PreToolUse hook blocks re-edits of
> reverted entities with the prior reasoning inlined in the block
> message. What's missing is delivery when there is nothing to veto
> — at session start, and at the moment compaction destroys the
> session's reasoning. The two halves ship together rather than
> renumbering every downstream phase (that trade was already
> rejected once, 2026-05-10) — the delivery items are small,
> hook-shaped, and tool-count-neutral, and the config and delivery
> commit series stay separate so either half can revert alone.
> Theme: *the memory comes to the agent, and the store gets its
> dials.*

- [ ] **`.selvedge/config.toml`** — first-class project config,
      read on every entry point. Houses `retention_days_events`
      (default ∞), `retention_days_tool_calls` (default 90),
      `backup_keep_last` (default 7), `diff_bytes` (default 65536),
      `reasoning_bytes` (default 32768), `db_size_warn_mb` (default
      500), `stale_days` (default off, used by v0.3.8's
      `stale_decisions` fallback). Backwards compatible: missing
      file = current defaults. **Precedence rule (canonical):**
      `SELVEDGE_DB` env var always wins for DB-path resolution.
      All other settings: CLI flags > env vars > project-local
      `.selvedge/config.toml` > global `~/.selvedge/config.toml` >
      hardcoded defaults. Doctor prints which precedence step
      produced each effective setting. **Declared dependency:**
      `tomli` (Python 3.10) / stdlib `tomllib` (3.11+).
- [ ] **`selvedge prune --include-events` path** — now possible
      because config.toml hosts `retention_days_events`. Requires
      confirmation prompt AND `SELVEDGE_DESTRUCTIVE=1` in environment
      AND audit-log append to `.selvedge/prune.log`. Default
      `retention_days_events` is *infinity* — users must opt in to
      ever deleting events.
- [ ] **Event-size bounds at log time** — `diff_bytes` and
      `reasoning_bytes` from config. Over-the-limit values truncated
      with `…[truncated 12KB]` marker; truncation surfaced as a
      validator warning at write time so agents can re-call with
      concise content. `selvedge stats` learns to count truncated
      events. Spill-to-blob alternative considered and rejected
      (would complicate the flat-file-the-user-owns invariant).
- [ ] **Doctor — `oversized-tables` warning + per-setting precedence
      surfacing.** Warns when DB exceeds `db_size_warn_mb`; doctor's
      config-precedence output shows the source of each effective
      setting (the same shape as the existing DB-path precedence).
- [ ] **`redaction_patterns` in config.toml + warn-never-reject
      secret-shape check.** The cross-cutting risk register
      ("Reasoning text is stored verbatim…") names v0.3.10 as this
      mitigation's durable endpoint. A small conservative default
      set of secret-shaped patterns (key-like strings, bearer/token
      shapes), extendable via `redaction_patterns` in config.toml,
      checked at `log_change` write time into the existing
      `warnings` list — warn, never reject, same posture as the
      reasoning-quality validator — plus a `doctor` row that scans
      stored reasoning/diffs and reports hits. No new dependency,
      no new result type.
- [ ] **Session-start delivery hook.** New hook entry point
      (following the existing hooks CLI convention from
      `selvedge/hooks/`) that emits a compact, deterministic digest
      when a session begins, via the harness's context-injection
      output: decisions due for revisit, currently-reverted
      entities with prior attempts, most recent changesets.
      **Quiet by default** — emits nothing when there is nothing to
      say, hard size cap (config.toml key), templated output only.
      Registered in the plugin's hook config and offered by
      `selvedge setup`. This is the injection channel that needs no
      veto — the counterpart to the PreToolUse gate, and the direct
      answer to the measured pull-tool-goes-unused failure mode.
- [ ] **Pre-compact flush hook.** Fires before the harness compacts
      context — the moment session reasoning is destroyed — and
      reminds the agent to `log_change` decisions made this session
      that aren't yet in the store (referencing the session's
      touched-but-unlogged watched entities where the hook session
      state can supply them). **Advisory only — never blocks
      compaction.** The hook API allows a veto; Selvedge doesn't
      use it (false-block discipline). Verify the exact output
      fields against the current Claude Code hooks docs at
      implementation time — the hook surface moves faster than its
      docs.
- [ ] **`selvedge export --format markdown`** — human-readable,
      deterministically-ordered digest of the store (decisions
      grouped by entity, reverted/rejected paths surfaced first,
      stable heading anchors), designed to be committed next to
      `.selvedge/` so captured intent is reviewable in any diff
      viewer. The direct answer to the ".selvedge is a binary,
      non-reviewable artifact" critique. Templated, zero-LLM, no
      new MCP tool.
- [ ] **One canonical description, everywhere, enforced.** The repo
      carries four different one-liners and none is canonical:
      `pyproject.toml` (old "Change tracking for AI-era codebases"
      line — and its `description` becomes the PyPI summary, which
      downstream directory cards echo verbatim), `server.json`,
      `manifest.json` / `.claude-plugin/plugin.json` (long variant
      — `manifest.json`'s copy still embeds "New in v0.3.9.2"),
      and `npm/package.json` (a fourth variant that leads with the
      blame metaphor and "captured live" — the two framings
      `docs/positioning.md` explicitly demotes);
      `.claude-plugin/marketplace.json` uses the old line in both
      fields. Fix at the root: derive the
      canonical short line from `docs/positioning.md` approved
      phrasing, carrying the terms searchers actually use (decision
      provenance, blame, rejected approaches, audit trail, the
      "why"), and set it identically in `pyproject.toml`,
      `server.json`, `.claude-plugin/plugin.json`,
      `.claude-plugin/marketplace.json`, and `npm/package.json`.
      The `manifest.json` long variant may elaborate but must
      contain the canonical line and no release-specific "New in
      vX" text. **Enforced like version sync**: a description-sync
      test beside `test_version_sync_across_manifests`, plus an
      assertion that no manifest description embeds "New in v".
      Same discipline for the README CI snippet: the
      `uses: masondelan/selvedge@vX.Y.Z` action pin joins the
      version-bump surfaces with a hygiene test grepping it
      against the current version — it sat at v0.3.9 through
      three point releases, stale and (post-mcp-2.0)
      non-installable.
- [ ] **Registry latest-pointer fix rides the version number.**
      The official registry's latest-resolution is semver-shaped
      and can't rank four-segment PEP 440 releases above `0.3.9`,
      so `?version=latest` serves 0.3.9 — the one release that
      dies at import (unbounded `mcp>=1.0.0` resolves mcp 2.0.0,
      which removed `mcp.server.fastmcp`). The most authoritative
      directory is routing every "latest" resolver around the fix
      that 0.3.9.3 exists to deliver. Publishing three-segment
      0.3.10 is the durable correction. Post-publish check is
      mandatory: confirm the registry marks 0.3.10 `isLatest`;
      if it doesn't, file upstream with the version list as the
      repro.
- [ ] **Positioning rollout (release-blocker, v0.3.7 pattern).**
      `docs/positioning.md` (2026-07-26) is the source of truth:
      commit it; reorder the README hero + "How Selvedge compares"
      (rejected paths lead; append-only testimony the wedge;
      determinism table stakes in the local-first tier — see
      positioning.md's 2026-08-06 OpenLore update; liveness
      demoted); correct the Git AI mechanism row (agent-invoked
      checkpoint → Git notes, not hooks); disambiguate the two
      AgentDiffs by owner/URL; add the Origin / BlamePrompt URLs
      the compare page references; state the posture line —
      *local-first by default, team-server by choice, zero-LLM
      always* — in the README and this doc's non-goals. Site PR
      follows as the propagation step.
- [ ] **Tests** — `test_config_precedence.py` (~8),
      `test_prune.py::test_cron_footgun_yes_without_destructive_env_errors`
      and the events-prune suite (~10),
      `test_event_size_bounds.py` (~6), redaction warn-path (~5),
      `test_hooks_sessionstart.py` / `test_hooks_precompact.py`
      (~12: quiet-when-empty, size cap, lazy-import latency budget,
      advisory-not-veto), `test_export_markdown.py` determinism +
      anchor stability (~6). Soft budget: **≤45 new tests** — an
      overrun against the standard ≤25, called out per the budget
      discipline because two themes share the release.

#### Risks acknowledged & mitigations

- **Destructive actions on the events table**: defended with
  confirmation prompt + `SELVEDGE_DESTRUCTIVE=1` env var +
  `prune.log` audit trail. Cron-footgun test
  (`test_cron_footgun_yes_without_destructive_env_errors`) named
  explicitly so a future test-suite cleanup can't quietly retire it.
- **Config precedence drift**: `test_config_precedence.py` asserts
  each step of the chart wins where it should, plus the special-
  case `SELVEDGE_DB` exception (config cannot override the
  environment for DB-path resolution). Every later phase that adds
  a config.toml setting extends this test, not adds a one-off check.
- **3.10 compatibility**: `tomli` declared explicitly in
  `pyproject.toml` (3.10-only conditional dependency). Preserves
  the "no external dependencies beyond declared ones" rule —
  declared, therefore fine.
- **Truncation silently losing high-stakes reasoning**: surfaced as
  validator warning at write time; `selvedge stats` counts
  truncated events so the pattern is visible.
- **Injection noise**: "Why Git Is the Memory Solution" (arXiv
  2607.14390) measures ungated episode injection degrading good
  answers. The session-start digest is relevance-gated (due /
  reverted / recent only), size-capped, and silent when empty —
  delivery inherits the same precision-over-recall posture as the
  gate.
- **Hook latency compounding**: two new hooks must not reintroduce
  the import tax issue #20 removes. Both follow the lazy-import
  discipline (heavy imports below the nothing-to-do early return),
  each with a latency assertion in its test suite.
- **Pre-compact veto misuse**: the hook API can block compaction;
  Selvedge never does. Advisory-only is asserted in tests.
- **Two-theme rollback blast radius**: the acknowledged cost of the
  combine — mitigated by the config half and the delivery half
  landing as separate atomic commit series, so either can be
  reverted without dragging the other.
- **Redaction false positives**: warn-never-reject, and the default
  pattern set ships conservative. A missed secret shape costs a
  warning that didn't fire; a false warning on every write teaches
  agents to ignore the warnings list.

> **Historical sequencing, superseded October 1, 2026.** The August plan
> placed cross-repo work before cross-harness delivery and evaluation. Actual
> v0.3.12–v0.3.16 releases prioritized setup, correctness, native adapters,
> synthetic pilots and review context. The current-status section records the
> delivered scope; open design work below no longer reserves point releases.

### Phase 2.17 — Active memory v2 / semantic (v0.3.11)
> The pattern-based half of active memory. The `expires_when` column
> was added in v0.3.8's schema migration v3 but went unused; this
> release lights up the evaluator. Plus new `reject`/`revert`
> change_types and the `prior_attempts` outcome-classifier upgrade
> that consumes them. No new migration. Theme: *abandoned
> alternatives are first-class events.*
>
> External convergence (2026-08-06): OpenLore ships
> `verify_claim(decision-current)` — decision-currency checking,
> independently arrived at. Validates this phase's bet. Selvedge's
> evaluator stays log-derived (entity events, not parsed code), per
> the non-goals.
>
> Folded in from the v0.3.10 release-thread feedback (dev.to,
> 2026-08), value-gated per the discipline above: the
> PreCompact/digest invariants and the seeded regression fixture
> (Zira), the capture-time `stale_when` nudge (Skillselion), and
> the digest selection-order contract (Rulestack). The public
> replies on that thread commit the first two clusters to this
> release. The thread's fourth idea, a PR-review importer
> (Nyx533), is parked in the Future work appendix with
> promote-when conditions — coverage argument accepted, current
> build shape refused on the zero-network and determinism lines.

- [x] **`expires_when` evaluation in `stale_decisions`** — column
      exists since v0.3.8; v0.3.11 ships the evaluator. **Closed
      grammar in v1** (NOT free-form): `library:NAME>=VERSION`
      (revisit when a named dependency hits a version),
      `entity:PATH:changes` (revisit when a named entity next
      changes), `date:ISO` (revisit on a specific date),
      `manual:LABEL` (opaque label for human review). Values that
      don't match the grammar are rejected at write time. Grammar
      lives in `selvedge.expires_when.PATTERNS` and grows
      deliberately, versioned in this doc. Patterns chosen because
      they can be evaluated from local state only — no network, no
      LLM.
- [x] **New `change_type` values: `reject` and `revert`** — added
      to the `ChangeType` enum. *(Update: `revert` shipped early in
      v0.3.9.1 — the git-history importer needed it; see CHANGELOG.
      `reject` remains this phase's item, alongside `supersede`
      which also landed in v0.3.9.1.)* `reject` records "we
      considered this and decided against it" without writing the
      change; `revert` records "we tried this and rolled it back,"
      distinct from a regular `remove`. No new MCP tool — logged via
      existing `log_change`. **Adoption defended on three surfaces:**
      `log_change` docstring gains a worked example for the
      rejection use case; `selvedge.prompt.PROMPT_BLOCK` gains a
      sentence telling agents to log rejections (the load-bearing
      surface — prompt block reaches the agent every session);
      reasoning-quality validator gets a `reject`-specific rule
      that encourages reasoning to name *what was rejected* and
      *what was chosen instead*.
- [x] **`prior_attempts` outcome-classifier upgrade** — proximity
      heuristic from v0.3.7 becomes a tiebreaker; explicit
      `reject`/`revert` events become the high-confidence tier
      directly. No API change for callers; existing
      `confidence: proximity_high` results now sometimes come back
      as `confidence: exact` instead.
- [x] **`tests/test_prompt.py` update** — `PROMPT_BLOCK` change for
      `reject`/`revert` adoption ships in this PR. The sentinel-
      bracketed `--install` path must continue to work idempotently
      across the new content.
- [x] **PreCompact invariants** *(release-thread feedback: Zira;
      serves **Robust** — the handoff between sessions is exactly
      the "trusting captured intent six months later" surface)* —
      two contracts the current behavior implies but nothing
      asserts. (a) Repeat-fire stability: two consecutive
      compactions with no store change emit byte-identical
      reminders, and the reminder goes quiet for an entity once its
      `log_change` lands (the reminder is already re-derived from
      store state per fire; the test turns that from an
      implementation detail into a contract). (b) The reminder
      distinguishes "edited entity with no log" from "log exists
      but was truncated" — the v0.3.10 size-bound markers
      (`…[truncated NNKB]`) make the truncated case detectable, so
      name it instead of lumping it with the unlogged case. Zero
      new surface: tests plus one reminder line.
- [x] **SessionStart digest regression fixture** *(release-thread
      feedback: Zira; serves **Robust** — failure modes observable,
      determinism asserted rather than assumed)* — seed a store
      with a reverted decision, render the digest, and assert: the
      dead path is named, the byte cap holds on a line boundary,
      and a supersede landing between seed and render yields a
      digest that names exactly one effective verdict (the
      digest-boundary race, made deterministic as a fixture). This
      is the mechanical half of the three-arm comparison from the
      thread; the model-behavior half (does injection measurably
      change the agent's path) is deliberately deferred to Phase
      2.24's delivery-mode arms, where it gets a control — model
      behavior does not belong in this suite.
- [x] **`stale_when` capture nudge** *(release-thread feedback:
      Skillselion — "the reason a decision was made is also the
      condition under which it should die"; serves **Robust** — a
      rejection stored without its invalidating condition is data
      that silently rots — and **Easy to use** — guidance lands at
      capture time inside the existing flow, no new tool, no new
      flag)* — when a `revert` or `reject` event is logged with no
      `stale_when` and no `expires_when`, the reasoning-quality
      validator suggests recording the invalidating condition.
      Warns, never rejects — same posture as the secret-shape
      warnings. Rides the same three adoption surfaces this phase
      already touches (docstring, PROMPT_BLOCK, validator). Digest
      rows whose `stale_when` matched present as *re-examine*
      rather than a bare *reverted* — presentation only; the
      verdict itself never mutates, append-only stays append-only,
      a human (or agent) still closes the loop with `supersede`.
- [x] **Digest selection order as documented contract** *(release-
      thread feedback: Rulestack; serves **Robust** — predictable,
      observable behavior under growth)* — the digest is bounded by
      construction (5/section + `digest_max_bytes`), so store
      growth changes *which* five, not *how many*. Today the order
      is most-overdue-first + recency; v0.3.11 documents that order
      in the hook docstring and pins it with a test, so "why did
      this decision surface and not that one" has a stable answer.
      The speculative half — a deterministic ranking cut over the
      active-use signals `get_stale_decisions` already computes —
      is *not* a ship item here: Phase 2.24's delivery-mode arms
      measure whether ranking moves failure-repeat rate at all
      before any ranking design is entertained. No semantic or
      prompt-conditioned ranking while the measurement is absent.
- [x] **Tests** — `test_expires_when_grammar.py` covering each
      recognized pattern + a rejection case per malformed shape
      (~8), `test_active_memory.py` extension for `reject`/`revert`
      round-trip + classifier upgrade (~10), `test_prompt.py`
      update (~3), `test_public_api.py` extension for new enum
      values (~2), `test_hooks_precompact.py` repeat-fire +
      truncation-distinction (~6), `test_hooks_sessionstart.py`
      seeded fixture + supersede-boundary (~5), validator nudge
      (~3). Soft budget: ≤40 new tests (raised from ≤25 to absorb
      the release-thread cluster).

> **Pulled forward into this phase (noted 2026-08-29).** The
> tamper-evidence hash chain — design (d) of
> `docs/design/tamper-evidence-proposal.md`: a SHA-256 chain over
> an asymmetric 17-field cut of the events columns (everything
> except late-bound `git_commit`), stored in a sidecar
> `event_chain` table with `amend`/`tombstone` boundary records for
> the two legitimate mutators — ships in **v0.3.11** rather than
> waiting for 2.18's verifiable-claims theme, where its
> `test_append_only.py` sibling still lives, or for an unscheduled
> slot. With it come two new `selvedge verify` checks
> (`chain_intact`, must-fail; `chain_coverage`, warn-only) and the
> SEP-3004 §2.7-shaped attestation manifest. The chain brings ~33
> tests of its own (`tests/test_tamper_evidence.py` — the review
> pass added threading-attack, transactional-coupling, and
> mixed-prune cases on top of the §10 plan's ~25), on top of a
> phase already at its raised ceiling — so v0.3.11 **overruns the
> ≤40 soft budget deliberately**, and the release notes call the
> overrun out, per the budget discipline in `CLAUDE.md` and the
> risk register below.

#### Risks acknowledged & mitigations

- **`expires_when` syntax fragmentation**: defended with the closed
  grammar in `PATTERNS`. Non-matching values rejected at write time.
  Grammar grows deliberately.
- **`reject`/`revert` under-call**: defended on three surfaces
  (docstring, PROMPT_BLOCK, validator). Prompt block is the
  load-bearing one because it reaches the agent every session.
- **Classifier upgrade silently changes existing query results**:
  v0.3.11 release notes call this out explicitly. Callers that
  filtered on `confidence: proximity_high` should also accept
  `confidence: exact`.

### Phase 2.18 — Competitive interop + verifiable claims (partly delivered; remaining work unassigned)
> Items sharing a theme: making Selvedge's positioning claims
> observable, verifiable, and interoperable. Git Notes reader makes
> Selvedge a complement to Git AI's "open standard" framing rather
> than a substitute. Verifiable-no-network test backs the
> "your data stays on your machine" claim with CI. `ci-check` reporter
> ships the metrics surface that a later release's enforcement mode
> will gate on. And the **git-import provenance + trust tiers** cluster
> (below) makes the v0.3.9.1 git-import slice audit-grade — a slice you
> can re-derive from the repo and diff against the store is a verifiable
> claim, which is exactly this phase's theme. Theme: *the positioning we
> already claim, now machine-checkable.*
>
> The git-import cluster has no release assignment. Most of it needs no schema
> migration (the `agent="git-import"` marker already distinguishes the
> re-derivable slice retroactively; a dedicated `provenance` field is the
> only schema-touching item and is optional).

- [ ] **Git Notes one-way reader — `selvedge import --format
      git-notes`.** Competition response: Git AI pitches Git Notes
      as "the open standard for tracking AI authorship in Git"; if
      that framing gets endorsed by Cursor / Anthropic / GitHub,
      Selvedge needs to be a *complement* to it, not a substitute.
      Planned reader targets `refs/notes/ai`, the namespace specified by
      [Git AI Standard v3.0.0](https://github.com/git-ai-project/git-ai/blob/main/specs/git_ai_standard_v3.0.0.md),
      and maps line-range authorship into per-file `ChangeEvent`
      rows with `agent` populated from the note. Line ranges stored
      in `metadata` under `source_format: "git-notes"`. **Read-only
      on purpose** — export deferred to avoid entangling release
      pacing with Git AI's format evolution. Proposed implementation in
      `selvedge/importers.py::parse_git_notes`.
- [ ] **Verifiable-no-network test** — `tests/test_no_network.py`
      imports every Selvedge entry-point module and asserts
      `socket.socket` / `urllib.request` are never called during
      normal operation, with a fixture that monkeypatches the
      socket factory to raise. **Scoped to Selvedge code paths
      only** — the `mcp` dependency's import-time socket
      initialization is mocked out so the test doesn't false-fail
      on dependencies. Pairs with a doctor line: "Network calls:
      none expected (verified by `test_no_network.py`)."
- [ ] **`selvedge ci-check` — reporter mode only.** Runs in CI on
      PR branches, computes reasoning quality / coverage ratio /
      changeset coverage against thresholds in `config.toml`.
      The proposed reporter **exits 0 on threshold violations**, prints metrics, posts a PR comment
      if configured. A `--enforce` flag opts in to gating. Default
      enforcement remains deferred (no version commitment) until
      telemetry shows what natural reasoning-quality distributions
      look like — Goodhart-trap defense.
- [x] **Context-cost drift guard.** `scripts/schema_tax.py --max 4600`
      runs in CI. The v0.3.16 release measured 4,504 tokens for eight MCP tools;
      [coding-agent guidance](coding-agents.md) explains the measurement and
      CLI alternative. Remeasure rather than carrying forward the old
      2.6–3.4k estimate. This gate is separate from the proposed no-network
      and append-only code-path tests in this phase.
- [ ] **`dev.selvedge` namespace as a stable contract; upstream
      dead, exporter kept frozen.** The v0.3.9 Agent Trace exporter
      already emits reasoning + entity provenance under
      `metadata["dev.selvedge"]`. Document that namespace as a
      versioned public contract in `docs/agent-trace-interop.md`
      (field-by-field, semver'd) — that part stands regardless,
      for consumers of our own exports. Upstream is now **gone**, not
      merely parked: `github.com/cursor/agent-trace` returns HTTP 404
      as of 2026-08-10 (deletion or made-private, not a rename; the
      steward, Cursor/Anysphere, is mid-acquisition by SpaceX). The
      spec + schema survive frozen at agent-trace.dev; the launch
      coalition has scattered (git-ai left for its own Git AI Standard
      v3.0.0). **Decision 2026-08-11 (keep + demote):** keep the
      shipped exporter/importer frozen — dependency-free, offline, its
      output stays valid — but stop marketing it as a live multi-vendor
      standard; it is now just a portable, documented export format. No
      wake condition remains; if an attribution standard reconsolidates
      later it will be a different wire format, so retention is
      optionality, not a hedge on this one. Removal was considered and
      rejected: it would break a shipped CLI surface for ~zero runtime
      saving. See `docs/agent-trace-interop.md` § Resilience and
      `docs/outreach/agent-trace-listing.md`.
- [ ] **`test_append_only.py` — the retention claim,
      machine-checkable.** Asserts no code path deletes `reject` /
      `revert` / superseded events except the destructive-gated
      prune (confirmation prompt + `SELVEDGE_DESTRUCTIVE=1`, from
      v0.3.10). Added 2026-08-06: the moment append-only retention
      became the category differentiator (the deterministic
      newcomer purges rejected decisions after sync — verified at
      source) is the moment it needs a test. Same theme as the
      no-network test: the positioning claim, backed by CI.
      *(Update 2026-08-29: this item's tamper-evidence sibling
      landed early — v0.3.11 ships the hash chain from
      `docs/design/tamper-evidence-proposal.md` design (d), with
      `chain_intact`/`chain_coverage` verify checks and
      `tests/test_tamper_evidence.py`; see the pulled-forward note
      under Phase 2.17. So the silent-deletion half of the
      retention claim is already machine-checkable: a bare
      `sqlite3` deletion of a chained row now fails verify. This
      item's remaining scope is the code-path assertion — no
      Selvedge path deletes `reject`/`revert`/superseded events
      except the destructive-gated prune.)*

##### Git-import provenance + trust tiers
> Follow-up to the v0.3.9.1 git-import feature, from design feedback on the
> launch post. The through-line: a record's *provenance* decides how much
> authority it can carry. A git-seeded record is **re-derivable** — anyone
> can re-run the importer against the repo and diff its output against the
> store, so drift or tampering is checkable by anyone. A live-captured
> record is **testimony** — nothing regenerates it after the fact. That is
> two trust tiers inside one store, and it makes the git slice stronger than
> the Agent Trace import (a trace is authored by the same actor whose future
> proposals you're checking; revert commits come from whoever shipped the
> fix, long before the current session).

- [ ] **Provenance as a queryable trust tier.** Formalize the marker that
      separates the re-derivable (git-seeded) slice from live-captured
      testimony — either promote `agent="git-import"` to a documented,
      indexed contract or add a dedicated `provenance` field (the only
      schema-touching option; migration if taken). Enforcement hook and
      `ci-check --enforce` can then **hard-block on the re-derivable slice
      and treat testimony as advisory**, two trust levels from one query
      surface. Agent Trace imports inherit the weaker (testimony) tier.
- [ ] **Importer as a pure function of repo state — re-derivability check.**
      `selvedge import --from-git --verify` emits the importer's *complete*
      derivation for the repo (not just the unseeded delta the current
      `--dry-run` shows) so it can be diffed against the stored git slice;
      a non-empty diff is drift or tampering. Records stay keyed on the
      revert sha; upsert-or-skip so a moving repo converges rather than
      duplicates. Never touches live-captured records.
- [ ] **Entity-level identity across file boundaries.** Today only SQL DDL
      drops seed entity-level records (`users.card_token`); every other diff
      shape falls back to file paths, so a reverted column resurfacing in a
      *different* file (migration vs model vs serializer) is missed. Extract
      identifiers from any revert diff with enclosing-scope context
      (class → table, so an ORM `card_token = Column(...)` becomes
      `users.card_token`, not a bare, ambiguous `card_token`) and index on
      those — widening the match without giving up determinism. This is the
      boundary called out in `selvedge import --from-git` help and
      `gitimport.py`'s "Honest limits".

      **Deeper alternative — key on reason, not name (v0.4.0 design question,
      not this cluster).** Prior art: cowork-os
      (github.com/yempik-ai/cowork-os) keys its markdown decision records on
      the *reason*, not the entity, so a `card_token → payment_token` rename
      never breaks the match. Selvedge keys on `entity_path` because
      blame/diff/prior_attempts pivot on it — but v0.3.9.1 already ships two
      overlays that attack the same rename problem: the dual-event rename
      pattern (`rename_from` links old→new) and `prior_attempts --fuzzy`
      (semantic match on the reasoning text — the entity-keyed store's answer
      to reason-keying, as an overlay rather than a foundation). Whether the
      *primary* key should move toward the reason is a v0.4.0 conversation,
      not a point-release change; captured here so the convergence isn't lost.
- [ ] **Capture-layer miss-rate.** With live capture running alongside git
      import, every explicit revert lands in both slices; diffing them
      yields a *measured* miss-rate for the live-capture layer — the one
      layer that can't be re-derived and most wants a number. Surface it in
      `selvedge stats` / `ci-check`.
- [ ] **Tests** — `test_importers.py` Git Notes parser extensions
      (~10), `test_no_network.py` (~3), `test_ci_check.py`
      specifically asserting exit 0 under threshold violation
      without `--enforce` and non-zero with it (~6), plus the
      git-import trust-tier suite: provenance query + tier gating,
      `--verify` full-derivation diff (drift detection), cross-file
      entity extraction with class-context, miss-rate diff (~15).
      Soft budget: ≤35 new tests (raised from the interop items'
      ≤20 to absorb the git-import cluster).

      *(A PR-review importer — the "review threads are the unmined
      half" idea from the v0.3.10 release thread — was considered
      for this cluster and parked in the Future work appendix: as
      currently conceivable it strains two core lines at once, the
      zero-network core and deterministic precision-over-recall.
      The appendix entry carries the promote-when conditions so the
      idea isn't lost.)*

#### Risks acknowledged & mitigations

- **Git Notes format drift**: parser emits `_unparseable` warnings
  rather than crashes. Doctor surfaces the count. Selvedge does
  NOT pin upstream version-for-version.
- **No-network test false positives**: scoped to Selvedge code
  paths; `mcp` dependency's import-time networking mocked.
- **`ci-check` Goodhart trap**: reporter-only by default; gating
  opt-in via `--enforce`. Default enforcement deferred until we
  have telemetry on natural distributions.
- **Cross-file entity extraction lowering precision** (git-import
  cluster): a bare column name with no table context is ambiguous
  and would gate the hook on innocent entities. Defended by
  requiring enclosing-scope context (class → table) before seeding
  an entity-level record; a diff shape that can't be resolved to a
  qualified entity stays file-level, same precision-over-recall
  posture as the v0.3.9.1 importer.
- **Trust-tier inversion risk** (git-import cluster): re-derivable ≠
  precise. The git slice is a *heuristic* parse, so "hard-block"
  authority rests on verifiability, not accuracy — the `--verify`
  diff is what backs the hard tier, and any tier gating ships behind
  `ci-check --enforce` (opt-in), never as a silent default.

### Phase 2.19 — Cross-repo CLI (proposed; no release assigned)
> First half of cross-repo personal-OSS memory. CLI surface ships
> first; the MCP-parameter half waits for adoption evidence once CLI usage tells
> us if agents would even use it. Read-only union over N local
> `.selvedge/` directories; writes still scope to the current
> project. Theme: *your portfolio is one queryable surface, opted
> in deliberately.*

- [ ] **Link registry — `links.toml`** — listing other `.selvedge/`
      directories the user owns. Resolution order mirrors DB-path
      precedence: `SELVEDGE_LINKS` env var > project-local
      `.selvedge/links.toml` > `~/.selvedge/links.toml`.
      **Per-project allowlist**: `links.toml` includes an
      `[allowlist]` section listing projects permitted to read this
      project via `--all-projects`. Default for a fresh project is
      empty — `--all-projects` from other projects skips this DB
      entirely. Users explicitly opt projects into being read.
      Enforcement layer, not documentation.
- [ ] **`selvedge link` / `unlink` / `linked` CLI commands** —
      manage the registry without hand-editing TOML. `selvedge link
      ~/projects/other-repo` validates the path, walks up looking
      for `.selvedge/`, refuses to add broken or schema-mismatched
      DBs. `selvedge linked` lists with health status (reachable /
      missing / version-skew / allowlist-status). Every `link` and
      `unlink` writes an audit entry to `.selvedge/links.audit.log`.
- [ ] **`--all-projects` flag on read CLI commands** — `selvedge
      history`, `search`, `diff`, `blame`, `stale` accept
      `--all-projects` to union across linked DBs (filtered by
      allowlist). Default behavior unchanged. Output gains a
      `project` column so users can tell which repo a result came
      from. **First-time consent prompt** the first time
      `--all-projects` runs in a given project — requires `--yes`
      or interactive confirmation before unioning.
- [ ] **`LinkedReadStorage` (read-only invariant)** — wraps N
      read-only `SelvedgeStorage` handles and refuses any write
      call. Architectural detail worth surfacing so future
      contributors don't bolt cross-repo writes on by accident.
- [ ] **Doctor — `linked projects` row** — each entry in
      `links.toml` reachable, schema version compatible, allowlist
      relationship consistent in both directions. Schema skew
      surfaces as WARN, not FAIL (the union still works).
- [ ] **Tests** — `test_linked_projects.py` covering link-file
      resolution order, broken-link skip behavior, schema-skew
      detection, union ordering, read-only invariant, allowlist
      enforcement (~22), `test_doctor.py` extension for the
      linked-projects row (~4). Soft budget: ≤30 new tests.

#### Risks acknowledged & mitigations

- **`--all-projects` privacy bleed**: defended at the *enforcement*
  layer with the per-project allowlist in `links.toml`. Docs alone
  aren't enough when agents learn flags. First-time consent prompt
  in the CLI is an additional speed-bump.
- **Implicit privilege escalation on linking**:
  `links.audit.log` audit trail + doctor surfacing recent links.
- **Schema skew across linked DBs**: surfaced as WARN by doctor;
  union still works. Per-DB scan summary on every query (the
  `_scan_summary` field) is proposed in Phase 2.20 alongside the MCP
  parameter work.

### Phase 2.20 — Cross-repo MCP + write disambiguation (proposed; no release assigned)
> Second half of cross-repo personal-OSS memory. Lights up the
> `all_projects: bool = False` parameter across MCP read tools, adds
> the `project` field to `LogChangeResult` so cross-repo writes are
> never ambiguous, and ships the `_scan_summary` response field that
> makes filter-coverage gaps visible. Ships only if Phase 2.19's CLI
> cross-repo gets adopted — otherwise the MCP parameter is overhead
> for no demonstrated demand. Theme: *agents get the same cross-repo
> view as the CLI, with write resolution made visible.*

- [ ] **`all_projects: bool = False` parameter on read MCP tools** —
      same opt-in shape on `diff`, `history`, `search`,
      `prior_attempts`, `stale_decisions`. `log_change` and
      `changeset` are unchanged (writes always scope to the current
      project; changesets are per-project by definition). Allowlist
      enforced the same as in the CLI path.
- [ ] **`LogChangeResult.project` field** — when an agent runs
      `log_change` while ambient context is cross-repo, the response
      surfaces the project name that absorbed the write. Current
      project always wins for writes; this just makes the
      resolution visible.
- [ ] **`_scan_summary` field on `--all-projects` responses** —
      lists each linked project, schema version, allowlist status,
      row-count contribution, and whether NULL fields in older
      entries caused filter coverage gaps for `revisit_after` /
      `expires_when` / `changeset_id`. Closes the silent-miss
      failure mode where a filter on a field that didn't exist in
      older schemas drops entries with no indication.
- [ ] **Doctor — schema-skew + allowlist-symmetry check** for linked
      DBs (lands here rather than Phase 2.19 because the MCP-side
      complications mean this needs to be tested at both surfaces).
- [ ] **Read-union performance test** —
      `tests/test_linked_projects_perf.py` runs common queries
      (`history --since 7d`, `search`, `blame`) against N=2, 5, 10,
      20 linked DBs and asserts response-time bounds. If N=20 is
      consistently slow, surface a doctor INFO line recommending a
      lower max.
- [ ] **Tests** — `test_server.py` extensions for the MCP
      parameter (~10), `test_log_change_result.py` extension for
      the new field (~3), `test_linked_projects_perf.py` (~8),
      `test_public_api.py` update (~2). Soft budget: ≤25 new tests.

#### Risks acknowledged & mitigations

- **MCP parameter overhead for unproven demand**: deferred from
  Phase 2.19 specifically so we observe whether CLI cross-repo gets
  adopted. If the CLI ships and no one uses `--all-projects` after
  a release cycle, reconsider the MCP work; a standalone
  `LogChangeResult.project` field may still be useful.
- **Filter coverage silently missing old entries**:
  `_scan_summary` makes the gap explicit per linked DB.
- **Read-union performance scaling**: `test_linked_projects_perf.py`
  regression test; doctor-surfaced N-recommendation if perf
  degrades.

### Phase 2.21 — Salvage when needed (conditional; no release assigned)
> Originally scoped as part of v0.3.5; deferred here because corruption
> is the rarest failure mode in the install base and `selvedge backup`
> (v0.3.5) plus `selvedge verify` (v0.3.5) provide the existing recovery
> path. Salvage **ships only if** reports from the install base
> shows real corruption incidents that backup-restoration alone
> doesn't address. Otherwise the bullet stays open. Theme:
> *salvage, when telemetry shows we need it.*

- [ ] **`selvedge repair` command** — wraps SQLite's `.recover` to
      dump events from a corrupted DB into a salvage file; a
      `--from-recover` mode re-imports the dump into a fresh DB.
      Default dry-run; `--apply` actually writes. **Repair is
      salvage, not restoration** — `.recover` is probabilistic and
      may drop rows. With `--apply`, refuses to run if no
      `selvedge backup` has been taken in the last 7 days unless
      `--no-backup-required` is also passed. **Shell-out
      dependency on the `sqlite3` CLI binary** declared in
      `pyproject.toml` and surfaced by `selvedge doctor` if missing.
- [ ] **Doctor — `last_backup` escalation** — WARN >7 days, FAIL
      when no backups exist and events table >10k rows (the v0.3.5
      check stays informational; the failure escalation only
      matters when repair is shippable).
- [ ] **Tests** — `test_repair.py` covering dry-run vs. apply,
      backup-required gate, missing-sqlite3 binary handling (~12),
      `test_doctor.py` extension for the escalation (~3). Soft
      budget: ≤15 new tests.

#### Risks acknowledged & mitigations

- **Probabilistic salvage as restoration**: defended with the
  7-day backup gate, `--apply` requirement, and explicit "salvage
  not restoration" framing in help text.
- **`sqlite3` CLI not on PATH**: declared dependency + doctor
  surfacing missing-binary case + clear error message.
- **Shipping repair without demand**: explicitly conditional on
  telemetry. If install-base corruption incidents stay near zero,
  this phase stays open and the engineering effort goes elsewhere.



### Phase 2.22 — Developer ergonomics (partly delivered; remaining work unassigned)
> The CLI surface that moves Selvedge into the developer's existing
> review and reporting workflow. The original plan treated these as supporting
> surfaces; Phase 2.26 now makes useful GitHub change review the first workflow
> to improve. That does not require every command proposed here.
> **Deferred from v0.3.9 (Phase 2.15)** when the Agent
> Trace exporter was pulled forward from Phase 3.2. The remaining commands
> have no release assignment; a future tool-consolidation review will decide
> whether `digest` / `audit`
> become pure CLI views of `summary`. Theme: *make captured intent
> visible in the developer's existing review loop.*

**Delivered in v0.3.16:** read-only `selvedge ledger`, the opt-in
`actions/review-context` Action and `doctor --agent` project hook diagnostics.
See [review context](review-context.md) and [agent hooks](agent-hooks.md).
The Action reports approved base history; it is not the proposed `pr-comment`
command. Doctor checks project configuration, executable availability and the
bypass setting; it does not verify client activation or implement the planned
upstream-version compatibility table. Reassess the remaining commands against
usage of these shipped surfaces before adding overlapping interfaces.

- [ ] **`selvedge audit` command** — PR-review-ready quality report
      for a given branch or commit range. Lists every entity touched
      in the range, flags missing/short reasoning, surfaces unstamped
      commits, renders a table grouped by changeset. `--format
      markdown` for PR-comment use.
- [ ] **`selvedge digest` CLI command** — terminal rendering of the
      `summary` helper's templated output. Default `--since 24h`,
      designed for cron / Slack / email jobs. Shares the
      digest/aggregate helper from v0.3.7's `summary` work.
- [ ] **`selvedge pr-comment --pr 123`** — formats `audit` output for
      `gh pr comment`. No GitHub API calls in core (keeps the dep
      footprint small). **Format versioned from day one**: every
      generated comment wrapped in
      `<!-- selvedge:pr-comment v1 -->` /
      `<!-- selvedge:pr-comment-end -->` sentinels so future format
      changes can ship without breaking downstream parsers. v1 schema
      documented in new `docs/pr-comment-format.md`.
- [ ] **Setup detection version contract** — `selvedge setup` and
      `selvedge doctor` learn a "supported agent versions" table
      that surfaces the agent-config locations the wizard knows
      about (Claude Code, Cursor, Copilot) plus the format version
      detected on the user's machine. When upstream changes a config
      path (already happened with Cursor between minor versions),
      doctor flags the mismatch as WARN with a remediation hint.
      Treats detection paths as a versioned contract.
- [ ] **Tests** — `test_cli.py` extensions for `audit`, `digest`,
      `pr-comment` (~18), `test_setup_version_contract.py` (~6).
      Soft budget: ≤30 new tests.

#### Risks acknowledged & mitigations

- **PR comment markdown calcification**: format versioned from v1
  with sentinel markers and a documented schema, so format
  evolution doesn't break parsers downstream.
- **Setup detection brittleness**: surfaced through the new
  doctor row, treating third-party config paths as a versioned
  contract.
- **`audit` / `digest` overlap with the v0.4.0 consolidation review**:
  their relationship to the existing `summary` library helper and any
  proposed MCP aggregate tool must be settled before adding overlapping
  surfaces. No aggregate MCP tool or reporting CLI is shipped today.

### Phase 2.23 — Capture coverage: cross-harness delivery (adapters shipped; validation ongoing)
> **Partly delivered in v0.3.15; diagnostics added in v0.3.16.** Native
> adapters now cover Codex, Cursor, VS Code Copilot Local, Gemini CLI and
> Windsurf/Cascade alongside the existing Claude Code integration. Client
> capabilities differ; configuration and protocol tests do not prove native
> activation. Theme: *same store, explicit coverage and observable delivery.*

- [x] **Adapter capability and activation guide** — [agent hooks](agent-hooks.md)
      documents each client's available lifecycle events, setup/trust steps,
      fail-open behavior and a disposable-project validation procedure.
- [x] **Native adapters and preserving setup merges** — v0.3.15 added five
      client protocols. Codex, Cursor, Copilot Local and Gemini support startup
      context and advisory compaction notifications; Windsurf supports edit
      and command checks only. Notifications are not model context injection.
- [x] **Protocol and configuration regression tests** — native payloads,
      subprocess output/exit contracts, SQLite decisions and preservation of
      unrelated or customized configuration are covered.
- [x] **Project diagnostics** — v0.3.16 `doctor --agent CLIENT` checks the
      six clients' project hook configuration, shell executable availability
      and bypass setting. Client activation remains unknown.
- [ ] **Broader native-client validation** — retain client/version receipts
      for actual startup, edit, lookup/retry and compaction behavior. The
      agent-hooks guide records one observed Codex edit-gate/lookup/retry
      path; startup/compaction and the other four new clients still need
      native end-to-end checks. Do not infer these from protocol tests.
- [ ] **AHP watcher — a spike, explicitly.** Evaluate what
      *deterministic* capture and delivery the AHP event stream
      supports: ordered tool/file events are low-tier provenance
      (the 2.18 trust-tier language applies — derived events, not
      testimony), and the protocol's channels may carry injection.
      Anything that degrades into inferring decisions from events
      is out — that's the LLM-shaped hole the non-goals forbid.
      Timeboxed; ends in a written promote-or-park verdict either
      way.
- [ ] **Follow-up tests** — add regression coverage for failures found in
      native-client validation. Existing protocol coverage is delivered;
      spike artifacts remain separate from the package suite.

#### Risks acknowledged & mitigations

- **AHP protocol churn**: DRAFT status with breaking changes
  expected — hence spike-classified, no ship commitment, verdict
  written down either way so the defer is visible.
- **Cursor config path drift**: third-party config paths treated as
  a versioned contract (the 2.22 mechanism), surfaced by doctor as
  WARN with a remediation hint.
- **Adapter sprawl**: the contract doc gates new adapters; a
  harness that can't meet the contract gets a documented partial
  integration, not a bespoke fork of the hook logic.

### Phase 2.24 — SelvedgeBench: failure-avoidance evaluation (pilots published; broader evaluation open)
> **Synthetic pilots are included through v0.3.17; the broader benchmark
> remains open.** They cover configuration choices and small authored function
> edits with seeded decisions, not real repository histories or capture quality.
> It establishes a reproducible starting point, not a first-of-kind or
> general superiority claim. Theme: *the claim, measured against controls.*

- [x] **In-repository harness** — `bench/decision_memory/`, outside runtime
      dependencies, with frozen schedules, fresh sessions, model/configuration
      receipts, observable tool traces and deterministic final-choice scoring.
- [x] **48-trial configuration pilot** — published September 25. Selvedge,
      decision-file and inline-fact conditions each scored 12/12; no-memory
      scored 8/12. No demonstrated advantage over those information baselines.
- [x] **24-trial matched injection pilot** — published October 1. Still-valid
      rejected choices repeated in 4/6 eligible no-memory trials and 0/6
      injected-record trials; stale/unrelated controls passed. Two eligible
      synthetic tasks, three repeats each; not token-matched, not native hooks.
- [x] **18-attempt coding method pilot** — published October 10 and included
      in v0.3.17. No memory, maintained Markdown and Selvedge-injected history
      each passed 6/6. Three authored function tasks, two draws per task and arm;
      no performance advantage or avoided no-memory failure was observed.
      Delivery was verified; autonomous capture and native hook delivery were not.
- [x] **Results and limits retained** — reports, every measured trial and
      separate technical-smoke history are linked from the
      [decision-memory pilot](../bench/decision_memory/README.md) and
      [coding-memory pilot](../bench/coding_memory/README.md).

- [ ] **Task substrate** — failed-attempt scenarios derived from
      real repository histories (revert-then-retry cycles; the 2.18
      git-import trust-tier work supplies exactly these,
      re-derivably) plus tasks in the style of the public
      code-agent benchmarks.
- [ ] **Metrics** — failure-repeat rate with memory, memory-ablated,
      and token-matched-context arms; write-path token and latency
      cost reported alongside every result, not in an appendix.
- [ ] **Delivery-mode ablation** *(v0.3.10 release-thread feedback:
      Zira; serves **Robust** in this phase's own register — "the
      claim, measured, against a control": the delivery claim is
      the release's headline and currently rests on two external
      papers)* — a second axis crossing the memory arms: the same
      seeded store delivered three ways — deterministic injection
      (SessionStart digest on), pull-only (MCP tools available, no
      injection), and no delivery. Per arm: failure-repeat rate,
      digest bytes added, false-positive digests (digest surfaced,
      task unrelated — the relevance-gating claim, measured), and
      time-to-first-tool-call. This is the in-repo replication of
      the "Delivery, Not Storage" result the release leans on, and
      the measurement that decides whether Phase 2.17's
      selection-order contract ever grows a ranking step. Lives in
      the bench harness; the zero-LLM core is untouched.
- [ ] **Entity-granularity ablation** — the same tasks run at
      file-level vs entity-level memory, so the granularity claim
      gets a number attached (in either direction).
- [ ] **Broader written result, whatever the outcome** — including a
      negative or mixed result. Audience: the SE-research cluster
      measuring agent-context decay and the agent-memory workshop
      venue that now exists for exactly this.
- [ ] **Tests** — harness-internal; core-package test delta near
      zero. Soft budget: ≤20.

#### Risks acknowledged & mitigations

- **Benchmarking your own product**: the memory-ablated and
  token-matched control arms are the defense, plus full published
  methodology and negative results shipping with the same
  prominence as positive ones.
- **Goodhart by construction**: the bench exists to measure, not to
  market; if the number is bad, the number publishes and the
  roadmap reacts — that is the point of running it before the
  claim leads anywhere.
- **Eval cost creep**: timeboxed passes, sample sizes stated up
  front, and no leaderboard ambitions — one rigorous result beats
  a maintained ranking.

### Phase 2.25 — Lightweight shared core

**Status: initial checks and standard implemented in this branch, unreleased;
remaining work has no release assigned.** Preserve a local core that the Python
library, CLI, MCP and review integrations can reuse. This serves all three product
values without requiring a new service or a wholesale rewrite.

- [x] **Standing standard and core isolation check.** The
      [engineering standard](engineering-standards.md#lightweight-and-powerful)
      records the usefulness-versus-cost question. A regression check exercises
      saving, reopening and retrieving a decision without third-party packages
      and with Python socket activity blocked. It protects that path, not every
      CLI or integration.
- [ ] **Measure the affected boundaries before changing them.** Record the
      environment, command and baseline for installation dependencies, startup,
      storage/retrieval and context/output size where a proposed change affects
      them. Use the [core audit](design/lightweight-core-audit.md) as a starting
      point. Local samples do not establish a performance advantage.
- [ ] **Keep decision behavior shared.** Reuse the existing storage, validation
      and presentation helpers. Where a second integration needs a common
      operation, define that boundary and verify event identity, rejection and
      supersession meaning, unknown states and limits across its callers.
      Transport, authentication and UI stay in adapters; do not make one adapter
      call another or duplicate decision semantics.
- [ ] **Assess optional packaging separately.** The current distribution
      requires MCP, Click and Rich even when a caller uses only the library.
      Compare the installation benefit and migration cost of making integration
      dependencies optional. Preserve existing install commands and entry points
      unless a reviewed compatibility plan says otherwise. This is an assessment,
      not a shipped smaller package or a commitment to split it.

Accept a core change when it improves a named workflow, the affected behavior
passes its existing and focused new checks, and the measured cost is justified.
Do not add a dependency or abstraction solely for a hypothetical future adapter.

### Phase 2.26 — GitHub change review first

**Status: quieter no-match reporting and compact context implemented for
v0.3.18, with a limited synthetic GitHub lifecycle validated. The broader
workflow remains planned.** Improve the existing ledger and Action
before adding overlapping commands. The goal is to help a reviewer understand
applicable recorded decisions with less reading and fewer interruptions.

- [x] **Quiet when there is no matching history.** A healthy no-match run does
      not create a new PR comment. It still records a job summary and updates
      an existing comment so old context cannot appear current. Integrity
      failures remain visible; missing history never means approval.
- [x] **Compact, useful context.** Put the recorded reason, constraint,
      rejected/reverted approach and explicit revision evidence ahead of routine
      metadata. Keep details available within a stated output budget and disclose
      omissions. Do not infer semantic conflict, correctness or capture
      completeness. An unevaluated expiry condition must remain labeled as such.
      *Implemented for v0.3.18; protocol tests and limited
      [synthetic GitHub receipts](review-context.md#native-validation) are recorded.*
      The comment lists decision evidence first within the `budget`
      input, links the base-commit store, points to the job summary with stable
      text (no per-run link, so unchanged re-runs make no write), and counts
      omissions by event limit and by budget, including how many events beyond
      the limit are decision evidence.
- [ ] **Preserve source and trust boundaries.** Keep publication-approved base
      history, exact base/head revisions, literal untrusted text and explicit
      unknown states. Do not execute PR-head code or silently include decisions
      authored only on the PR branch. Retain deterministic output and no model
      calls in core; use the same local read path for inspectable evidence.
- [ ] **Validate on GitHub.** Exercise relevant, irrelevant, superseded, renamed,
      empty and oversized cases, then retain native GitHub run evidence for the
      supported workflow. Protocol tests or a generated workflow are not proof
      that GitHub executed it. This is separate from native agent-hook activation.
      Initial creation, unchanged reruns, refresh to no history and fresh
      no-history suppression passed with a synthetic fixture and a 2,000-character
      budget. The broader native case matrix remains open.
- [ ] **Observe actual review use.** Compare with normal review and maintained
      decision files. Record relevant and distracting context, decisions affected,
      reading effort and notification volume, including negative feedback.
      Set the pilot sample and stop/expand criteria before running it. If the
      report adds effort without useful decisions, simplify or narrow it before
      expanding to another surface.

Completion requires evidence of usefulness and acceptable burden in the tested
review workflow. A compact template alone does not establish that result.

### Phase 2.27 — One editor, same core

**Status: future work, conditional on useful GitHub review evidence; no editor
or release assigned.** Choose one editor from an actual user workflow. Existing
client setup presets do not establish a need for an extension in every editor.

- [ ] **Select one concrete task and editor.** Start with on-demand context for
      the current file or proposed change, with a way to inspect the source
      decision. Add explicit recording or supersession only where that workflow
      needs it; avoid recreating all CLI and MCP commands in a new UI.
- [ ] **Use the shared core.** Reuse the same records, retrieval rules, limits
      and unknown states. The integration must work without a running MCP
      server, hosted account or new default background service. Keep its UI and
      integration dependencies optional for users of other paths.
- [ ] **Validate the chosen workflow.** Test the actual editor/version, evidence
      navigation, bounded output, disabled behavior and removal. Measure the
      setup, response and attention costs that it adds. Claim only the tested
      capabilities, not cross-editor parity.
- [ ] **Expand only after use.** Retain real user feedback and compare with the
      CLI/review path. A second editor or remote service needs its own demonstrated
      problem; integration count is not the success measure.

The earlier separate-extension-repository and 90-day scaffolding gate is
superseded by this workflow gate. Repository layout is an implementation choice.

### Phase 3 — Backend rewrite + tool rename (v0.4.0)
> **Conditional proposal.** Phases 2.25–2.27 are the current sequence. A backend
> rewrite or remote service is not a prerequisite for them. Revisit the storage
> proposal only when an actual sharing or concurrency need justifies its cost;
> assess necessary MCP maintenance independently. The version labels below are
> historical groupings, not release commitments.
>
> First release in the breaking-changes window. Bundles the storage
> backend abstraction and the deferred MCP tool-name rename so users
> absorb both API breaks in one cycle. HTTP+auth ships separately in
> v0.4.1 to keep each release's surface tightly scoped and isolate
> which subsystem is responsible if something regresses.
> The MCP tool-consolidation review gates everything else in v0.4.0
> — naming and consolidation in one cycle is cheaper than two.
> Theme: *one breaking-change cycle, one focused scope.*

- [ ] **MCP tool-surface consolidation review (gate before any
      other v0.4.0 changes ship).** As of v0.3.16 there are eight tools:
      `log_change`, `diff`, `blame`, `history`, `changeset`, `search`,
      `prior_attempts`, `stale_decisions`. `summary` is library-only.
      `history` plus `changeset_id` filter overlaps `changeset`;
      Any proposed aggregate MCP tool and `digest` / `audit` commands
      would also need an overlap review before expanding this surface.
      Required output: a written decision in this section on
      whether `changeset` is subsumed by `history`, whether
      `summary` is the canonical digest with `digest` / `audit`
      becoming pure CLI views, and what the final v0.4.0 tool list
      is. Decision lands BEFORE the tool-prefix migration below.
- [ ] **`StorageBackend` protocol + PostgreSQL backend** —
      `storage_sqlite.py` and `storage_pg.py` both implement
      `StorageBackend`. Configurable via `SELVEDGE_BACKEND` env var
      (e.g. `postgresql://...`). If Phase 2.19's proposed
      `LinkedReadStorage` ships first, adapt it to this protocol; otherwise
      design both against it. Cross-repo union queries are not shipped.
- [ ] **MCP tool-name prefix migration** — rename `diff`,
      `history`, `search` (and any tool kept after consolidation
      with a too-generic name) to `selvedge_*` form. Deprecation
      aliases ship simultaneously; each carries a
      `DEPRECATED_UNTIL_VERSION` constant in code. Doctor warns
      loudly when an aliased name is called (counted from
      `tool_calls` telemetry). CI lint job fails the build if
      `DEPRECATED_UNTIL_VERSION` is reached without the alias
      being removed. The "one minor cycle" deprecation promise is
      enforceable, not aspirational.
- [ ] **`mcp` SDK 2.x migration.** Pinned `mcp<2.0.0` since
      v0.3.9.3 (2.0.0 removed `mcp.server.fastmcp` and broke the
      server at import). The 2026-07-28 protocol revision is a
      stateless rewrite — initialize handshake and `Mcp-Session-Id`
      removed, Roots and Sampling deprecated, MCP-native logging
      deprecated in favor of OpenTelemetry, W3C Trace Context in
      `_meta`. Selvedge's stdio-local posture is the least-affected
      case, and SEP-2596 guarantees ≥12-month deprecation windows,
      so the migration is not urgent — but it is breaking-shaped,
      which makes this release (the declared breaking-change
      window) its home. Migrate the server to the 2.x SDK here,
      bundled with the other breaks.
- [ ] **Tests** — `test_storage_protocol.py` for the contract
      (~12), `test_storage_pg.py` against a PostgreSQL test fixture
      (~15), `test_linked_projects.py` extension for the rewritten
      `LinkedReadStorage` (~6), `test_tool_rename.py` for alias
      surfacing + deprecation mechanics (~10). Soft budget: ≤50
      new tests (the backend-abstraction work is the largest single
      piece of test surface in any v0.3.x or v0.4.x release).

#### Risks acknowledged & mitigations

- **Tool decision-fatigue at 10+ tools**: defended with the
  consolidation review gating the rest of v0.4.0. Not deciding is
  itself a decision.
- **Deprecation aliases lingering forever**:
  `DEPRECATED_UNTIL_VERSION` + CI lint + doctor surfaces recent
  alias usage. Enforceable, not aspirational.
- **External `CLAUDE.md` / `.cursorrules` references breaking**:
  deprecation aliases ship in v0.4.0; aliases removed in v0.5.0.
  One full minor cycle to migrate.
- **`StorageBackend` abstraction leaking SQLite assumptions**:
  full test suite runs against both backends in CI from day one.

### Phase 3.1 — HTTP REST + auth (v0.4.1)
> **Conditional proposal.** Start implementation only for a demonstrated remote
> sharing need that the local workflow cannot serve. Choose the appropriate
> transport then; REST and remote MCP are options, not mandatory expansion.
> Preserve local use without accounts or a paid/hosted default. The detailed
> design below is retained for that decision, not scheduled ahead of GitHub
> review or the first editor.
>
> The wire-protocol layer. Exposes every MCP server operation over
> HTTP for clients that can't speak MCP directly (CI gates,
> compliance scanners, dashboards). API-key authentication for the
> HTTP path; the MCP stdio path stays unauthenticated (local-only
> by design — agent and server are the same machine). Released
> after v0.4.0's backend rewrite has bedded in so HTTP regressions
> aren't tangled with storage regressions. Theme: *Selvedge over
> the wire, gated.*

- [ ] **Remote-agent design gate** — choose the client-facing transport
      (REST, remote MCP or both), authentication and actor identity, project
      permission boundaries, credential rotation and a storage/concurrency
      model suitable for remote writers. API keys below are a proposed REST
      baseline, not a claim of compatibility with authenticated MCP clients.
      Keep local stdio and same-host SQLite available. Do not distribute a
      live WAL database through network filesystems or file-sync services.
- [ ] **HTTP REST API layer (FastAPI)** — exposes every MCP server
      operation over HTTP. Endpoint list reflects whatever the
      v0.4.0 tool-consolidation review produced. **Designed against
      the 2026-07-28 stateless protocol core**: no session
      affinity, every request self-contained, W3C Trace Context
      accepted and propagated — the protocol has ceded
      observability to OpenTelemetry, so the HTTP layer meets it
      there rather than inventing a parallel scheme (the
      decision-phase span mapping is tracked under "Standards
      participation").
      **`test_http_protocol.py` is a release-blocker for v0.4.1** —
      boots a real `selvedge-server-http` subprocess (parallel to
      the existing `test_mcp_protocol.py`) and round-trips every
      endpoint over HTTP. The MCP smoke-test pattern caught contract
      drift the in-process tests missed; the HTTP surface needs
      the same coverage from day one.
- [ ] **Auth (API keys) for the HTTP layer** — bearer-token
      authentication with rotation. MCP stdio path stays
      unauthenticated. Out of scope: SSO, OAuth, RBAC (Phase 4
      hosted).
- [ ] **`selvedge-server-http` entry point** — installs alongside
      `selvedge-server` (stdio). Both share the same underlying
      tool implementations via the consolidated tool list from
      v0.4.0.
- [ ] **Tests** — `test_http_protocol.py` round-tripping every
      endpoint (~20), `test_auth.py` covering API-key happy and
      sad paths (~8). Soft budget: ≤30 new tests.

#### Risks acknowledged & mitigations

- **HTTP layer untested at protocol level**: `test_http_protocol.py`
  is a release-blocker, parallel to `test_mcp_protocol.py`.
- **Auth as security theater**: API keys are the entry-level
  defense for HTTP, not the long-term auth story. Phase 4 hosted
  introduces SSO + RBAC for the multi-user case. v0.4.1 covers
  single-user / single-org / CI-gate scenarios.
- **MCP path accidentally requiring auth**: stdio assumption
  documented in `selvedge.server` module docstring and asserted
  by a test that hits MCP without credentials and expects success.

### Phase 3.2 — Agent Trace interop (v0.4.2 — DONE, shipped early in v0.3.9)
> **Shipped ahead of schedule in v0.3.9 (Phase 2.15).** This phase was
> the original home for `selvedge export/import --format agent-trace`;
> the exporter was pulled forward into the 0.3.x line once the standard
> gained backing, so the v0.4.2 slot is already satisfied. Kept here for
> the historical record and the cross-reference — the live mapping and
> delivered scope are in Phase 2.15 and `docs/agent-trace-interop.md`.
> **Correction:** the shipped records use the reverse-domain
> `metadata["dev.selvedge"]` namespace conforming to the published
> v0.1.0 spec — NOT the `extensions.selvedge.*` shape this section
> originally assumed (that draft predated the spec). Theme: *compatible
> producer, not competitor.*

- [x] **`selvedge export --format agent-trace`** — shipped in v0.3.9.
      Emits AT v0.1.0 records with `--since` / `--entity` / `--project`
      filters, `--ndjson`, and `--collapse-by-session`; wrapped in a
      self-describing bundle. See Phase 2.15 for the delivered scope.
- [x] **`selvedge import --format agent-trace`** — shipped in v0.3.9.
      Lossless Selvedge round-trip; best-effort foreign-producer ingest
      (`change_type = "modify"`, empty reasoning — validator warns).
- [x] **`range_unknown` preamble** — shipped in v0.3.9. Entity-level and
      migration-imported events carry
      `metadata["dev.selvedge"].range_unknown: true` and an empty
      `files[]` rather than fabricating `[1, 1]` placeholders.
- [x] **Tests** — `test_agent_trace_export.py` (35) shipped in v0.3.9.

#### Risks acknowledged & mitigations

- **AT export low-fidelity perception (`range_unknown`)**: resolved —
  preamble language explains the source of the flag, plus interop-doc
  and compare-page guidance so consumers understand the fidelity profile.
- **AT spec movement**: resolved — shipped against the published v0.1.0
  shape, with `docs/agent-trace-interop.md` documenting the mapping per
  version; further drift handled additively.
- **Namespace choice (resolved)**: the shipped exporter uses the
  reverse-domain `metadata["dev.selvedge"]` namespace the AT spec
  recommends — not the flat `selvedge.*` this section originally
  proposed. Settled at ship time in v0.3.9.


### Phase 4 — Platform (hosted business)
> **Deferred options, not the product's destination.** The earlier hosted-business
> assumption is superseded by the lightweight local-core direction. Each item
> needs a concrete user need and a review of its burden. None is a prerequisite
> for the library, CLI, MCP, GitHub review or first editor; no hosted or paid
> account becomes the default.

- [ ] Web dashboard (React + the REST API)
- [ ] Cross-repo queries (server-side, multi-tenant, with auth and
      cross-user permissioning). The single-user OSS variant —
      read-only local overlay across `.selvedge/` directories the same
      user owns — remains proposed in Phases 2.19 / 2.20, with no release
      assigned. Hosted is for teams sharing context across users;
      OSS is for individuals across their own portfolio.
- [ ] Team/org-level retention policies (per-tenant, configurable
      independently from the project-local `retention_days_events` +
      `retention_days_tool_calls` settings shipped in v0.3.10)
- [ ] Team/org management
- [ ] Webhook events (Slack, PagerDuty, etc. on schema changes)

---

## Standards participation (no version assigned)

Standards surfaces where Selvedge's data model fills a slot nobody
occupies. Participation is public engineering work on external
timelines, so it carries no version number — but each item names a
concrete artifact, and progress gets reviewed at each release
alongside the phase plan. Re-weighted 2026-08-06: one seat is live
and fed, one is a watch item, one is parked.

- **OpenTelemetry GenAI — `gen_ai.plan.internal`. The live seat;
  first priority.** The semantic conventions define a plan span as
  "the decision phase where an agent formulates a strategy before
  executing it," with no attribute for the rationale content
  itself; the repo is in Development status. The 2026-07-28 MCP
  revision now actively feeds this convergence point: MCP's own
  Logging capability is deprecated (SEP-2577, migration to stderr
  or OpenTelemetry) and W3C trace context is adopted via SEP-414.
  Decision-phase telemetry is consolidating on OTel with the
  rationale content still unspecified. Artifact: a proposed
  rationale-content attribute (or a documented mapping from
  Selvedge events to the span), filed while the conventions are
  still forming.
- **MCP enterprise readiness / audit trails — a watch item, not a
  seat.** The MCP 2026 roadmap names enterprise readiness as its
  least-defined priority, scoped verbatim to "audit trails,
  SSO-integrated authentication, gateway behavior, configuration
  portability," expected to ship as Extensions (reverse-DNS
  namespaces) rather than core spec. **No dedicated working group
  exists for it** — the roadmap's "seeking enterprise
  infrastructure leaders" line never became a formed WG. But the
  earlier claim here that none of the project's groups is
  audit-related was **wrong** (corrected 2026-08-29; caught by
  `docs/design/tamper-evidence-proposal.md` §9): the **Security
  Interest Group** exists, its charter contains the phrase
  "tamper-evident," and its scope line reads "Auditability and
  observability: requirements for tamper-evident records of what a
  tool call did and under what authority, for compliance and
  incident review" (`docs/community/interest-groups/security.mdx`).
  Its Office Hours purpose list includes deployment reports, and
  SEP-3004 does not currently appear on its Discussion Topics
  table. Artifact: an audit-trail extension sketch under the
  Extensions framework, drawing on the Phase 2.18 provenance
  tiers — and the Security IG is the venue that exists today, so
  the governance watch is for a *dedicated* enterprise-readiness
  group forming, not for a table with no seats at all.
- **Agent Trace — rationale-resolution namespace. Parked.** The
  spec (v0.1.0, RFC) defines where AI code came from and points at
  a `url` for the conversation, deliberately declining to define
  what lives there — and the repo is dormant: 10 commits total,
  the last on 2026-02-06, no tags or releases ever, producer
  issue #32 unanswered since June. Selvedge has shipped
  `metadata["dev.selvedge"]` since v0.3.9 and keeps shipping it;
  the versioned namespace contract in
  `docs/agent-trace-interop.md` gets written for consumers of our
  own exports (Phase 2.18). The upstream proposal is parked with a
  wake condition: the repo shows life (a release, a tag, sustained
  commits).

---

## Cross-cutting risk register

Each phase carries its own "Risks acknowledged & mitigations" subsection
covering risks specific to that release. These are the risks that span
the v0.3.5 → v0.4.0 arc and need active discipline at every release,
not just one.

### "No LLM calls inside Selvedge" non-goal — per-feature stress test

Every feature in Phases 2.12–2.14 (`summary`, `prior_attempts`,
`stale_decisions`, `audit`, `digest`) sits near the boundary where a
small LLM call would *seem* to make the output meaningfully better.
Each feature individually says "templated is enough"; the cumulative
pressure is real and grows monotonically.

**Discipline**: every PR that ships one of these features must include
a one-paragraph entry in its description explaining how the templated
output covers the user need, and what the explicit guard is that
prevents an LLM from creeping into Selvedge core. Reviewers (= the
maintainer) reject the PR if the answer is "we'll add an LLM later if
needed." Defending the non-goal is what makes Selvedge cheap,
dependency-light, and auditable; it is also the principle most likely
to drift quietly. The strategic rationale is tracked in the project's
internal strategy notes.

### Output shape proliferation

By v0.4.0 the public API surface includes ~10 MCP tools, each with a
TypedDict result. Every new field on `ChangeEvent` becomes a forward-
compatibility constraint via `tests/test_public_api.py`. Without
discipline, the surface grows monotonically and refactoring becomes
expensive.

**Discipline** (added to `CLAUDE.md` code conventions): new TypedDicts
must be reviewed against the existing set for shared-shape
opportunities before merge. Prefer extending an existing result type
to introducing a new one. The `LogChangeResult` /
`BlameResult` pattern (every field always populated, never `null`)
applies to every new result type by default.

### Test-surface budget per phase

The v0.3.16 release ran 1,255 tests with no skips and 90.24% coverage.
The budgets below originated in the May 2026 phase plan; they are scope
guidance, not current test counts or assigned release capacity. Phases
2.23/2.24 have already delivered subsets in v0.3.15–v0.3.16. Keep
follow-up tests focused on meaningful behavior and regressions.
Phases 2.25–2.27 use the existing relevant checks and add focused coverage at
changed boundaries; size that work with each implementation rather than treating
a new test count as evidence of usefulness.

**Soft budget per phase** (target, not a hard cap):

| Phase | Version | Target test delta |
|---|---|---|
| 2.11 | v0.3.5  | ≤ 25 new tests |
| 2.12 | v0.3.6  | ≤ 15 new tests |
| 2.13 | v0.3.7  | ≤ 40 new tests (entity foundation + wedge share the release) |
| 2.14 | v0.3.8  | ≤ 25 new tests |
| 2.15 | v0.3.9  | ≤ 20 new tests (Agent Trace export, pulled forward from 3.2; actual 25) |
| 2.16 | v0.3.10 | ≤ 45 new tests (two-theme combine: config + delivery; overrun called out) |
| 2.17 | v0.3.11 | ≤ 40 new tests (raised from ≤25 for the release-thread cluster; overrun by the pulled-forward tamper-evidence chain — called out in release notes) |
| 2.18 | Unassigned remaining work | ≤ 35 new tests (raised to absorb the git-import cluster + context-cost CI) |
| 2.19 | Unassigned remaining work | ≤ 30 new tests |
| 2.20 | Unassigned remaining work | ≤ 25 new tests |
| 2.21 | Unassigned remaining work | ≤ 15 new tests (conditional ship) |
| 2.22 | Unassigned remaining work | ≤ 30 new tests (developer ergonomics, deferred from v0.3.9) |
| 2.23 | Unassigned remaining work | ≤ 25 new tests (cross-harness adapters; spike work excluded) |
| 2.24 | Unassigned remaining work | ≤ 20 new tests (bench harness-internal; core delta ~0) |
| 3    | v0.4.0  | ≤ 50 new tests |
| 3.1  | v0.4.1  | ≤ 30 new tests |
| 3.2  | v0.4.2  | — (delivered early in v0.3.9 / Phase 2.15) |

When a phase exceeds its budget, the release notes call out *why* —
typically a perf-regression suite (test_migrations_perf,
test_linked_projects_perf) or a new protocol smoke test
(test_http_protocol). Budget overruns aren't a failure; they're a
visibility signal that the phase scope grew or that the test design
needs review. Aggregate reality check, 2026-08: the v0.3.9.x
point-release series (hook, plugin, and the 2026-08-01 review
closeout) landed outside the phase-budget system and put the suite
at **826 by v0.3.9.3** — already past the old ~700 projection for
v0.4.2. Revised aggregate expectation at v0.4.2 ship: ~1,000 tests,
with the per-phase soft budgets above still governing *planned*
feature work; point-release fix series are exempt but visible (each
carries its count in the release notes).

### MCP tool count discipline

Tool count grows: 6 today → 6 at v0.3.5 (no new tools) → 7 at v0.3.7
(`prior_attempts` only — `log_rename` folded into `log_change` as a
`rename_from` parameter, `summary` shipped as a
`selvedge.aggregates` library helper rather than an MCP tool) → 8
at v0.3.8 (`stale_decisions`) → tool consolidation review at v0.4.0
(Phase 3). Past ~10 tools, agents hit decision-fatigue picking the
right one, and overlap between tools (e.g. `history`+`changeset_id`
vs. `changeset`) makes wrong-tool calls likely. The 2026-05-10
consolidation pass cut two candidate tools out of the v0.3.7 surface
ahead of the v0.4.0 review, leaving Selvedge well under the ~10-tool
threshold through the entire active-memory arc and letting the
v0.4.0 review focus on the real overlap target (`diff` / `blame` /
`history`).

**Discipline**: every new MCP tool proposal answers "is this an
existing tool with a different default, or genuinely a new shape?"
before the design lands. The v0.4.0 consolidation review is the
explicit budget-reset moment.

### Release scope discipline

Codified 2026-05-10 alongside the v0.3.5-onward phase restructure.
Each v0.3.x and v0.4.x phase below must be sized as one focused
unit of work: **one coherent theme, 3–5 features, ≤30 new tests,
~400–800 LoC, one focused week.** When a planning pass produces a
phase that exceeds those bounds, the phase splits before the work
starts — not after a mid-ship realization that it was too big.

**Why this matters**: smaller per-release surface means smaller
blast radius if something regresses, cleaner CHANGELOG entries, and
release-quality checkpoints that map 1:1 to a theme. A six-feature
release where one feature regresses leaves the other five tangled
in the rollback decision; a single-theme release just rolls back
to the previous tag. Scope discipline at release-time is what
turns the test suite, the doctor surface, and the version-bump
checklist into useful gates instead of paperwork.

**Discipline**: at the start of every phase, review the bullet list
and ask "is this one theme, or am I bundling two adjacent themes
because they're conveniently shippable together?" If it's the
latter, split. Splits cost a release-cycle checklist run (more
releases, more Smithery republishes, more website-sync PRs) but
the per-ship risk shrinks dramatically. Net win is bigger than the
cost.

**Trade-off acknowledged**: more releases means more cumulative
release-cycle overhead. The v0.3.5 → v0.4.2 arc now contains 14
releases instead of 5. Each release's manual Smithery republish and
website-sync PR is friction. Automating that away gets more urgent as
a result; the manual cadence stops being acceptable past ~v0.3.8 if
the work hasn't been built.

### The hook fails open on writes it cannot recognize — accepted

Added 2026-08-01 after a full code-quality review.

The PreToolUse gate can be walked past. A review reproduced all of these
against the shipped binary: writing through a symlink whose target is a
watched path, `python -c "open('migrations/x.sql','w')..."`, a heredoc into
a watched file, and building the path from shell variables so no literal
path token appears in the command. The v0.3.9.2 write-intent gate adds
another class: a write performed by a command not on the writer list.

**This is accepted, and it is the deliberate direction of the trade.** The
module's stated posture is precision over recall — it must never block a
tool call it does not have real evidence about. A missed write costs
nothing but a missed prompt; a false block stops an agent mid-task, and
the same review found three separate ways the gate was already producing
false blocks (read-only Bash commands, a self-blocking remediation
message, and phantom `reverted` verdicts from the SQL and git importers).
Every one of those was worse for users than any of the bypasses.

**What this means in practice**: the hook is a *nudge with teeth*, not a
security control. It is not a sandbox and must never be described as one —
anyone who can run Bash in the session can trivially write to any file.
Its job is to catch the honest case where an agent is about to redo
something that was already tried and reverted. Reviewers should reject any
change that trades a false-block risk for tighter bypass coverage, and any
copy that implies enforcement is complete.

### Reasoning text is stored verbatim in a store that gets committed

Added 2026-08-01 after a full code-quality review.

Selvedge's value proposition is capturing *why* a change was made, in the
agent's own words, at the moment it happens — and its distribution model
is committing `.selvedge/selvedge.db` so a team shares one history. Those
two facts together mean any secret that appears in a `reasoning` or `diff`
string is committed to git, and stays in history after deletion.

Nothing currently prevents this. `check_reasoning_quality` inspects length
and genericness, not content; `doctor` and `verify` have no check for it;
and `selvedge init` actively tells the user to commit `.selvedge/`. The
canonical `entity_path` example in the tool docstrings is
`env/STRIPE_SECRET_KEY`, which steers agents toward exactly the entities
whose values are secrets. A review scanned the project's own committed
store — 64 events, 12 secret and PII patterns — and found zero hits, so
the risk is real but latent, not realized.

**The verbatim capture itself is not negotiable** — sanitized or
paraphrased reasoning would defeat the product.

**Current mitigation (v0.3.10 — shipped).** No longer documentation. The
graded plan is delivered: `selvedge/redaction.py` carries a conservative
built-in set of secret shapes (vendor-prefixed keys, PEM headers, bearer
tokens, `SECRET=<opaque>` assignments, credentialed connection strings),
extendable per-project via `redaction_patterns` in `.selvedge/config.toml`.
It runs at `log_change` write time on both surfaces and reports into the
existing `warnings` list — **warn, never reject**, because a false positive
that blocks a write loses the reasoning entirely, which is the failure this
project exists to prevent. `selvedge doctor` carries the retrospective half:
a row that scans stored reasoning and diffs, since the write-time check can
never see what is already committed. Warnings name the *pattern label* only
and never echo the matched value — echoing it would copy the secret into
agent context and any transcript. No new dependency, no new result type, no
LLM hop.

What remains accepted: detection is shape-based and therefore incomplete. A
secret that doesn't match a known shape still lands verbatim. Bare
high-entropy strings are deliberately NOT matched — they hit commit SHAs,
base64 fixtures and UUIDs far more often than secrets, and a warning that
fires constantly is a warning nobody reads.

**Discipline**: any feature that widens what gets captured automatically
(richer diffs, transcript import, tool-output capture) must state in its
PR description what it does about this. Widening capture without widening
the mitigation is the failure mode.

### Maintainer-capacity check

v0.3.5 → v0.4.2 spans roughly a year of solo-maintainer effort under
the new release-scope discipline. The 2026-05-10 restructure traded
4 broad phases for 14 narrower ones (16 after the 2026-08-05
additions of Phases 2.23 and 2.24); calendar time is roughly similar
but ship rate increases from ~5 releases per year to ~14 per year. Ship rate
is itself a defense — "actively maintained, fast-evolving" reads
differently from "big-bang every quarter."

**Discipline** (also tracked in the internal strategy notes): at the
end of each phase ship, review the *next* phase's bullet list and
*explicitly defer* any feature that isn't load-bearing for that
release's headline goal. Deferred items move to the next phase or
into the "Future work" appendix near the end of this doc. The phase
plan is a budget, not a vow.

---

## Development setup

```bash
git clone https://github.com/masondelan/selvedge
cd selvedge
pip install -e ".[dev]"
pytest
selvedge --version
```

---

## Non-goals (through Phase 2)

- **Stated posture — local-first by default, team-server by choice,
  zero-LLM always.** The Phase 3 / 3.1 / 4 track adds a team-server
  *option*; it never changes the default. Written down here so the
  roadmap can't quietly imply otherwise: the local, dependency-light,
  deterministic single-user path stays the product, and every
  backend/HTTP/hosted feature is additive to it.
- No web UI (Phase 4)
- No PostgreSQL (Phase 3)
- No authentication (Phase 3)
- No real-time streaming
- No multi-user/team features (Phase 3)
- No LLM calls inside Selvedge itself — reasoning is captured FROM agents, not generated by Selvedge
- No AST / code parser — Selvedge stores entity events the agent supplies, canonicalized and queryable, but does not extract entities from source code. Entity *extraction* is language-specific (Python, TS, Go, Rust, Java, …), drags in per-language dependencies, and fights the dependency-free-core rule. The v0.3.7 entity foundation (write-path canonicalization with intentional case-preservation, rename support folded into `log_change` as `rename_from`, soft entity-path shape validation) is the durable answer; "wouldn't it be cool if Selvedge parsed Python" is the wrong fork and PRs proposing it bounce against this line.

---

## Future work (no version assigned)

Items removed from the versioned roadmap in the 2026-05-10
release-scope restructure. Each was either gated on prerequisites
that haven't been met, or wasn't load-bearing for any release's
headline goal. They live here so the decision to defer is visible —
not lost in chat history — and so they can be promoted back into a
phase when the gating condition is satisfied.

**VS Code extension scaffolding — historical gate superseded by Phase 2.27.**
One editor is now the next workflow after useful GitHub review evidence; it is
not yet selected. The following older repository/ownership conditions do not
block a focused implementation using the same core. The original proposal:
lives in a separate repo, has a
separate ship cadence, and would consume the existing `summary` library
helper or an explicitly designed API; no `summary` MCP tool is shipped.
Promote to a phase when (a) a tracking
issue exists, (b) a named owner commits to a 90-day shipping
review, and (c) the extension repo has been created. Until then,
roadmap noise.

**Push-model `prior_attempts` variant.** ~~Deferred until pull-tool
adoption signal.~~ **Resolved in stages, faster than the defer
anticipated.** The gate half shipped as the v0.3.9.1 PreToolUse
hook (blocks re-edits of reverted entities with the prior reasoning
inlined); the delivery half — session-start injection and the
pre-compact flush — was promoted into Phase 2.16 (v0.3.10) after
two independent 2026 papers measured pull-only memory tools going
effectively unused. The original defer reasoning ("if agents ignore
the pull tool, the push tool is noise") turned out backwards: the
literature's finding is that agents ignore pull tools *in general*,
which makes the push surface the load-bearing one. Entry kept for
the record of the reversal.

**PR-review importer (`import --from-pr-reviews`).** From the
v0.3.10 release-thread feedback (Nyx533): "team decisions live in
review threads and commit messages the agent never sees." Commit
messages are mined since v0.3.9.1; review threads are the unmined
half, and the coverage argument is real. Parked rather than
scheduled because the obvious build strains two core lines at
once: it needs the forge API (auth, rate limits, a network touch
in an importer — the core's zero-network posture allows a
documented one-shot exception, but it's still the heaviest one
yet), and it parses free-form review prose for "rejection
language," which is the nondeterministic-label problem this
product exists to refuse — a false "reverted" verdict seeded from
a misread comment would gate the enforcement hook on innocent
entities, the exact anti-Robust failure `gitimport.py`'s
"precision over recall" line guards against. Promote to a phase
when all three hold: (a) a fixture corpus of real review threads
shows a *structured-signals-only* extractor (e.g. review state
`CHANGES_REQUESTED` + hunk-anchored comments on a named entity
whose lines a later push removed — states and anchors, not prose
interpretation) reaching git-import-grade precision; (b) the
network touch stays one-shot, opt-in, and confined to the
importer, same posture as the semantic extra's model download;
(c) imported records land on a `re-derivable-forge` provenance
rung under the 2.18 trust tiers, advisory-only to enforcement —
never hard-blocking. Until then the honest answer to the thread
stands: the gap is real, and this entry is where it waits without
compromising the store it would feed.

**`selvedge-server-http` health endpoint + structured logs.**
Add observability surface to the HTTP layer post-v0.4.1.
Promote when the HTTP layer ships and operational requirements
surface from real deployments.

**Selvedge → Git Notes writer (export direction).** Phase 2.18 proposes
a one-way reader from Git Notes; neither direction is shipped. A writer would
emit Selvedge events back into `refs/notes/selvedge-intent`. The
read direction is the load-bearing competitive defense; write
adds two-product release-pacing entanglement (Selvedge's note
format would need to track Git AI's spec movement). Promote only
if the Agent Trace alliance moves slower than expected and Git
Notes becomes a de-facto cross-tool surface.

**Tool consolidation as a v0.5.0 follow-on.** v0.4.0's
consolidation review is the budget-reset; v0.5.0 reviews again
once the v0.4.x line has shipped and we have post-rename
usage data. Not a release commitment, just a tracking note.
