"""
Selvedge CLI.

Commands:
  selvedge setup              Interactive first-run wizard (v0.3.4)
  selvedge prompt             Print or install the canonical agent prompt
  selvedge watch              Live-tail of new events as they're logged
  selvedge init               Initialize Selvedge in the current project
  selvedge status             Show recent activity summary
  selvedge doctor             PASS/WARN/FAIL ambient-state health check
  selvedge diff <entity>      Change history for an entity
  selvedge blame <entity>     Most recent change + context for an entity
  selvedge history            Filtered history across all entities
  selvedge search <query>     Full-text search across all events
  selvedge prior-attempts     Prior attempts on an entity + inferred outcome
  selvedge index              Build the optional semantic embeddings index
  selvedge stale              Dated decisions now due for a revisit
  selvedge log                Manually log a change event
  selvedge supersede          Re-open a reverted decision (append-only)
  selvedge migrate-paths      Re-canonicalize stored entity paths (backfill)
  selvedge stats              Tool-call coverage report
  selvedge install-hook       Install git post-commit hook
  selvedge backfill-commit    Stamp git_commit on recent events
  selvedge import             Import migration files / git-history reverts
  selvedge export             Export history as JSON or CSV
  selvedge prune              Trim old tool_calls rows (90-day retention)
"""

import json
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import click
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.table import Table
from rich.text import Text

from . import backup as backup_mod
from . import diagnostics as diagnostics_mod
from . import prune as prune_mod
from . import telemetry as telemetry_mod
from . import update_check as update_check_mod
from . import verify as verify_mod
from .attribution import Standing
from .config import get_db_path, init_project, resolve_setting
from .expires_when import validate_expires_when
from .logging_config import configure_logging
from .models import ChangeEvent, ChangeType
from .presenters import (
    blame_payload,
    changeset_payload,
    prior_attempts_payload,
    prior_attempts_report,
)
from .redaction import check_decision_field_secrets
from .storage import SelvedgeStorage
from .timeutil import normalize_revisit_after, parse_time_string, parse_window_minutes
from .validation import (
    apply_event_limits,
    check_entity_path_shape,
    check_invalidation_capture_nudge,
    check_reasoning_quality,
    check_reject_reasoning,
    check_revisit_nudge,
)

console = Console()
err_console = Console(stderr=True)

# Honest stand-in when an event was recorded with empty reasoning.
# Display-only: JSON keeps ``reasoning: ""``. Does not imply the event is invalid.
_REASON_NOT_RECORDED = "Reason not recorded"

# Trail labels in prior-attempts are padded to this visible width so hanging
# wrap lines up under the explanation text, not under the verb.
_TRAIL_PREFIXES = {
    "tried": "[dim]tried:[/dim]     ",
    "rejected": "[dim]rejected:[/dim]  ",
    "reverted": "[dim]reverted:[/dim]  ",
    "reopened": "[dim]re-opened:[/dim] ",
}


# The hook-failure log helpers and the doctor check engine live in
# `selvedge.diagnostics`. `status` and `doctor` both read them; keeping
# them here would have meant diagnostics importing cli, which is a cycle.


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def get_storage() -> SelvedgeStorage:
    return SelvedgeStorage(get_db_path())


def resolve_since(since: str) -> str:
    """
    Resolve a CLI ``--since`` value to a canonical UTC ISO timestamp,
    or exit with a friendly error if the input is unparseable.

    Empty input passes through as empty (the caller's no-op signal).
    """
    if not since:
        return ""
    try:
        return parse_time_string(since)
    except ValueError as e:
        err_console.print(f"[red]error:[/red] {_safe_markup(e)}")
        sys.exit(2)


def fmt_ts(ts: str) -> str:
    """Trim ISO timestamp to readable form."""
    return ts[:19].replace("T", " ") if ts else "—"


def _safe_markup(value: object) -> str:
    """Render stored/user text as literal text inside Rich markup strings."""
    return escape(str(value))


def _reason_display(value: str | None) -> tuple[str, bool]:
    """Return ``(text, recorded)`` for a stored reasoning field.

    Empty or whitespace-only reasoning is a valid recorded absence — show
    :data:`_REASON_NOT_RECORDED` rather than inventing a reason. The stored
    JSON value is not modified here.
    """
    text = value or ""
    if text.strip():
        return text, True
    return _REASON_NOT_RECORDED, False


def _print_explanation(
    body: str,
    *,
    left: int = 4,
    prefix: str = "",
    dim: bool = False,
    out: Console | None = None,
) -> None:
    """Print reasoning or related explanation text with hanging wrap.

    ``prefix`` is trusted Rich markup (the trail label). ``body`` is stored
    evidence or the empty-reason label and is never parsed as markup, so
    bracket-like input stays literal. Continuation lines align under the
    first column of ``body``. IDs, paths and stored evidence are not
    truncated — wrapping may fold an unbreakable token to the console width
    but every character remains in the output.
    """
    target = out if out is not None else console
    prefix_text = Text.from_markup(prefix) if prefix else Text()
    hang = left + prefix_text.cell_len
    available = max(1, target.width - hang)

    body_text = Text(body)
    if dim:
        body_text.stylize("dim")
    wrapped = body_text.wrap(target, available)

    first = Text(" " * left)
    first.append_text(prefix_text)
    if wrapped:
        first.append_text(wrapped[0])
    target.print(first, overflow="ignore", crop=False, soft_wrap=True, highlight=False)
    for line in wrapped[1:]:
        cont = Text(" " * hang)
        cont.append_text(line)
        target.print(cont, overflow="ignore", crop=False, soft_wrap=True, highlight=False)


def render_summary(rows: list[dict], since: str = "") -> None:
    """
    Render a human-readable changelog grouped by changeset or session.

    Groups events by changeset_id (preferred) or session_id, then prints
    one block per group with a header line and a bulleted list of changes.
    Designed for incident response: `selvedge history --since 24h --summarize`.
    """
    if not rows:
        console.print("[yellow]No events found.[/yellow]")
        return

    # Group events: prefer changeset_id, fall back to session_id, then "ungrouped"
    from collections import defaultdict

    groups: dict[str, list[dict]] = defaultdict(list)
    for row in reversed(rows):  # oldest-first within groups
        key = row.get("changeset_id") or row.get("session_id") or "_ungrouped_"
        groups[key].append(row)

    period = f" since [bold]{_safe_markup(since)}[/bold]" if since else ""
    console.print(f"\n[bold]Changelog[/bold]{period}  [dim]({len(rows)} events, {len(groups)} group(s))[/dim]\n")

    for group_key, events in groups.items():
        # Header: group identity + time range + agent
        first, last = events[0], events[-1]
        agent = first.get("agent") or last.get("agent") or "unknown"
        t_from = fmt_ts(first["timestamp"])
        t_to   = fmt_ts(last["timestamp"])
        project = first.get("project") or ""

        if group_key == "_ungrouped_":
            label = "[dim]ungrouped[/dim]"
        elif first.get("changeset_id"):
            label = f"[bold cyan]changeset:[/bold cyan] [cyan]{_safe_markup(group_key)}[/cyan]"
        else:
            label = f"[bold]session:[/bold] [dim]{_safe_markup(group_key[:16])}…[/dim]"

        header_parts = [label, f"[magenta]{_safe_markup(agent)}[/magenta]"]
        if project:
            header_parts.append(f"[dim]{_safe_markup(project)}[/dim]")
        header_parts.append(f"[dim]{t_from}[/dim]")
        if t_from != t_to:
            header_parts.append(f"[dim]→ {t_to}[/dim]")

        console.print("  " + "  ".join(header_parts))

        for ev in events:
            reasoning = ev.get("reasoning", "").strip()
            snippet = (reasoning[:80] + "…") if len(reasoning) > 80 else reasoning
            entity  = ev.get("entity_path", "")
            change  = ev.get("change_type", "")
            note    = f"  [dim]{_safe_markup(snippet)}[/dim]" if snippet else ""
            console.print(
                f"    [dim]·[/dim] [green]{_safe_markup(change)}[/green] [bold]{_safe_markup(entity)}[/bold]{note}"
            )

        console.print()


def render_events(rows: list[dict], title: str = "") -> None:
    if not rows:
        console.print("[yellow]No events found.[/yellow]")
        return

    table = Table(
        title=title,
        box=box.SIMPLE_HEAD,
        show_lines=False,
        header_style="bold",
    )
    table.add_column("Timestamp", style="dim", no_wrap=True)
    table.add_column("Entity", style="bold cyan")
    table.add_column("Change", style="green")
    table.add_column("Agent", style="magenta")
    table.add_column("Reasoning")

    for row in rows:
        table.add_row(
            fmt_ts(row.get("timestamp", "")),
            row.get("entity_path", ""),
            row.get("change_type", ""),
            row.get("agent", "") or "—",
            row.get("reasoning", "") or "—",
        )
    console.print(table)


# ---------------------------------------------------------------------------
# CLI group
# ---------------------------------------------------------------------------


@click.group()
@click.version_option(package_name="selvedge")
@click.pass_context
def cli(ctx: click.Context):
    """Selvedge — change tracking for AI-era codebases."""
    # Configure structured logging once per CLI invocation. Verbosity is
    # controlled by SELVEDGE_LOG_LEVEL (default WARNING).
    configure_logging()

    # Demo and Explorer export are offline; export decides after option
    # parsing whether it is a read-only drift check or a normal export.
    if ctx.invoked_subcommand not in ("demo", "export", "explorer-export"):
        _start_background_tasks()


def _start_background_tasks() -> None:
    """Start normal CLI notices and opt-in telemetry outside disposable checks."""


    # Background PyPI version check. Fires a daemon thread that fetches
    # the latest published version into ~/.selvedge/update_check.json
    # (at most once per 24h, gated by TTY / CI / suppression env vars).
    # The notice itself is printed on atexit so it appears after the
    # command's output rather than interleaved with it. All entry points
    # in update_check are no-raise — a network blip never affects the
    # CLI. Intentionally not wired into selvedge-server: see the module
    # docstring in selvedge/update_check.py.
    update_check_mod.check_for_update_async()
    update_check_mod.register_atexit_notice()

    # Opt-in anonymous heartbeat (off by default; `selvedge telemetry enable`).
    # Same no-raise posture as the update check; unlike it, telemetry never
    # writes to stdout/stderr, so the server fires it too. All gating —
    # consent, kill switches, CI, dev installs, the 24h interval — happens
    # inside the daemon thread. See selvedge/telemetry.py + docs/telemetry.md.
    telemetry_mod.ping_async("cli")


# ---------------------------------------------------------------------------
# experimental explorer-export
# ---------------------------------------------------------------------------


@cli.command("explorer-export")
@click.option("--repo", required=True, help="Explicit absolute project directory.")
@click.option("--snapshot", required=True, help="Explicit absolute detached, trusted snapshot.")
@click.option("--closed-snapshot", is_flag=True, help="Confirm the snapshot is detached and quiesced.")
@click.option("--project", required=True, help="Literal project label (empty means unlabeled only).")
@click.option("--output", required=True, help="New absolute HTML file in an existing private 0700 directory outside the repository.")
@click.option("--entity", "entities", multiple=True, help="Optional entity prefixes (repeatable).")
@click.option("--limit", type=click.IntRange(1, 1000), default=100, show_default=True)
@click.option("--json", "as_json", is_flag=True, help="Output machine-readable receipt.")
def explorer_export(repo, snapshot, closed_snapshot, project, output, entities, limit, as_json):
    """Experimental offline export; never create a backup or open a live store."""
    from .explorer_export import ExplorerExportError, export_explorer
    from .explorer_snapshot import ExplorerError

    try:
        receipt = export_explorer(
            repo=repo, snapshot=snapshot, closed_snapshot=closed_snapshot,
            project=project, output=output, entities=entities, limit=limit,
        )
    except (ExplorerError, ExplorerExportError) as exc:
        if exc.code in ("project", "scope", "limit", "snapshot_required"):
            status = 2
        elif exc.code == "unsupported_host":
            status = 4
        elif exc.code in (
            "snapshot_missing", "source_size", "snapshot_format", "schema", "row",
            "projection_budget", "snapshot_invalid", "render_error",
        ):
            status = 5
        else:
            status = 3
        error = {
            "format": "selvedge.explorer-export/0",
            "status": "error",
            "code": exc.code,
            "message": str(exc),
            "incomplete_output_possible": getattr(exc, "incomplete", False),
        }
        click.echo(json.dumps(error, ensure_ascii=True) if as_json else f"{exc.code}: {exc}")
        raise click.exceptions.Exit(status) from None
    click.echo(json.dumps(receipt, ensure_ascii=True) if as_json else (
        f"Exported {receipt['shown']} projected records to the explicit private HTML file. "
        "Review recorded assertions before sharing."
    ))


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------


@cli.command()
@click.option("--path", "-p", default=".", help="Project root (default: current directory)")
def init(path):
    """Initialize Selvedge in the current project."""
    root = Path(path).resolve()
    selvedge_dir = init_project(root)
    db_path = selvedge_dir / "selvedge.db"

    # Touch the DB to confirm it's writable
    SelvedgeStorage(db_path)

    # Pre-emptively keep backup snapshots out of git. v0.3.5 introduces
    # `.selvedge/backups/`; adding the line at init time avoids the
    # first-backup race on shared repos. ensure_gitignore_entry is
    # idempotent — re-running init on an existing project is safe.
    backup_mod.ensure_gitignore_entry(root)

    console.print("\n[bold green]✓ Selvedge initialized[/bold green]")
    console.print(f"  Directory:  [dim]{selvedge_dir}[/dim]")
    console.print(f"  Database:   [dim]{db_path}[/dim]")
    console.print()
    console.print("  [bold]Next step:[/bold] connect your agent to the local stdio MCP server:")
    console.print(
        """
  [dim]{
    "mcpServers": {
      "selvedge": {
        "command": "selvedge-server"
      }
    }
  }[/dim]
"""
    )
    console.print("  [dim]Use your client's settings format; the JSON above is an example.[/dim]")
    console.print(
        "  Commit [bold].selvedge/[/bold] to share history with your team, "
        "or add it to .gitignore to keep it local."
    )


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


