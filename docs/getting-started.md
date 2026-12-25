# Getting started with Selvedge

## Install

```bash
pip install selvedge
```

## Check the local server

```bash
selvedge demo --mcp
selvedge demo --mcp --json
```

This saves a synthetic rejected decision over stdio MCP, closes the server,
starts a fresh server and checks that the same record ID and reason return.
It uses the Python installation running Selvedge and a temporary database;
your project, configured database and agent configuration are untouched.
The check has a 15-second deadline, followed by subprocess cleanup. It skips
update checks and telemetry. The plain `selvedge demo` remains a quicker,
in-process storage demonstration.

In JSON output, `package_version` is the installed Selvedge version.
`server_version` is the version reported by the MCP server during initialization;
FastMCP may report the MCP SDK version there. `protocol_version` is the negotiated
MCP protocol version.

A successful MCP demo verifies this local subprocess exchange. It does not
test your agent's configured command, trust settings, tool use or lifecycle
hooks. After setup, save a real decision in your agent and retrieve its record
ID in a fresh session. Use `selvedge doctor --agent CLIENT` to inspect a supported
client's project hook configuration; activation still needs a client check.

## Initialize your project

```bash
cd your-project
selvedge init
```

This creates `.selvedge/selvedge.db` in your project root. Commit the `.selvedge/` directory to share change history with your team, or add it to `.gitignore` to keep it local.

## Connect your agent

Selvedge is for anyone using a compatible agent. It exposes a local stdio MCP
server and a CLI; no particular agent or model provider is required.

```bash
selvedge setup
```

Setup detects supported clients and offers their configuration and instructions.
Use `selvedge setup --help` to see the optional client presets. Presets are not
an exhaustive compatibility list.

For another client, register `selvedge-server` as a **local stdio MCP server**
using that client's settings format. This is a common JSON configuration shape:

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

Replace the database path with your project's absolute path. Use the absolute
path to `selvedge-server` if your client cannot find it on PATH. Clients that
accept only remote HTTP endpoints cannot connect directly to this stdio server.
Agents with shell access can use the CLI instead.