@cli.command()
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON.")
def status(as_json):
    """Show a summary of recent Selvedge activity."""
    storage = get_storage()
    total = storage.count()
    recent = storage.get_history(limit=5)
    missing_commit = storage.count_missing_git_commit()
    hook_failure = diagnostics_mod.last_hook_failure()

    db_path = get_db_path()

    if as_json:
        # `status` is the command the quickstart leads with and the shape a
        # CI or dashboard job wants, so it gets --json like every other read
        # command. Every field always populated, never null — same convention
        # as the MCP result types.
        click.echo(json.dumps({
            "db_path": str(db_path),
            "total_events": total,
            "missing_git_commit": missing_commit,
            "last_hook_failure": hook_failure or "",
            "recent": recent,
            "diagnosis": [] if recent else _diagnose_empty_state(storage),
        }, indent=2))
        return

    console.print(f"\n[bold]Selvedge[/bold]  [dim]{db_path}[/dim]")
    console.print(f"  [bold]{total}[/bold] total events logged")
    if missing_commit:
        # Surface unstamped events so users notice when the post-commit hook
        # isn't installed (or didn't fire in time) — these are hard to
        # correlate back to code without a git_commit reference.
        console.print(
            f"  [yellow]{missing_commit}[/yellow] event(s) missing [bold]git_commit[/bold]  "
            "[dim]run `selvedge install-hook` to auto-stamp future commits[/dim]"
        )
    if hook_failure:
        # The post-commit hook silently dies if `selvedge` isn't on the
        # shell PATH that git launches. Surface the most recent failure
        # line here so the user notices instead of wondering why git_commit
        # values stopped landing.
        console.print(
            f"  [red]post-commit hook last failed:[/red] [dim]{hook_failure}[/dim]"
        )
    console.print()

    if not recent:
        # Differentiated empty-state — surface the most likely cause
        # of "no events" so the user knows what to do next instead of
        # staring at a generic message. Three branches:
        #   1. MCP entry installed somewhere but no tool_calls received
        #      → agent likely needs a restart to pick up the new config
        #   2. MCP entry NOT installed anywhere we can detect
        #      → user hasn't run setup yet
        #   3. We can't tell either way (no agents detected)
        #      → fall back to a friendly nudge toward `selvedge setup`
        diagnosis = _diagnose_empty_state(storage)
        for line in diagnosis:
            console.print(f"  {line}")
        return

    console.print("  [bold]Recent changes[/bold]")
    for row in recent:
        agent = f"[magenta]{row['agent']}[/magenta]  " if row.get("agent") else ""
        console.print(
            f"    [dim]{fmt_ts(row['timestamp'])}[/dim]  "
            f"[cyan]{row['entity_path']}[/cyan]  "
            f"[green]{row['change_type']}[/green]  "
            f"{agent}"
        )
    console.print()


# ---------------------------------------------------------------------------
# doctor (health check)
# ---------------------------------------------------------------------------



# The doctor check engine lives in `selvedge.diagnostics`; what stays here
# is the Rich renderer, which is all this file should hold. See that
# module's docstring for why it moved.


@cli.command()
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
@click.option(
    "--agent",
    type=click.Choice(["claude-code", "codex", "cursor", "copilot", "gemini", "windsurf"]),
    default=None,
    help="Also inspect this client's project hook file. Run from the project root; activation is not inferred.",
)
def doctor(as_json, agent):
    """Check Selvedge's ambient state and report PASS/WARN/FAIL per check.

    \b
    Walks the things agents typically run into:
      • which DB path is being resolved (and which step of the precedence chain hit)
      • whether .selvedge/ exists where it should
      • whether the schema is at the latest migration version
        (FAIL if schema_migrations contains an unknown version — downgrade)
      • whether the post-commit hook is installed
      • whether the post-commit hook has been failing silently
      • last local tool activity marked successful; completion and wiring are unverified
      • inspect the existing database without applying migrations
      • whether SELVEDGE_LOG_LEVEL is set to a recognized value
      • last backup freshness (INFO ≤7d, WARN >7d, FAIL when no backups
        exist AND the events table has ≥10k rows)
      • last prune from .selvedge/prune.log (timestamp, rows pruned, threshold)
      • tool_calls table size (WARN above 100k rows — run `selvedge prune`)
      • stale decisions due for a revisit (INFO — run `selvedge stale`)

    \b
    Exit codes:
      0 — all PASS/INFO/WARN
      1 — any FAIL
    """
    checks = diagnostics_mod.run_checks(agent=agent)

    if as_json:
        click.echo(json.dumps({"checks": checks}, indent=2))
        sys.exit(1 if any(c["status"] == "FAIL" for c in checks) else 0)

    console.print("\n[bold]Selvedge doctor[/bold]\n")

    style_for = {
        "PASS": "[green]✓ PASS[/green]",
        "WARN": "[yellow]! WARN[/yellow]",
        "FAIL": "[red]✗ FAIL[/red]",
        "INFO": "[cyan]i INFO[/cyan]",
    }

    table = Table(box=box.SIMPLE_HEAD, show_header=True, header_style="bold")
    table.add_column("Check", style="bold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Detail", style="dim", overflow="fold")

    for c in checks:
        table.add_row(
            c["label"],
            style_for.get(c["status"], c["status"]),
            c["detail"],
        )
    console.print(table)

    fail_count = sum(1 for c in checks if c["status"] == "FAIL")
    warn_count = sum(1 for c in checks if c["status"] == "WARN")
    if fail_count:
        console.print(f"\n[red]{fail_count} check(s) failed.[/red]")
        sys.exit(1)
    if warn_count:
        console.print(f"\n[yellow]{warn_count} warning(s).[/yellow]")
    else:
        console.print("\n[green]All checks passed.[/green]")
    console.print()


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------


@cli.command()
@click.option(
    "--strict",
    is_flag=True,
    help="Treat should-warn checks as failures too.",
)
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def verify(strict, as_json):
    """Run correctness checks against the Selvedge store.

    \b
    Two tiers:
      must_fail   — SQLite corruption, schema mismatch, invariant violations
                    (empty entity_path, unknown change_type, bad timestamps)
      should_warn — soft signals (singleton changesets, events past the
                    backfill window with no git_commit)

    \b
    Exit codes:
      0 — clean, or only should-warn rows triggered
      1 — any must-fail row triggered (or any row triggered with --strict)

    Wire ``selvedge verify`` into CI without ``|| true`` on day one — the
    should-warn tier means transient soft signals don't break the build.
    Add ``--strict`` once your team is comfortable promoting them.
    """
    db_path = get_db_path()
    results = verify_mod.run_checks(db_path)
    code = verify_mod.exit_code(results, strict=strict)

    if as_json:
        # chain_manifest: the SEP-3004 §2.7 attestation manifest for the
        # tamper-evidence chain (v0.3.11). Every field a string, never null.
        from .chain import chain_manifest

        click.echo(
            json.dumps(
                {
                    "strict": strict,
                    "db_path": str(db_path),
                    "checks": [r.to_dict() for r in results],
                    "exit_code": code,
                    "chain_manifest": chain_manifest(),
                },
                indent=2,
            )
        )
        sys.exit(code)

    console.print(f"\n[bold]Selvedge verify[/bold]  [dim]{db_path}[/dim]\n")

    style_for = {
        "PASS": "[green]✓ PASS[/green]",
        "WARN": "[yellow]! WARN[/yellow]",
        "FAIL": "[red]✗ FAIL[/red]",
    }

    table = Table(box=box.SIMPLE_HEAD, show_header=True, header_style="bold")
    table.add_column("Check", style="bold")
    table.add_column("Tier", no_wrap=True, style="dim")
    table.add_column("Status", no_wrap=True)
    table.add_column("Detail", style="dim", overflow="fold")

    for r in results:
        table.add_row(
            r.id,
            r.tier,
            style_for.get(r.status, r.status),
            r.detail,
        )
    console.print(table)

    fail_count = sum(1 for r in results if r.status == "FAIL")
    warn_count = sum(1 for r in results if r.status == "WARN")

    if fail_count:
        console.print(f"\n[red]{fail_count} must-fail check(s) failed.[/red]")
    if warn_count:
        msg = f"[yellow]{warn_count} should-warn check(s).[/yellow]"
        if strict:
            msg += " [red](escalated by --strict)[/red]"
        console.print(f"\n{msg}")
    if not fail_count and not warn_count:
        console.print("\n[green]All checks passed.[/green]")
    console.print()
    sys.exit(code)


# ---------------------------------------------------------------------------
# backup
# ---------------------------------------------------------------------------


@cli.command()
@click.option(
    "--output",
    "-o",
    "output_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Destination file. Default: .selvedge/backups/selvedge-YYYYMMDD-HHMMSS.db",
)
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def backup(output_path, as_json):
    """Snapshot the Selvedge store via SQLite VACUUM INTO.

    \b
    Rotation: keeps the most recent 7 backups in ``.selvedge/backups/``.
    Custom ``--output`` destinations outside that directory are never
    pruned. Backups are kept out of git via ``.selvedge/backups/`` in
    the project ``.gitignore`` — appended by ``selvedge init`` (v0.3.5+)
    and by the first ``selvedge backup`` run on existing repos.
    """
    db_path = get_db_path()
    project_root = Path.cwd()

    # First-run gitignore hygiene for repos that initialized pre-v0.3.5.
    backup_mod.ensure_gitignore_entry(project_root)

    try:
        result = backup_mod.create_backup(db_path, output=output_path)
    except FileNotFoundError as exc:
        if as_json:
            click.echo(json.dumps({"error": str(exc)}))
        else:
            err_console.print(f"[red]{exc}[/red]")
        sys.exit(1)

    if as_json:
        click.echo(json.dumps(result.to_dict(), indent=2))
        return

    console.print(
        f"\n[bold green]✓ Backup written[/bold green]  "
        f"[dim]{result.output_path}[/dim]"
    )
    console.print(f"  Size:    [dim]{result.bytes_written:,} bytes[/dim]")
    if result.pruned:
        console.print(f"  Pruned:  [dim]{len(result.pruned)} older snapshot(s)[/dim]")
    console.print()


# ---------------------------------------------------------------------------
# prune
# ---------------------------------------------------------------------------


@cli.command()
@click.option(
    "--days",
    default=None,
    type=int,
    help=(
        "Delete tool_calls older than this many days. Defaults to "
        "retention_days_tool_calls from .selvedge/config.toml (90)."
    ),
)
@click.option(
    "--include-events",
    is_flag=True,
    help=(
        "ALSO delete change events older than retention_days_events. "
        "Requires confirmation AND SELVEDGE_DESTRUCTIVE=1."
    ),
)
@click.option(
    "--event-days",
    default=None,
    type=int,
    help=(
        "Events retention in days for --include-events. Defaults to "
        "retention_days_events from config (0 = never delete anything)."
    ),
)
@click.option("--yes", "-y", is_flag=True, help="Skip the confirmation prompt.")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def prune(days, include_events, event_days, yes, as_json):
    """Trim old rows. Telemetry by default; events only when asked twice.

    \b
    Retention comes from .selvedge/config.toml, overridable per-run:
      retention_days_tool_calls   default 90
      retention_days_events       default 0 (never delete)

    \b
    --include-events DELETES CAPTURED REASONING. It requires BOTH an
    interactive confirmation AND SELVEDGE_DESTRUCTIVE=1 in the
    environment. That is deliberate: --yes in a cron entry defeats a
    prompt, and a shell profile defeats an env var, but neither defeats
    both. Every events prune is recorded in .selvedge/prune.log.

    \b
    Examples:
      selvedge prune
      selvedge prune --days 30
      SELVEDGE_DESTRUCTIVE=1 selvedge prune --include-events --event-days 365
    """
    db_path = get_db_path()
    days = resolve_setting("retention_days_tool_calls", flag_value=days).value
    result = prune_mod.run_prune(db_path, days=days)

    events_result = None
    if include_events:
        events_result = _prune_events(db_path, event_days, yes, as_json)

    if as_json:
        payload = result.to_dict()
        payload["events"] = events_result.to_dict() if events_result else {}
        click.echo(json.dumps(payload, indent=2))
        return

    console.print(
        f"\n[bold green]✓ Pruned[/bold green] "
        f"[bold]{result.pruned}[/bold] tool_call row(s) older than "
        f"[bold]{result.days_threshold}[/bold] day(s)"
    )
    console.print(f"  Cutoff:  [dim]{result.cutoff}[/dim]")
    console.print(f"  Log:     [dim]{result.log_path}[/dim]")
    if events_result is not None:
        console.print(
            f"[bold red]✓ Deleted[/bold red] "
            f"[bold]{events_result.pruned}[/bold] change event(s) older than "
            f"[bold]{events_result.days_threshold}[/bold] day(s)"
        )
    console.print()


def _prune_events(db_path, event_days, yes, as_json):
    """The destructive half of `prune`. Both gates, then delete.

    Order matters: confirm first, then check the environment. A cron entry
    carrying `--yes` sails through the prompt and stops at the env gate with
    an explanation, which is exactly the footgun the two-gate rule exists for.
    """
    resolved_days = resolve_setting("retention_days_events", flag_value=event_days)
    event_days = resolved_days.value

    if event_days <= 0:
        err_console.print(
            "[yellow]--include-events had nothing to do:[/yellow] "
            f"retention_days_events is 0 (via {resolved_days.source}), which "
            "means never delete. Set it in .selvedge/config.toml or pass "
            "--event-days N."
        )
        return prune_mod.run_events_prune(db_path, days=0)

    storage = SelvedgeStorage(db_path)
    cutoff = prune_mod.compute_cutoff(event_days)
    doomed = storage.count_events_before(cutoff)

    if not yes and not as_json:
        console.print(
            f"\n[bold red]This deletes {doomed} change event(s)[/bold red] "
            f"older than {event_days} days — the reasoning behind them is not "
            "recoverable from git."
        )
        if not click.confirm("Delete them?", default=False):
            err_console.print("[yellow]aborted[/yellow]")
            sys.exit(1)

    try:
        return prune_mod.run_events_prune(db_path, days=event_days)
    except prune_mod.DestructiveNotPermitted as e:
        err_console.print(f"[red]error:[/red] {e}")
        sys.exit(2)


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------


def _project_tag(row: dict, *, shared: bool = False) -> str:
    """Whose decision a row is, when the store says. Shown without its label,
    one project's verdict reads as everyone's. ``shared`` marks missing labels."""
    project = row.get("project")
    if not project:
        return "  [dim]no project label[/dim]" if shared else ""
    return f"  [dim]project {_safe_markup(project)}[/dim]"


@cli.command()
@click.argument("entity_path")
@click.option("--limit", "-n", default=20, show_default=True, help="Number of entries")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def diff(entity_path, limit, as_json):
    """Show change history for an entity.

    \b
    Examples:
      selvedge diff users
      selvedge diff users.email
      selvedge diff src/auth.py::login
    """
    storage = get_storage()
    # Record on the shared coverage counter so `selvedge stats` and the
    # stale-decisions active-use signal see CLI reads too, mirroring the MCP
    # `diff` tool and the `prior-attempts` CLI command.
    storage.record_tool_call("diff", entity_path=entity_path, agent="cli")
    with storage._read_snapshot() as snapshot:
        rows = snapshot.get_entity_history(entity_path, limit)
        decision = snapshot.get_decision_status(entity_path)

    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return

    if not rows:
        console.print(f"[yellow]No history found for '{_safe_markup(entity_path)}'[/yellow]")
        return

    table = Table(
        title=f"History: {_safe_markup(entity_path)}",
        box=box.SIMPLE_HEAD,
        show_lines=True,
        header_style="bold",
    )
    table.add_column("Timestamp", style="dim", no_wrap=True)
    table.add_column("Change", style="green")
    table.add_column("Agent", style="magenta")
    table.add_column("Diff")
    table.add_column("Reasoning")

    for row in rows:
        change = row.get("change_type", "")
        if row.get("superseded_by"):
            change = f"{change} [dim](superseded)[/dim]"
        change += _project_tag(row)
        table.add_row(
            fmt_ts(row.get("timestamp", "")),
            change,
            _safe_markup(row.get("agent", "") or "—"),
            _safe_markup(row.get("diff", "") or "—"),
            _safe_markup(row.get("reasoning", "") or "—"),
        )
    console.print(table)

    # Derived decision state (v0.3.9.1) — the clear current-status line
    # under the trail.
    status_styles = {"reverted": "red", "reopened": "cyan", "active": "green"}
    style = status_styles.get(decision["status"], "dim")
    console.print(f"  [dim]Status[/dim]  [{style}]{_safe_markup(decision['status_line'])}[/{style}]\n")


# ---------------------------------------------------------------------------
# blame
# ---------------------------------------------------------------------------


@cli.command()
@click.argument("entity_path")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def blame(entity_path, as_json):
    """Show who last changed an entity and why.

    \b
    Examples:
      selvedge blame users.email
      selvedge blame api/v1/payments
    """
    storage = get_storage()
    # Record on the shared coverage counter (see the `diff` command) so a CLI
    # blame counts as active use of the entity for stale-decisions weighting.
    storage.record_tool_call("blame", entity_path=entity_path, agent="cli")
    # One shared presenter with the MCP tool, so "the two surfaces can't
    # diverge" is a property of the code rather than a comment above a
    # divergence. Carries the full BlameResult shape on a miss too.
    payload = blame_payload(storage, entity_path)
    row = payload

    if payload["error"]:
        # Under --json the miss must still be JSON on stdout. `console` is
        # stdout, so printing Rich markup here made `blame` the one command
        # in the CLI whose --json output didn't parse — on the miss case,
        # which is the common one, and which the shipped agent prompt tells
        # agents to reach for.
        if as_json:
            click.echo(json.dumps(payload, indent=2))
        else:
            console.print(f"[yellow]{_safe_markup(payload['error'])}[/yellow]")
        sys.exit(1)

    if as_json:
        click.echo(json.dumps(payload, indent=2))
        return

    console.print(f"\n[bold cyan]{_safe_markup(entity_path)}[/bold cyan]")
    console.print(f"  [dim]Changed[/dim]    {fmt_ts(row['timestamp'])}")
    console.print(f"  [dim]Type[/dim]       [green]{row['change_type']}[/green]")

    if row.get("entity_type"):
        console.print(f"  [dim]Entity[/dim]     {_safe_markup(row['entity_type'])}")
    if row.get("agent"):
        console.print(f"  [dim]Agent[/dim]      [magenta]{_safe_markup(row['agent'])}[/magenta]")
    if row.get("session_id"):
        console.print(f"  [dim]Session[/dim]    {_safe_markup(row['session_id'])}")
    if row.get("git_commit"):
        console.print(f"  [dim]Commit[/dim]     [yellow]{_safe_markup(row['git_commit'])}[/yellow]")
    if row.get("project"):
        console.print(f"  [dim]Project[/dim]    {_safe_markup(row['project'])}")
    if row.get("diff"):
        console.print(f"  [dim]Diff[/dim]       {_safe_markup(row['diff'])}")
    if row.get("constraint"):
        console.print(f"  [dim]Constraint[/dim] {_safe_markup(row['constraint'])}")
    if row.get("stale_when"):
        console.print(f"  [dim]Stale when[/dim] {_safe_markup(row['stale_when'])}")
    if row.get("supersedes"):
        console.print(f"  [dim]Supersedes[/dim] {_safe_markup(row['supersedes'][:8])}")
    reason, recorded = _reason_display(row.get("reasoning"))
    console.print("\n  [dim]Reasoning:[/dim]")
    _print_explanation(reason, left=4, dim=not recorded)

    # Derived decision state (v0.3.9.1) — the clear current-status line.
    decision = storage.get_decision_status(entity_path, project=row["project"] or "", exact=True)
    status_styles = {"reverted": "red", "reopened": "cyan", "active": "green"}
    style = status_styles.get(decision["status"], "dim")
    console.print(f"\n  [dim]Status[/dim]     [{style}]{_safe_markup(decision['status_line'])}[/{style}]")
    console.print()


# ---------------------------------------------------------------------------
# history
# ---------------------------------------------------------------------------


_SINCE_HELP = (
    "Since date or relative shorthand: 24h, 7d, 15m (minutes), 5mo (months), 1y. "
    "Note: 'm' is minutes, 'mo' is months. Unparseable values exit with an error."
)


@cli.command()
@click.option("--since", "-s", default="", help=_SINCE_HELP)
@click.option("--entity", "-e", default="", help="Filter to entity path prefix")
@click.option("--project", "-p", default="", help="Filter by project name")
@click.option("--changeset", "-c", default="", help="Filter to a specific changeset ID")
@click.option("--limit", "-n", default=50, show_default=True, help="Number of entries")
@click.option("--summarize", is_flag=True, help="Render a human-readable changelog grouped by session/changeset")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def history(since, entity, project, changeset, limit, summarize, as_json):
    """Browse change history across all entities.

    \b
    Examples:
      selvedge history
      selvedge history --since 7d
      selvedge history --since 24h --summarize
      selvedge history --entity users --since 30d
      selvedge history --project my-api
      selvedge history --changeset add-stripe-billing
    """
    resolved_since = resolve_since(since)
    rows = get_storage().get_history(
        since=resolved_since,
        entity_path=entity,
        project=project,
        changeset_id=changeset,
        limit=limit,
    )

    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return

    if summarize:
        render_summary(rows, since=since or "all time")
        return

    title_parts = ["History"]
    if entity:
        title_parts.append(entity)
    if changeset:
        title_parts.append(f"changeset:{changeset}")
    if since:
        title_parts.append(f"since {since}")

    render_events(rows, " · ".join(title_parts))


# ---------------------------------------------------------------------------
# changeset
# ---------------------------------------------------------------------------


@cli.command()
@click.argument("changeset_id", required=False, default="")
@click.option("--list", "list_all", is_flag=True, help="List all changesets")
@click.option("--project", "-p", default="", help="Filter by project")
@click.option("--since", "-s", default="", help=_SINCE_HELP)
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def changeset(changeset_id, list_all, project, since, as_json):
    """Show events in a changeset, or list all changesets.

    \b
    A changeset groups related changes from a single feature or task.
    Agents set changeset_id in log_change() to link related events together.

    \b
    Examples:
      selvedge changeset add-stripe-billing
      selvedge changeset --list
      selvedge changeset --list --since 7d
    """
    storage = get_storage()

    if list_all or not changeset_id:
        resolved_since = resolve_since(since)
        rows = storage.list_changesets(project=project, since=resolved_since)

        if as_json:
            click.echo(json.dumps(rows, indent=2))
            return

        if not rows:
            console.print("[yellow]No changesets found.[/yellow]")
            return

        table = Table(
            title="Changesets",
            box=box.SIMPLE_HEAD,
            show_lines=False,
            header_style="bold",
        )
        table.add_column("Changeset ID", style="cyan")
        table.add_column("Events", justify="right")
        table.add_column("First event", style="dim", no_wrap=True)
        table.add_column("Last event", style="dim", no_wrap=True)
        table.add_column("Project", style="dim")

        for row in rows:
            table.add_row(
                _safe_markup(row["changeset_id"]),
                str(row["event_count"]),
                fmt_ts(row["first_event"]),
                fmt_ts(row["last_event"]),
                _safe_markup(row.get("project") or "—"),
            )
        console.print(table)
        return

    # Shared with the MCP tool: an unknown changeset comes back as a
    # one-element error list, which is what lets a caller tell "unknown
    # changeset" from "changeset with no events". `--json` used to emit a
    # bare `[]` for both.
    rows = changeset_payload(storage, changeset_id)

    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return

    if len(rows) == 1 and rows[0].get("error"):
        console.print(f"[yellow]{_safe_markup(rows[0]['error'])}[/yellow]")
        return

    render_summary(rows)


# ---------------------------------------------------------------------------
# search
# ---------------------------------------------------------------------------


@cli.command()
@click.argument("query")
@click.option("--limit", "-n", default=20, show_default=True)
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def search(query, limit, as_json):
    """Full-text search across entity paths, diffs, and reasoning.

    \b
    Examples:
      selvedge search "billing"
      selvedge search "stripe"
      selvedge search "auth"
    """
    rows = get_storage().search(query, limit)

    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return

    render_events(rows, f'Search: "{query}"')


# ---------------------------------------------------------------------------
# prior-attempts (CLI parity for the prior_attempts MCP tool)
# ---------------------------------------------------------------------------