See [client-specific examples and the optional plugin](../README.md#works-with-any-mcp-client)
for exact setup instructions. Restart the client and approve tools if required.

## Optional: query-only MCP sessions

For tasks that should retrieve existing decision records without recording new
ones through MCP, use the query-only profile (added after v0.3.21). It is an
opt-in server startup setting; the ordinary eight-tool profile remains the
default. The query-only server exposes exactly seven query tools: `diff`,
`blame`, `history`, `changeset`, `search`, `prior_attempts` and
`stale_decisions`. It does not register `log_change`; a direct MCP request
for that tool is rejected even without prior tool discovery.

Launch the server through your local MCP client using this common settings
shape (adapt it to the client's format):

```json
{
  "mcpServers": {
    "selvedge": {
      "command": "selvedge-server",
      "args": ["--query-only"],
      "env": {
        "SELVEDGE_DB": "/path/to/your/project/.selvedge/selvedge.db"
      }
    }
  }
}
```

Alternatively, omit `args` and set `"SELVEDGE_MCP_PROFILE": "query-only"`
alongside `SELVEDGE_DB` in the server environment. For a source checkout,
the equivalent stdio launch command is
`python -m selvedge.server --query-only`; the executable command is
`selvedge-server --query-only`. These are MCP launch commands, not
interactive terminal commands.

The only accepted environment values are exactly `full` and `query-only`.
An unset variable uses the full profile unless the flag is present.
Empty, misspelled or differently capitalized values and a conflicting
`SELVEDGE_MCP_PROFILE=full` with `--query-only` exit with status 2 before
serving; setting both the flag and `query-only` is allowed. Restart the
server to change profiles. Do not use the full change-logging prompt below
for a query-only session.

**Scope and limits:** Query-only is an MCP tool-availability restriction,
not a database read-only mode, filesystem sandbox, authentication mechanism
or authorization boundary. Ordinary queries may create or migrate the
database and append local tool-call audit records; another client, CLI or
process with database/file access can still change it. It neither limits
which records the query tools may retrieve nor prevents a caller from using
a different launcher or tool. It retains the existing optional
[heartbeat telemetry](telemetry.md), which is off by default and can be
disabled with `SELVEDGE_NO_TELEMETRY=1`. Explicit fuzzy recall with the
optional semantic index may load or download a model into its cache; without
an applicable index, it falls back without loading the model. Connected
agents may send retrieved context to their own providers. Query-only is
therefore not a no-write or no-network guarantee. The separate
[read-only storage library contract](library-read-only.md) has different
semantics and is not activated by this MCP profile.

**Synthetic verification:** With a development installation from this
checkout (install `.[dev]` in a disposable environment), run:

```sh
python -m pytest -q tests/test_mcp_query_profile.py
```

These real stdio tests use disposable databases. They check default inventory,
query-schema parity, raw denied calls before discovery (without creating a
database), rejection of invalid startup settings, seeded decision retrieval,
and the existing write side effects of successful queries. They do not prove
that a particular native agent configuration is active or that agents make
better decisions; verify the configured tool inventory in your MCP client.

In the synthetic stdio measurement on Python 3.13.13 and MCP SDKs 1.21.1
and 1.30.0, compact JSON serialization of the tool definitions was 22,531
bytes for the full profile and 13,889 for query-only (38.4% smaller). The
name/description/input-schema subset was 18,384 versus 10,318 bytes (43.9%
smaller); the serialized initialization instructions value was 2,664 versus
507 bytes (81.0% smaller). These are JSON byte counts of those values,
excluding protocol framing, not model token counts, billed usage or evidence
of improved agent behavior. No new runtime dependencies or schema changes
are required.

## Tell your agent to log changes

Add this to the project instructions or system prompt your agent reads.
`selvedge prompt` prints the current full instruction block; the essentials are:

```
You have access to Selvedge (MCP server: selvedge) for change tracking.

Rules:
- Call selvedge.log_change immediately after adding, modifying, or removing
  any DB column, table, function, API endpoint, dependency, or env variable.
- Set `reasoning` to the user's original request or the problem being solved.
- Set `agent` to a stable name for the agent or tool making the change.
- Set `session_id` if you have access to the current session ID.
- Set `git_commit` to the commit hash once you know it.
- Before modifying an entity, call selvedge.diff or selvedge.blame to understand
  its history and avoid conflicting with past decisions.
```

## Query your history

```bash
# See what's been logged
selvedge status

# Full change history for a DB table and all its columns
selvedge diff users

# Change history for a specific column
selvedge diff users.email

# Who changed this last, and why?
selvedge blame payments.stripe_customer_id

# Everything in the last 30 days
selvedge history --since 30d

# Search by keyword
selvedge search "stripe"
selvedge search "auth"
```

## Log a change manually

```bash
selvedge log users.phone add \
  --reasoning "Added phone number for 2FA" \
  --agent "me"
```

## Auto-link commits to events (git hook)

Run once in each project to install the post-commit hook:

```bash
selvedge install-hook
```

After that, every `git commit` automatically stamps recent Selvedge events with
the new commit hash. No manual `--commit` flag needed in your agent's calls.

To backfill a specific commit manually:

```bash
selvedge backfill-commit --hash $(git rev-parse HEAD)
```

## Backfill history from migration files

If your project existed before Selvedge, import your existing migration files
to seed schema history:

```bash
# Raw SQL migrations
selvedge import migrations/ --format sql --project my-api

# Alembic Python migrations
selvedge import alembic/versions/ --format alembic

# Auto-detect by file extension (default)
selvedge import migrations/

# Preview without writing
selvedge import migrations/ --dry-run
```

## Export history

```bash
# All events as JSON to stdout
selvedge export

# Save to file
selvedge export --format json --output history.json
selvedge export --format csv --output history.csv

# Filtered export
selvedge export --since 30d --entity users --format csv
```

## Check log_change coverage

After running with an agent for a while, you can check how often it's actually
calling `log_change`:

```bash
# Quick summary in the terminal
selvedge stats
selvedge stats --since 7d

# Cross-reference against git commits (run from project root)
python scripts/coverage_check.py --since 30d
```

`selvedge stats` shows a breakdown of every MCP tool call recorded — how many
were `log_change` versus reads (`diff`, `blame`, `history`, `search`). The
coverage ratio tells you how actively the agent is logging vs. just querying.

The coverage script compares your git log against Selvedge events and lists
any commits with no associated events. Low coverage usually means the system
prompt needs a stronger instruction — see `docs/fallbacks.md` for guidance.

## All CLI commands

```
selvedge init [--path PATH]           Initialize in project directory
selvedge status                       Summary of recent activity
selvedge diff ENTITY [--limit N]      Change history (prefix matching)
selvedge blame ENTITY                 Most recent change + context
selvedge history [--since SINCE]      Browse all history with filters
              [--entity ENTITY]
              [--project PROJECT]
              [--limit N]
selvedge search QUERY [--limit N]     Full-text search
selvedge stats [--since SINCE]        Tool call coverage report
selvedge install-hook [--path PATH]   Install git post-commit hook
selvedge backfill-commit --hash HASH  Backfill git_commit on recent events
selvedge import PATH                  Import SQL / Alembic migration files
             [--format auto|sql|alembic]
             [--project NAME] [--dry-run]
selvedge export [--format json|csv]   Export history to JSON or CSV
             [--since SINCE] [--entity ENTITY]
             [--output FILE]
selvedge log ENTITY CHANGE_TYPE       Manually record a change
             [--diff TEXT]
             [--reasoning TEXT]
             [--entity-type TYPE]
             [--agent NAME]
             [--commit HASH]
             [--project NAME]
```

Add `--json` to any read command for machine-readable output.