@cli.command("ledger")
@click.option("--entity", multiple=True, help="Exact entity or dotted subentity prefix; repeatable.")
@click.option("--limit", default=100, type=click.IntRange(1, 1000), show_default=True)
@click.option("--json", "as_json", is_flag=True, help="Emit the selected ledger and verification as JSON.")
def ledger_cmd(entity: tuple[str, ...], limit: int, as_json: bool) -> None:
    """Show recorded reasons, actors, and explicit revisions in a shared store."""
    import sqlite3

    from .ledger import read_ledger, render_ledger

    try:
        report = read_ledger(get_db_path(), list(entity), limit)
    except (sqlite3.Error, ValueError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    console.print(json.dumps(report, indent=2) if as_json else render_ledger(report), markup=False, highlight=False, soft_wrap=True)
    if not report["chain"]["intact"]:
        raise click.exceptions.Exit(1)


@cli.command("prior-attempts")
@click.argument("entity", required=False, default="")
@click.option(
    "--description",
    "-d",
    default="",
    help="Free-text description to match instead of an exact ENTITY.",
)
@click.option(
    "--fuzzy",
    "-f",
    "fuzzy",
    default="",
    help="Semantic query: also surface attempts on entities whose prior "
    "reasoning is SIMILAR to this text (catches renames like payment_token "
    "vs card_token). Needs the optional extra: pip install "
    '"selvedge[semantic]" + `selvedge index`; falls back to substring '
    "matching otherwise.",
)
@click.option(
    "--all",
    "show_all",
    is_flag=True,
    help="Widen recall to proximity_low (include still-active and far-apart reverts).",
)
@click.option(
    "--window",
    default="7d",
    show_default=True,
    help="Proximity window for the add→remove revert heuristic (e.g. 7d, 60m, or "
    "a plain integer of minutes).",
)
@click.option("--limit", "-n", default=20, type=click.IntRange(min=1), show_default=True, help="Number of results")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
@click.option("--json-report", is_flag=True, help="Versioned JSON report with query integrity and warnings, including no-match queries.")
def prior_attempts_cmd(entity, description, fuzzy, show_all, window, limit, as_json, json_report):
    """Show prior change attempts on an entity, each with an inferred outcome.

    \b
    A thin presenter over the same store the `prior_attempts` MCP tool reads,
    with shared recall semantics. --json preserves the legacy row keys and
    empty list without a chain check. --json-report opts into a versioned
    envelope with integrity and query metadata. Pass an ENTITY (exact, with
    `.`-prefix matching) OR
    --description for free-text mode; ENTITY wins if both are given.
    --fuzzy adds semantically similar records on top of either, clearly
    labeled (match_type="fuzzy" with a similarity score).

    \b
    Conservative by default: only the high-signal rows show — every recorded
    reject/revert as its own row (confidence "exact"), plus "tried, then
    reverted within the window" (inferred, proximity_high).
    An empty result is the normal, good answer (exit 0) — pass --all to widen
    recall.

    \b
    Examples:
      selvedge prior-attempts users.auth_token
      selvedge prior-attempts --description "sso token" --all
      selvedge prior-attempts users.card_token --fuzzy "tokenized payment credentials"
      selvedge prior-attempts src/auth.py::login --window 30d --json
    """
    if as_json and json_report:
        raise click.UsageError("--json and --json-report are mutually exclusive")
    if not entity and not description and not fuzzy:
        err_console.print(
            "[red]error:[/red] provide an ENTITY, --description, or --fuzzy"
        )
        sys.exit(2)

    try:
        window_minutes = parse_window_minutes(window)
    except ValueError as e:
        err_console.print(f"[red]error:[/red] {e}")
        sys.exit(2)

    min_confidence = "proximity_low" if show_all else "proximity_high"

    storage = get_storage()
    try:
        if json_report:
            report = prior_attempts_report(
                storage, entity_path=entity, description=description, fuzzy=fuzzy,
                min_confidence=min_confidence, window_minutes=window_minutes, limit=limit,
            )
            rows, notices = report["attempts"], report["warnings"]
        else:
            rows, notices = prior_attempts_payload(
                storage, entity_path=entity, description=description, fuzzy=fuzzy,
                min_confidence=min_confidence, window_minutes=window_minutes, limit=limit,
            )
    except Exception:
        storage.record_tool_call(
            "prior_attempts", entity_path=entity, agent="cli",
            success=False, error_msg="lookup_failed",
        )
        raise
    # Keep the same coverage counter as MCP, but acknowledge only a completed
    # lookup (a valid empty result counts). Argument errors exit before opening
    # the store; neither those nor lookup failures can satisfy the pre-edit hook.
    storage.record_tool_call("prior_attempts", entity_path=entity, agent="cli")
    for notice in notices:
        from rich.markup import escape

        # escape(): the hint contains "[semantic]", which Rich would
        # otherwise swallow as a markup tag.
        if notice.startswith("fuzzy matching unavailable"):
            err_console.print(f"[yellow]fuzzy unavailable:[/yellow] {escape(notice)}")
            err_console.print("[dim]falling back to substring matching[/dim]")
        else:
            err_console.print(escape(notice), style="yellow")

    if as_json or json_report:
        click.echo(json.dumps(report if json_report else rows, indent=2))
        return

    # The note row carries no attempt of its own — it's already on stderr.
    rows = [r for r in rows if r.get("match_type") != "note"]

    if not rows:
        target = entity or f'"{description or fuzzy}"'
        console.print(f"[green]No prior attempts found for {_safe_markup(target)}.[/green]")
        if not show_all:
            console.print(
                "[dim]Nothing clearly tried-and-reverted — pass [bold]--all[/bold] "
                "to widen recall.[/dim]"
            )
        return  # empty is the normal, good answer — exit 0

    label = entity or f'"{description or fuzzy}"'
    console.print(f"\n[bold]Prior attempts[/bold]  [dim]{_safe_markup(label)}[/dim]\n")
    outcome_styles = {
        "reverted": "red",
        "rejected": "red",
        "reopened": "cyan",
        "active": "yellow",
    }
    for r in rows:
        outcome = r.get("outcome", "")
        confidence = r.get("confidence", "")
        outcome_style = outcome_styles.get(outcome, "yellow")
        fuzzy_tag = (
            f"  [magenta]~fuzzy {r.get('similarity', 0.0):.2f}[/magenta]"
            if r.get("match_type") == "fuzzy"
            else ""
        )
        console.print(
            f"  [dim]{fmt_ts(r.get('timestamp', ''))}[/dim]  "
            f"[cyan]{_safe_markup(r.get('entity_path', ''))}[/cyan]  "
            f"[green]{_safe_markup(r.get('change_type', ''))}[/green]  "
            f"[{outcome_style}]{outcome}[/{outcome_style}]  "
            f"[dim]({confidence})[/dim]{_project_tag(r)}{fuzzy_tag}"
        )
        # The trail, one line per step: tried → reverted → re-opened. A
        # standalone verdict carries its own rationale: label it rejected
        # or reverted without inventing an earlier locally recorded attempt.
        # Empty recorded reasoning is valid;
        # show the stand-in rather than omitting the step.
        standalone_verdict = r.get("change_type") in ("reject", "revert")
        reason, recorded = _reason_display(r.get("reasoning"))
        verb = {"reject": "rejected", "revert": "reverted"}.get(
            r.get("change_type", ""), "tried"
        )
        _print_explanation(
            reason, left=4, prefix=_TRAIL_PREFIXES[verb], dim=not recorded
        )
        if outcome in ("reverted", "reopened") and not (
            # A standalone verdict's outcome_reasoning IS its own
            # reasoning — already printed above, don't repeat it.
            standalone_verdict and r.get("outcome_reasoning") == r.get("reasoning")
        ):
            reverted_text, reverted_recorded = _reason_display(
                r.get("outcome_reasoning")
            )
            _print_explanation(
                reverted_text,
                left=4,
                prefix=_TRAIL_PREFIXES["reverted"],
                dim=not reverted_recorded,
            )
        if outcome == "reopened":
            reopened_text, reopened_recorded = _reason_display(
                r.get("supersede_reasoning")
            )
            _print_explanation(
                reopened_text,
                left=4,
                prefix=_TRAIL_PREFIXES["reopened"],
                dim=not reopened_recorded,
            )
        console.print()

    # One clear current-status line per distinct entity and project.
    statuses = {
        (r["entity_path"], r.get("project", "")): r.get("current_status", "") for r in rows
    }
    owners = Counter(path for path, _ in statuses)
    status_styles = {"reverted": "red", "reopened": "cyan", "active": "green"}
    for (path, label), status in sorted(statuses.items()):
        if not status:
            continue
        style = status_styles.get(status, "dim")
        console.print(
            f"  [bold]current status[/bold]  [cyan]{_safe_markup(path)}[/cyan]  "
            f"[{style}]{_safe_markup(status)}[/{style}]"
            f"{_project_tag({'project': label}, shared=owners[path] > 1)}"
        )
    console.print()


# ---------------------------------------------------------------------------
# index (optional semantic embeddings — v0.3.9.1)
# ---------------------------------------------------------------------------


@cli.command("index")
@click.option(
    "--model",
    "model_name",
    default="",
    help="model2vec model to embed with (default: minishlab/potion-base-8M).",
)
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def index_cmd(model_name, as_json):
    """Build or update the semantic embeddings index over reasoning text.

    \b
    Powers `selvedge prior-attempts --fuzzy` — recall that survives renames
    (payment_token vs card_token). Requires the optional extra:

        pip install "selvedge[semantic]"

    \b
    Incremental: only new or changed reasoning is re-embedded, so re-running
    after a work session is cheap. The FIRST run downloads the embedding
    model (~30 MB, cached); indexing and querying are fully local after
    that. The core store is untouched — embeddings live in their own table,
    and nothing in Selvedge's write/read paths depends on it.
    """
    from . import semantic

    if not semantic.is_available():
        from rich.markup import escape

        # escape(): the hint contains "[semantic]", which Rich would
        # otherwise swallow as a markup tag.
        err_console.print(f"[yellow]{escape(semantic.INSTALL_HINT)}[/yellow]")
        sys.exit(1)

    kwargs = {"model_name": model_name} if model_name else {}
    report = semantic.build_index(get_storage(), **kwargs)

    if as_json:
        click.echo(json.dumps(report, indent=2))
        return

    console.print(
        f"[green]✓[/green] Semantic index up to date  "
        f"[dim]model: {report['model']}[/dim]"
    )
    console.print(
        f"  [bold]{report['indexed']}[/bold] embedded, "
        f"[dim]{report['skipped']} unchanged, "
        f"{report['total_indexed']} total in index[/dim]"
    )


# ---------------------------------------------------------------------------
# stale (dated decisions due for a revisit — v0.3.8)
# ---------------------------------------------------------------------------


@cli.command("stale")
@click.option("--entity", "-e", default="", help="Filter to an entity or path prefix")
@click.option("--project", "-p", default="", help="Filter by project name")
@click.option(
    "--agent",
    "-a",
    default="",
    help="Filter to the agent that logged the decision",
)
@click.option("--limit", "-n", default=20, show_default=True, help="Number of results")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def stale_cmd(entity, project, agent, limit, as_json):
    """Show decisions now due for a revisit.

    \b
    Three surfacing rules (see the `flag` field):
      expired           — the decision's `expires_when` condition fired
                          (v0.3.11), evaluated locally: date passed, the
                          named entity changed, or the named dependency
                          reached the version. `expired_pattern` names the
                          grammar kind that fired.
      revisit_due       — `revisit_after` has passed AND the entity is still
                          live (recently queried, or its changeset kept
                          moving). Pure age never surfaces, so an
                          old-but-correct decision nobody touches won't nag.
      review_suggested  — a later change event keyword-matched the decision's
                          `stale_when` condition (v0.3.9.1). Surfacing only —
                          follow up with `selvedge supersede` if the
                          condition really was triggered.
      manual_review     — a `library:` expires_when whose dependency isn't
                          locally observable; presented for a human rather
                          than guessed at. (`manual:LABEL` never auto-fires.)
    `--json` is built for cron / Slack / digest jobs.

    \b
    Examples:
      selvedge stale
      selvedge stale --entity users --json
      selvedge stale --project my-api --agent claude-code
    """
    storage = get_storage()
    rows = storage.get_stale_decisions(
        entity_path=entity, project=project, agent=agent, limit=limit
    )

    if as_json:
        click.echo(json.dumps(rows, indent=2))
        return

    if not rows:
        console.print("[green]No decisions are due for a revisit.[/green]")
        console.print(
            "[dim]Decisions surface here once their [bold]revisit_after[/bold] "
            "passes and the entity is still in active use, or when a "
            "[bold]stale_when[/bold] / [bold]expires_when[/bold] condition "
            "fires.[/dim]"
        )
        return

    table = Table(
        title="Decisions due for revisit",
        box=box.SIMPLE_HEAD,
        show_lines=False,
        header_style="bold",
    )
    # No "Logged" column — with the Flag column added (v0.3.9.1) it pushed
    # the table past 80 cols and Rich truncated the entity paths, which are
    # the one thing this view must always show. The due date carries the
    # relevant time signal.
    table.add_column("Entity", style="bold cyan", overflow="fold")
    table.add_column("Change", style="green")
    table.add_column("Flag", no_wrap=True)
    table.add_column("Due", style="dim", no_wrap=True)
    table.add_column("Overdue", justify="right")
    table.add_column("Why", overflow="fold")
    for r in rows:
        flag = r.get("flag", "revisit_due")
        flag_cell = {
            "expired": "[red]expired[/red]",
            "review_suggested": "[yellow]review[/yellow]",
            "manual_review": "[magenta]manual[/magenta]",
        }.get(flag, "[red]due[/red]")
        overdue = f"{r.get('days_overdue', 0)}d" if r.get("revisit_due") else "—"
        table.add_row(
            f"{r.get('entity_path', '')}\n{_project_tag(r)}".rstrip(),
            r.get("change_type", ""),
            flag_cell,
            fmt_ts(r.get("revisit_due", "")),
            overdue,
            r.get("stale_reason", ""),
        )
    console.print(table)
    console.print()


# ---------------------------------------------------------------------------
# stats (tool-call coverage)
# ---------------------------------------------------------------------------


@cli.command()
@click.option("--since", "-s", default="", help=_SINCE_HELP)
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def stats(since, as_json):
    """Show MCP tool call statistics and log_change coverage.

    \b
    The coverage ratio tells you how often agents are actually calling
    log_change relative to total tool invocations. A low ratio suggests
    agents are querying history but not logging new changes.

    \b
    Examples:
      selvedge stats
      selvedge stats --since 7d
    """
    resolved_since = resolve_since(since)
    storage = get_storage()
    data = storage.get_tool_stats(since=resolved_since)
    # Truncated-event count (v0.3.10). Surfaced here rather than only in the
    # write-time warning so the pattern is visible after the fact — an agent
    # that consistently logs oversized reasoning shows up as a rising number,
    # not as a warning nobody was watching.
    data["truncated_events"] = storage.count_truncated()

    if as_json:
        click.echo(json.dumps(data, indent=2))
        return

    total = data["total_calls"]
    log_calls = data["log_change_calls"]
    ratio = data["log_change_ratio"]

    period = f" (since {since})" if since else ""
    console.print(f"\n[bold]Selvedge tool call stats[/bold]{period}\n")

    if data["truncated_events"]:
        console.print(
            f"  [yellow]{data['truncated_events']} event(s) truncated[/yellow] "
            "[dim]— raise diff_bytes / reasoning_bytes in .selvedge/config.toml, "
            "or log more concisely[/dim]"
        )

    if total == 0:
        console.print("  [dim]No tool calls recorded yet.[/dim]")
        console.print("  [dim]Tool call tracking starts once the MCP server is connected.[/dim]\n")
        return

    # Coverage bar
    bar_width = 30
    filled = int(ratio * bar_width)
    bar = "[green]" + "█" * filled + "[/green]" + "[dim]" + "░" * (bar_width - filled) + "[/dim]"
    coverage_color = "green" if ratio >= 0.2 else "yellow" if ratio >= 0.1 else "red"
    console.print(f"  log_change coverage  {bar}  [{coverage_color}]{ratio:.0%}[/{coverage_color}]")
    console.print(f"  [dim]{log_calls} log_change calls out of {total} total[/dim]\n")

    # Per-tool breakdown
    table = Table(box=box.SIMPLE_HEAD, show_header=True, header_style="bold")
    table.add_column("Tool", style="cyan")
    table.add_column("Calls", justify="right")
    table.add_column("Share", justify="right", style="dim")

    for tool_name, count in data["by_tool"].items():
        share = f"{count/total:.0%}"
        style = "bold" if tool_name == "log_change" else ""
        table.add_row(tool_name, str(count), share, style=style)

    console.print(table)

    # Per-agent breakdown — surfaces the case where one agent is
    # well-instrumented but another isn't logging changes.
    by_agent = data.get("by_agent") or {}
    if by_agent:
        agent_table = Table(
            box=box.SIMPLE_HEAD, show_header=True, header_style="bold"
        )
        agent_table.add_column("Agent", style="magenta")
        agent_table.add_column("Calls", justify="right")
        agent_table.add_column("log_change", justify="right")
        agent_table.add_column("Coverage", justify="right")
        for agent_name, breakdown in by_agent.items():
            agent_total = int(breakdown["total"])
            agent_log = int(breakdown["log_change"])
            agent_ratio = float(breakdown["ratio"])
            color = (
                "green" if agent_ratio >= 0.2
                else "yellow" if agent_ratio >= 0.1
                else "red"
            )
            agent_table.add_row(
                agent_name,
                str(agent_total),
                str(agent_log),
                f"[{color}]{agent_ratio:.0%}[/{color}]",
            )
        console.print(agent_table)

    # Reasoning quality — count of stored events whose reasoning fails
    # the validator. A non-zero value means the agent saw a warning at
    # log time and shipped the event anyway.
    missing = data.get("missing_reasoning", 0)
    if missing:
        console.print(
            f"  [yellow]{missing}[/yellow] event(s) with low-quality reasoning  "
            "[dim](empty, too short, or generic placeholder)[/dim]\n"
        )

    # Recent calls
    if data.get("recent"):
        console.print("  [bold]Recent tool calls[/bold]")
        for call in data["recent"][:5]:
            entity = f"  [cyan]{call['entity_path']}[/cyan]" if call.get("entity_path") else ""
            status = "[green]✓[/green]" if call.get("success") else "[red]✗[/red]"
            agent_str = (
                f"  [magenta dim]{call['agent']}[/magenta dim]"
                if call.get("agent") else ""
            )
            console.print(
                f"    {status}  [dim]{fmt_ts(call['timestamp'])}[/dim]  "
                f"[magenta]{call['tool_name']}[/magenta]{entity}{agent_str}"
            )
    console.print()


# ---------------------------------------------------------------------------
# log (manual entry)
# ---------------------------------------------------------------------------


_CHANGE_TYPE_CHOICES = [ct.value for ct in ChangeType]


@cli.command()
@click.argument("entity_path")
@click.argument(
    "change_type",
    type=click.Choice(_CHANGE_TYPE_CHOICES, case_sensitive=False),
    metavar="CHANGE_TYPE",
)
@click.option("--diff", "-d", "diff_text", default="", help="The change diff or description")
@click.option("--reasoning", "-r", default="", help="Why the change was made")
@click.option("--entity-type", default="other", help="Entity type (column, table, file, ...)")
@click.option("--agent", default="", help="Agent or author name")
@click.option("--commit", default="", help="Git commit hash")
@click.option("--project", default="", help="Project name")
@click.option("--changeset", "-c", default="", help="Changeset ID to group related changes")
@click.option(
    "--revisit-after",
    default="",
    help="Revisit date for an architectural decision: an ISO date or a relative "
    "offset from now (e.g. '90d', '6mo'). Surfaced later by `selvedge stale`.",
)
@click.option(
    "--expires-when",
    default="",
    help="Machine-checkable expiry condition (closed grammar, validated): "
    "'library:NAME>=VERSION', 'entity:PATH:changes', 'date:ISO', or "
    "'manual:LABEL'. `selvedge stale` evaluates it locally and flags "
    "'expired' with the pattern that fired.",
)
@click.option(
    "--rename-from",
    default="",
    help="Old path when CHANGE_TYPE is 'rename'; ENTITY_PATH is the new path. "
    "Records the dual-event rename pattern (rename on old + create on new).",
)
@click.option(
    "--constraint",
    default="",
    help="The testable principle behind this decision, kept queryable "
    "(e.g. 'card data in our own DB = PCI scope').",
)
@click.option(
    "--stale-when",
    default="",
    help="What would invalidate this decision, as a short phrase "
    "(e.g. 'payment provider changed'). `selvedge stale` matches it against "
    "later events and flags 'review suggested'.",
)
@click.option(
    "--supersedes",
    default="",
    help="Event id this change overrides. Only valid with CHANGE_TYPE "
    "'supersede'; empty auto-links the entity's latest removal event "
    "(remove/delete/index_remove/revert/reject). "
    "Prefer `selvedge supersede` for the guided flow.",
)
def log(entity_path, change_type, diff_text, reasoning, entity_type, agent, commit, project, changeset, revisit_after, expires_when, rename_from, constraint, stale_when, supersedes):
    """Manually log a change event.

    \b
    CHANGE_TYPE must be one of:
      add, remove, modify, rename, retype, create, delete,
      index_add, index_remove, migrate, revert, reject, supersede

    \b
    Examples:
      selvedge log users.email add --reasoning "Added for auth"
      selvedge log src/auth.py modify --diff "Updated login logic" --agent "me"
      selvedge log payments.amount add --changeset add-stripe-billing
      selvedge log users table add --revisit-after 90d --reasoning "..."
      selvedge log src/auth/session.py::login rename --rename-from src/auth.py::login
    """
    if rename_from and change_type != "rename":
        err_console.print(
            "[red]error:[/red] --rename-from is only valid with CHANGE_TYPE 'rename'"
        )
        sys.exit(2)
    if supersedes and change_type != "supersede":
        err_console.print(
            "[red]error:[/red] --supersedes is only valid with CHANGE_TYPE 'supersede'"
        )
        sys.exit(2)

    # Normalize --revisit-after with the same grammar as --since (relative
    # offsets preserved, absolute dates canonicalized), and validate
    # --expires-when against the closed grammar (v0.3.11), before either
    # reaches storage.
    try:
        normalized_revisit = normalize_revisit_after(revisit_after)
        normalized_expires = validate_expires_when(expires_when)
    except ValueError as e:
        err_console.print(f"[red]error:[/red] {_safe_markup(e)}")
        sys.exit(2)

    # Size bounds + secret-shape check, shared with the MCP write path so
    # the two can't drift. Runs before the write, so what gets stored is what
    # the warnings describe.
    diff_text, reasoning, limit_warnings = apply_event_limits(diff_text, reasoning)
    decision_warnings = check_decision_field_secrets(constraint, stale_when)

    storage = get_storage()
    # Record on the shared coverage counter, mirroring the MCP `log_change`
    # tool. Without this `selvedge stats` counted CLI *reads* in the
    # denominator but no CLI *writes* in the numerator, so a correctly-logged
    # CLI workflow reported 0% log_change coverage and the report advised the
    # user to do the very thing they had just done.
    storage.record_tool_call("log_change", entity_path=entity_path, agent=agent or "cli")
    try:
        if rename_from:
            events = storage.log_rename(
                old_path=rename_from,
                new_path=entity_path,
                entity_type=entity_type,
                diff=diff_text,
                reasoning=reasoning,
                agent=agent,
                git_commit=commit,
                project=project,
                changeset_id=changeset,
                revisit_after=normalized_revisit,
                expires_when=normalized_expires,
                constraint=constraint,
                stale_when=stale_when,
            )
            stored = events[-1]
        elif change_type == "supersede":
            # Route through the supersede writer so the link to the prior
            # reverted event is validated/auto-resolved in one place — same
            # path the MCP log_change tool takes.
            stored = storage.log_supersede(
                entity_path,
                diff=diff_text,
                reasoning=reasoning,
                constraint=constraint,
                stale_when=stale_when,
                revisit_after=normalized_revisit,
                expires_when=normalized_expires,
                supersedes=supersedes,
                agent=agent,
                git_commit=commit,
                project=project,
                changeset_id=changeset,
            )
        else:
            event = ChangeEvent(
                entity_path=entity_path,
                change_type=change_type,
                diff=diff_text,
                entity_type=entity_type,
                reasoning=reasoning,
                agent=agent,
                git_commit=commit,
                project=project,
                changeset_id=changeset,
                revisit_after=normalized_revisit,
                expires_when=normalized_expires,
                constraint=constraint,
                stale_when=stale_when,
            )
            stored = storage.log_event(event)
    except ValueError as e:
        err_console.print(f"[red]error:[/red] {_safe_markup(e)}")
        sys.exit(2)

    # Entity paths, changeset ids and prior event ids can contain user data. The
    # event is already stored here, so a MarkupError on the success line would
    # exit nonzero after a committed write and invite a duplicate retry.
    suffix = f"  [dim]changeset:{_safe_markup(stored.changeset_id)}[/dim]" if stored.changeset_id else ""
    if rename_from:
        console.print(
            f"[green]✓[/green] Renamed [bold]{_safe_markup(rename_from)}[/bold] → "
            f"[bold]{_safe_markup(stored.entity_path)}[/bold]  [dim]{_safe_markup(stored.id[:8])}[/dim]{suffix}"
        )
    elif change_type == "supersede":
        console.print(
            f"[green]✓[/green] Superseded [dim]{_safe_markup(stored.supersedes[:8])}[/dim] on "
            f"[bold]{_safe_markup(stored.entity_path)}[/bold] — decision re-opened  "
            f"[dim]{_safe_markup(stored.id[:8])}[/dim]{suffix}"
        )
    else:
        console.print(
            f"[green]✓[/green] Logged [bold]{_safe_markup(stored.entity_path)}[/bold] ({_safe_markup(change_type)})  "
            f"[dim]{_safe_markup(stored.id[:8])}[/dim]{suffix}"
        )

    # Surface reasoning-quality + entity-path-shape + revisit-date warnings so
    # manual entries get the same nudges that agent-driven log_change calls do.
    warnings = list(limit_warnings)
    warnings += decision_warnings
    warnings += check_reasoning_quality(reasoning)
    warnings += check_reject_reasoning(stored.change_type, reasoning)
    warnings += check_entity_path_shape(stored.entity_path, stored.entity_type)
    warnings += check_revisit_nudge(
        stored.change_type, stored.entity_type, stored.revisit_after
    )
    warnings += check_invalidation_capture_nudge(
        stored.change_type, stored.stale_when, stored.expires_when
    )
    for warning in warnings:
        err_console.print(f"[yellow]warning:[/yellow] {_safe_markup(warning)}")


# ---------------------------------------------------------------------------
# supersede (re-open a reverted decision, v0.3.9.1)
# ---------------------------------------------------------------------------


@cli.command("supersede")
@click.argument("entity_path")
@click.option(
    "--reasoning",
    "-r",
    required=True,
    help="Why the reverted decision no longer stands — what changed in the world.",
)
@click.option(
    "--diff",
    "-d",
    "diff_text",
    default="",
    help="The change diff or description — e.g. the migration that re-applies "
    "the decision. Same semantics as `selvedge log --diff`.",
)
@click.option(
    "--constraint",
    default="",
    help="The (now-lifted or new) testable principle, kept queryable.",
)
@click.option(
    "--stale-when",
    default="",
    help="What would invalidate THIS new verdict, for future stale-checking.",
)
@click.option(
    "--expires-when",
    default="",
    help="Machine-checkable expiry condition for the new verdict (closed "
    "grammar, validated): 'library:NAME>=VERSION', 'entity:PATH:changes', "
    "'date:ISO', or 'manual:LABEL'. `selvedge stale` evaluates it locally. "
    "Same semantics as `selvedge log --expires-when`.",
)
@click.option(
    "--revisit-after",
    default="",
    help="Revisit date for the re-opened decision: an ISO date or a relative "
    "offset from now (e.g. '90d', '6mo'). Surfaced later by `selvedge stale`. "
    "Same semantics as `selvedge log --revisit-after`.",
)
@click.option(
    "--supersedes",
    default="",
    help="Explicit event id to override. Default: the entity's most recent "
    "removal event (remove/delete/index_remove/revert/reject).",
)
@click.option("--agent", default="", help="Agent or author name")
@click.option("--commit", default="", help="Git commit hash")
@click.option("--project", default="", help="Project name")
@click.option("--changeset", "-c", default="", help="Changeset ID to group related changes")
@click.option("--json", "as_json", is_flag=True, help="Output the stored event as JSON")
def supersede_cmd(entity_path, reasoning, diff_text, constraint, stale_when, expires_when, revisit_after, supersedes, agent, commit, project, changeset, as_json):
    """Re-open a reverted decision — append-only, never rewrites history.

    \b
    A reverted decision is not a permanent ban: when the constraint that
    killed it no longer holds (provider changed, requirement dropped, scale
    tipped), record a supersede. Selvedge logs a new change event of type
    'supersede' linking the prior reverted event; prior-attempts / blame /
    diff then read the full trail: tried → reverted → re-opened.

    \b
    A supersede is a change like any other: --diff records the migration or
    change text that re-applies the decision, and --revisit-after dates the
    re-opened verdict for `selvedge stale` — both with the same semantics as
    `selvedge log`.

    \b
    There is deliberately no automatic un-retiring — this command IS the
    explicit re-open step.

    \b
    Examples:
      selvedge supersede payments.card_token -r "Provider now vaults cards — PCI constraint gone."
      selvedge supersede users.sso_token -r "..." --constraint "tokens must be short-lived"
      selvedge supersede users.sso_token -r "..." --supersedes 3fa2b1c0-...
      selvedge supersede pay.token -r "..." -d "ALTER TABLE pay ADD COLUMN token TEXT;" --revisit-after 180d
    """
    # Normalize --revisit-after with the same grammar as `selvedge log`
    # (relative offsets preserved, absolute dates canonicalized) and validate
    # --expires-when against the closed grammar before either reaches
    # storage — flag parity with the log command's supersede branch (#31).
    try:
        normalized_revisit = normalize_revisit_after(revisit_after)
        normalized_expires = validate_expires_when(expires_when)
    except ValueError as e:
        err_console.print(f"[red]error:[/red] {e}")
        sys.exit(2)

    # Size bounds + secret-shape check, shared with the `selvedge log` and MCP
    # write paths so the guided flow can't drift from the raw one.
    diff_text, reasoning, limit_warnings = apply_event_limits(diff_text, reasoning)
    decision_warnings = check_decision_field_secrets(constraint, stale_when)

    storage = get_storage()
    storage.record_tool_call("log_change", entity_path=entity_path, agent=agent or "cli")
    try:
        stored = storage.log_supersede(
            entity_path,
            diff=diff_text,
            reasoning=reasoning,
            constraint=constraint,
            stale_when=stale_when,
            revisit_after=normalized_revisit,
            expires_when=normalized_expires,
            supersedes=supersedes,
            agent=agent,
            git_commit=commit,
            project=project,
            changeset_id=changeset,
        )
    except ValueError as e:
        err_console.print(f"[red]error:[/red] {e}")
        sys.exit(2)

    decision = storage.get_decision_status(stored.entity_path, project=stored.project)

    # The new advisory also applies to JSON mode without altering stdout or
    # the legacy warnings suppressed by that mode.
    for warning in decision_warnings:
        err_console.print(f"[yellow]warning:[/yellow] {_safe_markup(warning)}")

    if as_json:
        click.echo(
            json.dumps(
                {
                    **stored.to_dict(),
                    "status": decision["status"],
                    "status_line": decision["status_line"],
                },
                indent=2,
            )
        )
        return

    console.print(
        f"[green]✓[/green] Superseded [dim]{_safe_markup(stored.supersedes[:8])}[/dim] on "
        f"[bold]{_safe_markup(stored.entity_path)}[/bold]  "
        f"[dim]{_safe_markup(stored.id[:8])}[/dim]"
    )
    console.print(f"  [dim]Status[/dim]  [green]{_safe_markup(decision['status_line'])}[/green]")

    for warning in [*limit_warnings, *check_reasoning_quality(reasoning)]:
        err_console.print(f"[yellow]warning:[/yellow] {warning}")


# ---------------------------------------------------------------------------
# migrate-paths
# ---------------------------------------------------------------------------


@cli.command("migrate-paths")
@click.option(
    "--apply",
    "apply_changes",
    is_flag=True,
    help="Write the re-canonicalized paths. Without this flag it's a dry run "
    "(the default) — nothing is written.",
)
@click.option(
    "--agent",
    default="",
    help="Label this migration run with an agent/author name in the audit row.",
)
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def migrate_paths(apply_changes, agent, as_json):
    """Re-canonicalize stored entity paths (one-shot backfill).

    \b
    DRY RUN IS THE DEFAULT — nothing is written until you pass --apply.
    A dry run prints:
      • how many rows would be rewritten (old path → canonical path), and
      • a COLLISIONS report: distinct pre-canonicalization paths that would
        converge to the same canonical value — i.e. histories that --apply
        would MERGE. Inspect these before applying.

    \b
    Idempotent: re-running after --apply rewrites nothing. Each --apply run
    records one audit row in the path_migrations table (visible to doctor).
    """
    storage = get_storage()
    report = storage.recanonicalize_paths(apply=apply_changes, agent=agent)

    if as_json:
        click.echo(json.dumps(report, indent=2))
        return

    mode = "apply" if report["applied"] else "dry run"
    console.print(f"\n[bold]Selvedge migrate-paths[/bold] [dim]({mode})[/dim]\n")

    rewrites = report["rewrites"]
    collisions = report["collisions"]

    if not rewrites:
        console.print(
            f"[green]✓[/green] All {report['rows_scanned']} entity path(s) are "
            "already canonical — nothing to migrate."
        )
        console.print()
        return

    # Planned / performed rewrites.
    verb = "Rewrote" if report["applied"] else "Would rewrite"
    console.print(
        f"{verb} [bold]{len(rewrites)}[/bold] of {report['rows_scanned']} "
        "row(s):\n"
    )
    table = Table(box=box.SIMPLE_HEAD, show_header=True, header_style="bold")
    table.add_column("id", style="dim", no_wrap=True)
    table.add_column("from")
    table.add_column("→", no_wrap=True)
    table.add_column("to", style="green")
    _DISPLAY_CAP = 50
    for rw in rewrites[:_DISPLAY_CAP]:
        table.add_row(rw["id"][:8], rw["from"], "→", rw["to"])
    console.print(table)
    if len(rewrites) > _DISPLAY_CAP:
        console.print(f"[dim]… and {len(rewrites) - _DISPLAY_CAP} more[/dim]")

    # Collisions report — the safety surface.
    if collisions:
        console.print(
            f"\n[yellow]! {len(collisions)} collision(s)[/yellow] — distinct "
            "paths that converge to the same canonical value. Applying "
            "[bold]merges[/bold] their histories:\n"
        )
        ctable = Table(box=box.SIMPLE_HEAD, show_header=True, header_style="bold")
        ctable.add_column("canonical", style="bold")
        ctable.add_column("merged from")
        for c in collisions:
            ctable.add_row(c["canonical"], "  +  ".join(c["paths"]))
        console.print(ctable)

    if report["applied"]:
        console.print(
            f"\n[green]✓[/green] Applied. Rewrote {report['rows_rewritten']} "
            "row(s); audit row recorded in path_migrations."
        )
    else:
        console.print(
            "\n[dim]Dry run — pass [bold]--apply[/bold] to write these "
            "changes.[/dim]"
        )
    console.print()


# ---------------------------------------------------------------------------
# install-hook
# ---------------------------------------------------------------------------

_HOOK_SCRIPT = """\
#!/bin/sh
# Selvedge post-commit hook
# Backfills git_commit on Selvedge events logged during this session.
# Installed by: selvedge install-hook
_selvedge_log_failure() {
    _root="$(git rev-parse --show-toplevel 2>/dev/null)"
    if [ -n "$_root" ] && [ -d "$_root/.selvedge" ]; then
        printf '%sZ\\t%s\\n' "$(date -u +%Y-%m-%dT%H:%M:%S)" "$1" \\
            >> "$_root/.selvedge/hook.log"
    fi
}
if ! command -v selvedge >/dev/null 2>&1; then
    # Most common silent-fail mode: git launches a shell with a stripped
    # PATH (especially under macOS GUI clients) and `selvedge` isn't on it.
    # Without this log line, the symptom is just "git_commit values stopped
    # landing" with no breadcrumb to follow.
    _selvedge_log_failure "selvedge command not on PATH"
    exit 0
fi
_selvedge_err=$(selvedge backfill-commit \\
    --hash "$(git rev-parse HEAD)" --quiet 2>&1) || \\
    _selvedge_log_failure "backfill-commit failed: $_selvedge_err"
"""

# The post-commit marker lives in `selvedge.diagnostics`: the doctor check
# reads it and this command writes it, so there is exactly one definition.


@cli.command("install-hook")
@click.option("--path", "-p", default=".", help="Project root (default: current directory)")
@click.option("--window", default=60, show_default=True,
              help="Minutes back to search for events to backfill")
def install_hook(path, window):
    """Install a git post-commit hook that auto-backfills git_commit.

    \b
    After every `git commit`, the hook runs `selvedge backfill-commit`
    which finds events logged in the last N minutes with no git_commit
    and stamps them with the new commit hash.

    \b
    The default window is 60 minutes — wide enough that a long agent
    session won't lose its events when the user finally commits.

    \b
    If a post-commit hook already exists, the Selvedge block is appended
    rather than overwriting the existing script.

    \b
    Examples:
      selvedge install-hook
      selvedge install-hook --window 120
    """
    root = Path(path).resolve()
    git_dir = root / ".git"
    if not git_dir.exists():
        err_console.print(f"[red]error:[/red] no .git directory found at {root}")
        err_console.print("run this command from inside a git repository")
        sys.exit(1)

    hooks_dir = git_dir / "hooks"
    hooks_dir.mkdir(exist_ok=True)
    hook_path = hooks_dir / "post-commit"

    if hook_path.exists():
        existing = hook_path.read_text()
        if diagnostics_mod.HOOK_MARKER in existing:
            console.print("[yellow]Selvedge hook already installed.[/yellow]")
            console.print(f"  [dim]{hook_path}[/dim]")
            return
        # Append to existing hook
        updated = existing.rstrip("\n") + "\n\n" + _HOOK_SCRIPT
        hook_path.write_text(updated)
        console.print("[green]✓[/green] Appended Selvedge hook to existing post-commit")
    else:
        hook_path.write_text(_HOOK_SCRIPT)
        console.print("[green]✓[/green] Installed post-commit hook")

    hook_path.chmod(0o755)
    console.print(f"  [dim]{hook_path}[/dim]")
    console.print()
    console.print(
        "  After each [bold]git commit[/bold], Selvedge will automatically backfill\n"
        f"  [bold]git_commit[/bold] on events logged in the last [bold]{window}[/bold] minutes."
    )


# ---------------------------------------------------------------------------
# backfill-commit  (called by the git hook, also usable directly)
# ---------------------------------------------------------------------------


@cli.command("backfill-commit")
@click.option("--hash", "commit_hash", required=True, help="Git commit hash to stamp")
@click.option("--window", default=60, show_default=True,
              help="Minutes back to search for events to backfill")
@click.option("--quiet", is_flag=True, help="Suppress output (used by git hook)")
def backfill_commit(commit_hash, window, quiet):
    """Backfill git_commit on recent events that don't have one.

    \b
    Normally called automatically by the post-commit hook. You can also
    run it manually to stamp a specific commit hash onto recent events.

    \b
    Examples:
      selvedge backfill-commit --hash abc1234
      selvedge backfill-commit --hash $(git rev-parse HEAD) --window 120
    """
    updated = get_storage().backfill_git_commit(commit_hash, window_minutes=window)
    if not quiet:
        if updated:
            console.print(
                f"[green]✓[/green] Backfilled [bold]{updated}[/bold] event(s) "
                f"→ [yellow]{commit_hash[:12]}[/yellow]"
            )
        else:
            console.print(f"[dim]No events to backfill for {commit_hash[:12]}[/dim]")


# ---------------------------------------------------------------------------
# export
# ---------------------------------------------------------------------------


def _read_export_history(
    since: str, entity: str, project: str, limit: int
) -> tuple[list[dict], dict[str, Standing]]:
    """Read export filters without creating a store or running migrations."""
    from .storage import _coalesce_event_nullables, _escape_like, canonicalize_entity_path

    clauses = ["1=1"]
    params: list = []
    if since:
        clauses.append("timestamp >= ?")
        params.append(since)
    if entity:
        canonical = canonicalize_entity_path(entity)
        clauses.append("(entity_path = ? OR entity_path LIKE ? ESCAPE '\\')")
        params.extend([canonical, f"{_escape_like(canonical)}.%"])
    if project:
        clauses.append("project = ?")
        params.append(project)
    params.append(limit)
    path = get_db_path(read_only=True)
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        rows = conn.execute(
            f"SELECT * FROM events WHERE {' AND '.join(clauses)} ORDER BY timestamp DESC LIMIT ?",
            params,
        ).fetchall()
        history = [_coalesce_event_nullables(dict(row)) for row in rows]
        return history, _export_standing(conn, history, project)
    finally:
        conn.close()


def _export_standing(
    conn: sqlite3.Connection, rows: list[dict], project: str
) -> dict[str, Standing]:
    """Each exported entity's status from its whole history. ``conn`` is the one
    that read ``rows``, in the same transaction, so the two cannot disagree."""
    from .storage import standing_by_path

    return standing_by_path(conn, {row["entity_path"] for row in rows}, project) if rows else {}


def _check_markdown_export(output: str, content: str) -> None:
    """Compare UTF-8 bytes and print a literal unified diff without writing."""
    import difflib
    import io

    target = Path(output)
    try:
        actual = target.read_bytes()
    except FileNotFoundError:
        actual = b""
        missing = True
    else:
        missing = False
    if not missing and actual == content.encode("utf-8"):
        return
    previous = actual.decode("utf-8")
    console.print(
        Text(f"{output}: {'missing' if missing else 'out of date'}. "
             "Regenerate with the same export command without --check."),
        soft_wrap=True,
    )
    for line in difflib.unified_diff(
        # Unified diffs use LF boundaries; a bare CR or form feed is content.
        io.StringIO(previous, newline="\n").readlines(),
        io.StringIO(content, newline="\n").readlines(),
        fromfile="/dev/null" if missing else output, tofile=f"{output} (generated)",
    ):
        click.echo(line, nl=False)
        if not line.endswith("\n"):
            click.echo("\n\\ No newline at end of file")
    raise click.exceptions.Exit(1)


@cli.command()
@click.option("--format", "fmt",
              type=click.Choice(["json", "csv", "agent-trace", "markdown"]), default="json",
              show_default=True, help="Output format")
@click.option("--since", "-s", default="", help=_SINCE_HELP)
@click.option("--entity", "-e", default="", help="Filter to entity path prefix")
@click.option("--project", "-p", default="", help="Filter by project name")
@click.option("--limit", "-n", default=0, help="Max rows (0 = all)")
@click.option("--ndjson", is_flag=True,
              help="agent-trace only: one trace record per line (NDJSON)")
@click.option("--collapse-by-session", "collapse", is_flag=True,
              help="agent-trace only: merge events sharing a session_id into one record")
@click.option("--output", "-o", default="-",
              help="Output file path (default: stdout)")
@click.option("--check", is_flag=True,
              help="Markdown file only: fail with a diff if the digest is missing or stale; do not write it")
def export(fmt, since, entity, project, limit, ndjson, collapse, output, check):
    """Export change history to JSON, CSV, Markdown, or Agent Trace.

    \b
    Examples:
      selvedge export                            # all events as JSON to stdout
      selvedge export --format csv -o out.csv   # CSV file
      selvedge export --since 30d --entity users
      selvedge export --format markdown -o DECISIONS.md
      selvedge export --format markdown -o DECISIONS.md --check
      selvedge export --format agent-trace -o trace.json
      selvedge export --format agent-trace --ndjson -o trace.ndjson
      selvedge export --format agent-trace --collapse-by-session -o trace.json

    \b
    The markdown format renders a deterministic, human-readable digest
    grouped by entity, with reverted decisions first. Commit it next to
    `.selvedge/` so the captured reasoning is reviewable in a diff — a
    binary store is not. Regenerating with no new events produces a
    zero-line diff. --check requires --format markdown and an explicit output
    file. It exits 0 silently for identical bytes, 1 for drift or read errors,
    and 2 for invalid arguments. It does not initialize or migrate the store,
    update the digest, or start background update/telemetry checks.

    \b
    The agent-trace format emits Agent Trace v0.1.0 records
    (https://agent-trace.dev/) — one per change event by default. The format is
    frozen at v0.1.0 (its original GitHub home went 404 in 2026-08); Selvedge
    vendors the schema and needs no upstream connection. Reasoning and
    entity-level provenance travel in each record's metadata under the
    "dev.selvedge" namespace.
    """
    import csv as csv_mod
    import io
    import sqlite3

    if check and (fmt != "markdown" or output in ("", "-")):
        raise click.UsageError("--check requires --format markdown and an explicit --output file.")
    if not check:
        _start_background_tasks()

    if check:
        try:
            resolved_since = parse_time_string(since) if since else ""
        except ValueError as exc:
            raise click.BadParameter(str(exc), param_hint="--since") from exc
    else:
        resolved_since = resolve_since(since)
    effective_limit = limit if limit > 0 else 1_000_000
    if check:
        try:
            rows, standing = _read_export_history(
                resolved_since, entity, project, effective_limit
            )
        except (OSError, sqlite3.Error) as exc:
            err_console.print(Text(f"Cannot read decision history: {exc}. Check SELVEDGE_DB and initialize or upgrade the store before checking."), soft_wrap=True)
            raise click.exceptions.Exit(1) from exc
    else:
        with get_storage()._read_snapshot() as snapshot, snapshot._session() as conn:
            rows = snapshot.get_history(
                since=resolved_since,
                entity_path=entity,
                project=project,
                limit=effective_limit,
            )
            standing = _export_standing(conn, rows, project) if fmt == "markdown" else {}

    if fmt == "agent-trace":
        from .exporters.agent_trace import (
            SELVEDGE_NS,
            events_to_trace_records,
            export_preamble,
        )

        records = events_to_trace_records(rows, collapse_by_session=collapse)
        if ndjson:
            content = "\n".join(json.dumps(r) for r in records)
        else:
            header = export_preamble()[SELVEDGE_NS]
            content = json.dumps({**header, "records": records}, indent=2)
    elif fmt == "markdown":
        from .exporters.markdown import render_markdown

        content = render_markdown(rows, standing=standing)
    elif fmt == "json":
        content = json.dumps(rows, indent=2)
    else:
        buf = io.StringIO()
        if rows:
            writer = csv_mod.DictWriter(buf, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        content = buf.getvalue()

    if check:
        try:
            _check_markdown_export(output, content)
        except (OSError, UnicodeError) as exc:
            err_console.print(Text(f"Cannot check {output}: {exc}. Ensure the digest is a readable UTF-8 file."), soft_wrap=True)
            raise click.exceptions.Exit(1) from exc
    elif output == "-":
        click.echo(content)
    else:
        if fmt == "markdown":
            Path(output).write_text(content, encoding="utf-8", newline="")
        else:
            Path(output).write_text(content)
        console.print(
            f"[green]✓[/green] Exported [bold]{len(rows)}[/bold] events "
            f"→ [dim]{output}[/dim]"
        )


# ---------------------------------------------------------------------------
# import (migration files)
# ---------------------------------------------------------------------------


@cli.command("import")
@click.argument("path", type=click.Path(), required=False, default=None)
@click.option("--format", "fmt",
              type=click.Choice(["auto", "sql", "alembic", "agent-trace"]),
              default="auto", show_default=True,
              help="Input format (auto-detects migrations by default)")
@click.option("--from-git", "from_git", is_flag=True,
              help="Import reverts from git history instead of migration files. "
              "PATH becomes the repository root (default: current directory).")
@click.option("--since", "since", default="",
              help="--from-git only: limit history to commits after a git REF "
              "(exclusive, REF..HEAD) or a date git understands (e.g. "
              "'2025-01-01', '6 months ago').")
@click.option("--project", "-p", default="", help="Project name to tag events with")
@click.option("--dry-run", is_flag=True, help="Preview what would be imported, don't write")
@click.option("--json", "as_json", is_flag=True, help="Output events as JSON (implies --dry-run)")
def import_migrations(path, fmt, from_git, since, project, dry_run, as_json):
    """Import migration files, an Agent Trace file, or git-history reverts.

    \b
    PATH can be a single migration file or a directory of migration files.
    Supports raw SQL DDL files and Alembic Python migration files. With
    --format agent-trace, PATH is an Agent Trace JSON/NDJSON file (round-trips
    a `selvedge export --format agent-trace`; foreign producers import
    best-effort with change_type="modify" and empty reasoning).

    \b
    With --from-git, PATH is a git repository root (default: `.`) and the
    import walks history for reverts that predate Selvedge: commits whose
    message mentions "revert" plus commits that deleted files. Each becomes
    a change_type="revert" event (agent="git-import", reasoning = commit
    subject+body) so prior_attempts and the enforcement hook see them.
    Idempotent — re-running skips (commit, entity) pairs already imported,
    regardless of --project.

    \b
    Identity boundary (know this): a DROP TABLE / DROP COLUMN in the revert
    diff is seeded at the ENTITY level (e.g. `users.card_token`), so it
    matches a re-add in any file. Every other diff shape — ORM model columns,
    serializer fields, non-SQL code — is seeded at the FILE level, so a
    reverted entity that resurfaces in a *different* file is missed.
    Cross-file entity extraction is planned (see the phase plan). Also
    missed: reverts folded into unrelated commits.

    \b
    Examples:
      selvedge import migrations/
      selvedge import migrations/ --project my-api
      selvedge import migrations/0023_add_payments.py --dry-run
      selvedge import schema.sql --format sql
      selvedge import trace.json --format agent-trace
      selvedge import --from-git
      selvedge import --from-git --since v1.4.0 --dry-run
      selvedge import ../other-repo --from-git --since "6 months ago"
    """
    if from_git:
        from .gitimport import GIT_IMPORT_AGENT, GitImportError, collect_revert_events

        repo = Path(path) if path else Path(".")
        if not repo.is_dir():
            err_console.print(f"[red]error:[/red] {repo} is not a directory")
            sys.exit(2)
        try:
            events = collect_revert_events(repo, since=since, project=project)
        except GitImportError as e:
            err_console.print(f"[red]error:[/red] {e}")
            sys.exit(2)

        storage = get_storage()
        existing = storage.get_agent_event_keys(GIT_IMPORT_AGENT)
        from .storage import canonicalize_entity_path

        fresh = [
            ev for ev in events
            if (ev.git_commit, canonicalize_entity_path(ev.entity_path)) not in existing
        ]
        skipped = len(events) - len(fresh)

        if as_json:
            click.echo(json.dumps([ev.to_dict() for ev in fresh], indent=2))
            return
        if not fresh:
            if skipped:
                console.print(
                    f"[green]✓[/green] Nothing new to import — all {skipped} "
                    "revert event(s) already present (idempotent re-run)."
                )
            else:
                console.print("[yellow]No revert history found to import.[/yellow]")
            return
        if dry_run:
            table = Table(
                title=f"Dry run — {len(fresh)} revert events from git history",
                box=box.SIMPLE_HEAD,
                show_lines=False,
                header_style="bold",
            )
            table.add_column("Commit", style="yellow", no_wrap=True)
            table.add_column("Entity", style="cyan")
            table.add_column("Reasoning")
            for ev in fresh:
                # `or [""]`: a commit created with --allow-empty-message
                # yields reasoning="" and splitlines() returns [].
                first_line = (ev.reasoning.splitlines() or [""])[0]
                table.add_row(ev.git_commit[:8], ev.entity_path, first_line[:60])
            console.print(table)
            if skipped:
                console.print(f"  [dim]{skipped} already-imported event(s) skipped.[/dim]")
            console.print(
                f"  [dim]Run without --dry-run to import these {len(fresh)} events.[/dim]"
            )
            return

        storage.log_event_batch(fresh)
        msg = (
            f"[green]✓[/green] Imported [bold]{len(fresh)}[/bold] revert "
            f"event(s) from git history"
        )
        if skipped:
            msg += f"  [dim]({skipped} already present, skipped)[/dim]"
        console.print(msg)
        return

    if path is None:
        err_console.print("[red]error:[/red] PATH is required (or pass --from-git)")
        sys.exit(2)
    if since:
        err_console.print("[red]error:[/red] --since is only valid with --from-git")
        sys.exit(2)
    target = Path(path)
    if not target.exists():
        err_console.print(f"[red]error:[/red] path does not exist: {target}")
        sys.exit(2)

    if fmt == "agent-trace":
        from .exporters.agent_trace import (
            AgentTraceLinkError,
            load_trace_records,
            trace_records_to_events,
        )
        from .models import ChangeEvent

        events = []
        seen_ids: set[str] = set()
        try:
            records = load_trace_records(target.read_text())
            event_dicts = trace_records_to_events(records)
        except AgentTraceLinkError as exc:
            err_console.print(f"error: {exc}", markup=False, highlight=False, emoji=False, soft_wrap=True)
            sys.exit(2)
        except (ValueError, TypeError):
            err_console.print("[red]error:[/red] invalid or unresolved Agent Trace supersession; import a complete, unambiguous trace")
            sys.exit(2)
        for event_dict in event_dicts:
            try:
                event = ChangeEvent(**event_dict)
            except (ValueError, TypeError):
                continue
            # Dedupe within the batch so a re-derived id can't abort the
            # single-transaction insert on a PRIMARY KEY collision.
            if event.id in seen_ids:
                continue
            seen_ids.add(event.id)
            if project:
                event.project = project
            events.append(event)
    else:
        from .importers import import_path

        events = import_path(target, fmt=fmt, project=project)

    if not events:
        console.print("[yellow]No importable changes found.[/yellow]")
        return

    if as_json:
        click.echo(json.dumps([e.to_dict() for e in events], indent=2))
        return

    if dry_run:
        table = Table(
            title=f"Dry run — {len(events)} events from {target.name}",
            box=box.SIMPLE_HEAD,
            show_lines=False,
            header_style="bold",
        )
        table.add_column("Entity", style="cyan")
        table.add_column("Change", style="green")
        table.add_column("Diff")
        for ev in events:
            table.add_row(ev.entity_path, ev.change_type, (ev.diff or "")[:60])
        console.print(table)
        console.print(f"  [dim]Run without --dry-run to import these {len(events)} events.[/dim]")
        return

    # Single transaction — orders of magnitude faster than one INSERT per
    # event for large Alembic histories, and the import is atomic.
    storage = get_storage()
    if fmt == "agent-trace":
        explicit_paths = {event.entity_path for event in events if event.supersedes}
        try:
            storage.log_event_batch(events, require_disjoint_paths=explicit_paths)
        except ValueError:
            err_console.print("[red]error:[/red] receiver has overlapping explicit decision history; use a fresh receiver trail")
            sys.exit(2)
    else:
        storage.log_event_batch(events)

    console.print(
        f"[green]✓[/green] Imported [bold]{len(events)}[/bold] events from "
        f"[dim]{target.name}[/dim]"
    )


# ---------------------------------------------------------------------------
# Empty-state diagnosis (used by `selvedge status` and `doctor`)
# ---------------------------------------------------------------------------


# How long after installing the MCP entry we stop assuming "agent just
# needs a restart" and start treating the silence as the user's
# problem. Five minutes is the documented v0.3.4 cutoff.
_AGENT_RESTART_GRACE_SECONDS = 5 * 60


def _diagnose_empty_state(storage: SelvedgeStorage) -> list[str]:
    """Return Rich-formatted diagnosis lines for the no-events empty state.

    The decision tree:
      - If a Selvedge MCP entry exists in any detected agent's config
        AND the config was modified more than 5 minutes ago AND no
        tool_calls have been received → the agent probably needs a
        restart. Surface the config path so the user knows where to
        look.
      - Otherwise → point at `selvedge setup` so they install the
        wiring instead of guessing.

    The returned list is rendered one item per line by ``status``.
    """
    from datetime import datetime, timezone

    from .setup import detect_agents, has_mcp_entry

    try:
        agents = detect_agents(project=Path.cwd())
    except OSError:
        agents = []

    # Check each agent's native JSON or TOML registry.
    installed_in: list[Path] = []
    for agent in agents:
        if agent.config_path is not None and has_mcp_entry(agent):
            installed_in.append(agent.config_path)

    if installed_in:
        # The wiring is in place; the most likely cause is "agent
        # process is running but loaded the config before our entry
        # was added." Compare config mtime against now — if recent,
        # tell the user the agent just needs a restart.
        most_recent = max(p.stat().st_mtime for p in installed_in)
        age = datetime.now(timezone.utc).timestamp() - most_recent
        if age < _AGENT_RESTART_GRACE_SECONDS:
            paths = ", ".join(str(p) for p in installed_in)
            return [
                "[yellow]MCP entry installed but no tool_calls received yet.[/yellow]",
                f"[dim]Config(s): {paths}[/dim]",
                "[dim]Try restarting your agent — the running process "
                "loaded its config before we added Selvedge.[/dim]",
            ]
        # Older than 5 minutes → real problem worth diagnosing harder.
        return [
            "[yellow]MCP entry installed but no tool_calls received.[/yellow]",
            f"[dim]Config(s): {', '.join(str(p) for p in installed_in)}[/dim]",
            "[dim]Run [bold]selvedge doctor[/bold] for a full health check.[/dim]",
        ]

    # No MCP entry anywhere → user hasn't run setup
    return [
        "[dim]No changes logged yet.[/dim]",
        "[dim]Run [bold]selvedge setup[/bold] to wire Selvedge into your AI tools.[/dim]",
    ]


# ---------------------------------------------------------------------------
# setup (interactive first-run wizard, v0.3.4)
# ---------------------------------------------------------------------------


@cli.command("setup")
@click.option(
    "--agent", "selected_agents", multiple=True,
    type=click.Choice(["codex", "claude-code", "cursor", "copilot", "gemini", "windsurf"]),
    help="Configure only this agent, even if not detected. Repeat to configure several.",
)
@click.option(
    "--path",
    "-p",
    default=".",
    help="Project root to set up (default: current directory)",
)
@click.option(
    "--non-interactive",
    is_flag=True,
    help=(
        "Don't prompt. Without --yes this is a dry run — every step is "
        "marked 'skipped' and no files are touched. Pair with --yes to "
        "actually run the wizard unattended (CI / devcontainer)."
    ),
)
@click.option(
    "-y",
    "--yes",
    "assume_yes",
    is_flag=True,
    help="Answer 'yes' to every confirmation. Pair with --non-interactive for CI.",
)
@click.option(
    "--force",
    is_flag=True,
    help="Overwrite existing non-matching MCP entries instead of treating them as conflicts.",
)
@click.option(
    "--skip-init",
    is_flag=True,
    help="Don't run `selvedge init` — useful when the project already has a database.",
)
@click.option(
    "--skip-hook",
    is_flag=True,
    help="Don't install the git post-commit hook.",
)
@click.option(
    "--skip-enforcement-hook",
    is_flag=True,
    help="Don't install agent lifecycle hooks (MCP and instructions still install).",
)
def setup(path, non_interactive, assume_yes, force, skip_init, skip_hook, skip_enforcement_hook, selected_agents):
    """Interactive first-run wizard — wires Selvedge into your AI tools.

    \b
    Detects supported clients, or use --agent CLIENT (repeatable) to
    select one of the presets listed in --help:
      • install Selvedge's MCP entry into each tool's config
      • add the canonical instruction block to the client's project rules
      • install native lifecycle hooks for selected clients — checks watched
        schema/migration edits against recorded prior decisions
      • run `selvedge init` if the project database doesn't exist
      • install the post-commit hook for git_commit backfill

    \b
    Every modified file gets a `.bak` written next to it before any
    change reaches disk. Re-running the wizard is a no-op (idempotent).
    Existing MCP entries that differ from ours raise a conflict — pass
    --force to overwrite, or update them by hand.

    \b
    For CI bootstrap and devcontainer postCreateCommand:
      selvedge setup --non-interactive --yes
    """
    from .setup import run_wizard

    project = Path(path).resolve()

    # Resolve the confirm callback. ``--non-interactive`` without
    # ``--yes`` means "list what would be done but don't write" — we
    # implement that by saying "no" to every prompt.
    if non_interactive:
        if assume_yes:
            confirm: Callable[[str, bool], bool] | None = lambda *_: True  # noqa: E731
        else:
            confirm = lambda *_: False  # noqa: E731
    elif assume_yes:
        confirm = lambda *_: True  # noqa: E731
    else:
        confirm = None  # use the default click.confirm

    outcome = run_wizard(
        project=project,
        interactive=not non_interactive,
        force=force,
        install_hook=not skip_hook,
        init_project_dir=not skip_init,
        install_enforcement_hook=not skip_enforcement_hook,
        selected_agents=selected_agents,
        confirm=confirm,
    )

    _render_wizard_summary(outcome)
    if outcome.exit_code:
        sys.exit(outcome.exit_code)
    if any(step.status in ("ok", "noop") for step in outcome.steps):
        console.print("\nRestart your agent in this project and approve the Selvedge MCP server if prompted.")
        console.print('[dim]Then ask: "Use Selvedge to record a rejected approach and look it up with prior_attempts."[/dim]')


@cli.command("demo")
@click.option("--json", "json_output", is_flag=True, help="Emit the demo result as JSON.")
@click.option("--mcp", "use_mcp", is_flag=True, help="Save and retrieve through two local stdio MCP server processes.")
def demo(json_output: bool, use_mcp: bool) -> None:
    """Try a saved decision across two sessions in a temporary database.

    No setup or agent needed. Your project, configuration and real database
    are untouched. The temporary database is removed after the demo.
    Use --mcp to check this installation's server over stdio after a restart;
    this does not verify your client's configuration, activation or hooks.
    """
    if use_mcp:
        from .mcp_demo import MCPDemoError, run_mcp_demo

        try:
            result = run_mcp_demo()
        except MCPDemoError as error:
            if json_output:
                console.print_json(data={"status": "error", "transport": "stdio", "error": str(error)})
            else:
                err_console.print(str(error), markup=False, highlight=False)
            raise click.exceptions.Exit(1) from None
        if json_output:
            console.print_json(data=result)
            return
        console.print("\n[bold]One decision. Two local MCP server processes.[/bold]\n")
        console.print(f"Saved and retrieved the same record: {result['event_id']}", markup=False)
        console.print(result["reasoning"], markup=False)
        console.print("[green]PASS[/green] · rejected · confidence: exact")
        console.print("Temporary database removed. Client configuration, activation and hooks remain unverified.")
        return

    from .demo import run_demo

    result = run_demo()
    if json_output:
        console.print_json(data=result)
        return
    console.print("\n[bold]One decision. Two sessions.[/bold]\n")
    console.print("[bold]Session 1 · your agent saves a rejected approach[/bold]")
    console.print(result["reasoning"])
    console.print("\n[bold]Session 2 · a fresh connection asks prior_attempts[/bold]")
    console.print(f"[green]{result['outcome']}[/green] · confidence: {result['confidence']}")
    console.print(f"Revisit when: {result['stale_when']}")
    console.print("\n[dim]Demo complete. Temporary database removed; your project is untouched.[/dim]")
    console.print("\nTry it in your repo: [bold]selvedge setup[/bold]")
    console.print("[dim]Use a setup preset or connect any compatible stdio MCP client.[/dim]")


def _render_wizard_summary(outcome) -> None:
    """Render the wizard's per-step result table at end of run."""
    style_for = {
        "ok": "[green]✓ ok[/green]",
        "noop": "[dim]· noop[/dim]",
        "skipped": "[yellow]→ skipped[/yellow]",
        "error": "[red]✗ error[/red]",
    }

    console.print("\n[bold]Setup summary[/bold]\n")
    table = Table(box=box.SIMPLE_HEAD, show_header=True, header_style="bold")
    table.add_column("Step", style="bold")
    table.add_column("Status", no_wrap=True)
    table.add_column("Detail", style="dim", overflow="fold")
    for step in outcome.steps:
        table.add_row(
            step.label,
            style_for.get(step.status, step.status),
            step.detail,
        )
    console.print(table)

    backups = [s for s in outcome.steps if s.backup_path is not None]
    if backups:
        console.print("\n  [bold]Backups written:[/bold]")
        for step in backups:
            console.print(f"    [dim]{step.backup_path}[/dim]  (from {step.label})")

    if outcome.exit_code:
        console.print(
            "\n[red]Setup completed with errors.[/red] "
            "[dim]Fix the offending file(s) and re-run with --force if needed.[/dim]\n"
        )
    else:
        console.print(
            "\n[green]Setup complete.[/green] "
            "[dim]Restart your agent to pick up the new MCP entry.[/dim]\n"
        )


# ---------------------------------------------------------------------------
# prompt (print / install canonical agent instructions, v0.3.4)
# ---------------------------------------------------------------------------


@cli.command("prompt")
@click.option(
    "--format",
    "fmt",
    type=click.Choice(["block", "skill"]),
    default="block",
    help=(
        "Output shape: 'block' (project instructions, sentinel-bracketed) or "
        "'skill' (a plugin SKILL.md with frontmatter). Default: block."
    ),
)
@click.option(
    "--install",
    "install_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Append/update the prompt block in this file (idempotent, sentinel-bracketed).",
)
@click.option(
    "--no-backup",
    is_flag=True,
    help="Skip writing the .bak file before --install modifies an existing file.",
)
def prompt_cmd(fmt, install_path, no_backup):
    """Print the canonical Selvedge agent-instructions block.

    \b
    With no flags, prints the block to stdout — pipe-friendly:
      selvedge prompt

    \b
    With --install <file>, idempotently writes the block to <file>:
      • file doesn't exist  → created with just the block
      • file exists, no Selvedge block → block appended after a blank line
      • file exists, has an old Selvedge block → block replaced in place
      • file already has the current block → unchanged

    \b
    The block is wrapped in <!-- selvedge:start --> / <!-- selvedge:end -->
    sentinel markers so re-running --install never duplicates content.
    A `.bak` is written before any modification unless --no-backup is set.

    \b
    --format skill prints a Claude Code plugin SKILL.md (frontmatter + the
    same block body). It's what regenerates the bundled plugin skill, so the
    skill can't drift from this block:
      selvedge prompt --format skill > skills/selvedge/SKILL.md

    \b
    Examples:
      selvedge prompt
      selvedge prompt --install path/to/agent-instructions.md
      selvedge prompt --install path/to/agent-instructions.md --no-backup
      selvedge prompt --format skill
    """
    from .prompt import PROMPT_BLOCK, install_to_file, render_block, render_skill

    if fmt == "skill":
        if install_path is not None:
            raise click.UsageError(
                "--install writes a sentinel-bracketed block into an existing "
                "file and only applies to --format block. A skill is a whole "
                "file Selvedge owns — redirect instead:\n"
                "  selvedge prompt --format skill > skills/selvedge/SKILL.md"
            )
        # nl=False so stdout is byte-for-byte render_skill() (it already ends
        # in a newline); the redirect above then writes the exact file the
        # drift test checks.
        click.echo(render_skill(), nl=False)
        _ = PROMPT_BLOCK
        return

    if install_path is None:
        click.echo(render_block())
        return

    action, backup = install_to_file(install_path, write_backup=not no_backup)
    label = {
        "created": "Created",
        "appended": "Appended block to",
        "updated": "Updated existing block in",
        "unchanged": "Already up to date in",
    }[action]
    color = "green" if action != "unchanged" else "dim"
    console.print(
        f"[{color}]{'✓' if action != 'unchanged' else '·'}[/{color}] "
        f"{label} [bold]{install_path}[/bold]"
    )
    if backup is not None:
        console.print(f"  [dim]backup: {backup}[/dim]")
    # Stash the prompt body so static analyzers don't complain about
    # the import being unused on the print-only path.
    _ = PROMPT_BLOCK


# ---------------------------------------------------------------------------
# watch (live tail, v0.3.4)
# ---------------------------------------------------------------------------


@cli.command("watch")
@click.option("--since", "-s", default="", help=_SINCE_HELP)
@click.option("--entity", "-e", default="", help="Filter to entity path or prefix.")
@click.option("--project", "-p", default="", help="Filter to a project name.")
@click.option("--agent", "-a", default="", help="Filter to a single agent name.")
@click.option(
    "--interval",
    "-i",
    default=1.0,
    show_default=True,
    type=float,
    help="Poll interval in seconds (range: 0.1 to 60).",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Emit one JSON object per event (pipe-friendly).",
)
def watch_cmd(since, entity, project, agent, interval, as_json):
    """Live-tail of new events as they're logged.

    \b
    Polls the SQLite store at --interval (default 1s) and prints each
    new event as it lands. Same filters as `selvedge history`. WAL
    mode means watch never blocks the writer, but it does add one
    SQLite SELECT per second while running — opt-in foreground only,
    not a daemon.

    \b
    Examples:
      selvedge watch
      selvedge watch --since 1h
      selvedge watch --entity users --agent claude-code
      selvedge watch --project my-api --json | jq .
      selvedge watch --interval 5
    """
    from .watch import render_header
    from .watch import watch as run_watch

    resolved_since = resolve_since(since)
    db_path = get_db_path()

    if not as_json:
        render_header(
            console,
            db_path=str(db_path),
            interval=interval,
            since=since,
            entity_path=entity,
            project=project,
            agent=agent,
        )

    try:
        exit_code = run_watch(
            since=resolved_since,
            entity_path=entity,
            project=project,
            agent=agent,
            interval=interval,
            as_json=as_json,
            console=console,
        )
    except ValueError as e:
        err_console.print(f"[red]error:[/red] {e}")
        sys.exit(2)
    sys.exit(exit_code)


# ---------------------------------------------------------------------------
# telemetry
# ---------------------------------------------------------------------------


@cli.group(invoke_without_command=True)
@click.pass_context
def telemetry(ctx):
    """Manage opt-in anonymous usage telemetry (off by default).

    \b
    Selvedge never sends anything unless you explicitly enable this.
    The heartbeat is a single tiny JSON ping, at most once per day:
    version, Python major.minor, OS, and a random UUID minted on
    enable (deleted on disable). No code, no paths, no reasoning
    text, no repo names — run `selvedge telemetry status` to see the
    exact payload. Full docs: docs/telemetry.md.

    \b
    Examples:
      selvedge telemetry            # same as `status`
      selvedge telemetry enable
      selvedge telemetry disable
    """
    if ctx.invoked_subcommand is None:
        ctx.invoke(telemetry_status)


@telemetry.command("enable")
def telemetry_enable():
    """Turn the anonymous heartbeat on (records consent, mints a random ID)."""
    state = telemetry_mod.enable()
    payload = telemetry_mod.build_payload("cli") or {}
    console.print("\n[bold green]✓ Telemetry enabled[/bold green]")
    console.print(f"  Install ID:  [dim]{state.get('install_id', '')}[/dim] [dim](random UUID, not machine-derived)[/dim]")
    console.print(f"  Consent:     [dim]{telemetry_mod._consent_path()}[/dim]")
    console.print("\n  The complete payload, sent at most once per day:\n")
    console.print(f"  [dim]{json.dumps(payload, indent=2)}[/dim]")
    console.print("\n  Disable any time: [bold]selvedge telemetry disable[/bold]\n")


@telemetry.command("disable")
def telemetry_disable():
    """Turn the heartbeat off and delete the install ID."""
    telemetry_mod.disable()
    console.print("\n[bold green]✓ Telemetry disabled[/bold green]")
    console.print("  [dim]The install ID was deleted; re-enabling mints a fresh one,[/dim]")
    console.print("  [dim]so nothing links usage across consent periods.[/dim]\n")


@telemetry.command("status")
@click.option("--json", "as_json", is_flag=True, help="Output raw JSON")
def telemetry_status(as_json):
    """Show telemetry state and the exact payload that would be sent."""
    data = telemetry_mod.consent_state()

    if as_json:
        click.echo(json.dumps(data, indent=2))
        return

    enabled = data["enabled"]
    label = "[bold green]enabled[/bold green]" if enabled else "[bold]disabled[/bold] [dim](default)[/dim]"
    console.print(f"\n[bold]Telemetry:[/bold] {label}")
    console.print(f"  Consent source:  [dim]{data['consent_source']}[/dim]")
    console.print(f"  Consent file:    [dim]{data['consent_file']}[/dim]")
    console.print(f"  Endpoint:        [dim]{data['endpoint']}[/dim]")
    if data["install_id"]:
        console.print(f"  Install ID:      [dim]{data['install_id']}[/dim]")
    if data["last_ping"]:
        console.print(f"  Last ping:       [dim]{data['last_ping']}[/dim]")
    if enabled and data["payload_preview"]:
        console.print("\n  The complete payload, sent at most once per day:\n")
        console.print(f"  [dim]{json.dumps(data['payload_preview'], indent=2)}[/dim]")
    else:
        console.print("\n  [dim]Nothing is ever sent while disabled. Enable with:[/dim]")
        console.print("  [bold]selvedge telemetry enable[/bold]")
    console.print()
