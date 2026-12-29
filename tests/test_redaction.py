"""Secret-shape warnings at log_change time (v0.3.10).

Closes the cross-cutting risk register's "reasoning text is stored verbatim
in a store that gets committed" entry. The posture under test throughout:
warn, never reject, and never echo the matched value back.
"""

from __future__ import annotations

import pytest

from selvedge.redaction import check_for_secrets, find_secret_shapes
from selvedge.storage import SelvedgeStorage


@pytest.fixture(autouse=True)
def _fresh_server_storage():
    import selvedge.server as srv
    srv._storage = None
    yield
    srv._storage = None


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "text"),
    [
        ("aws-access-key-id", "used AKIAIOSFODNN7EXAMPLE to reproduce"),
        ("github-token", "token ghp_" + "a" * 36 + " in the env"),
        ("stripe-secret-key", "sk_live_" + "b" * 24),
        ("google-api-key", "AIza" + "C" * 35),
        ("private-key-block", "-----BEGIN RSA PRIVATE KEY-----"),
        ("bearer-token", "Authorization: Bearer " + "d" * 40),
        ("secret-assignment", 'API_KEY="' + "e" * 32 + '"'),
        ("connection-string-password", "postgres://admin:hunter2@db.internal/app"),
    ],
)
def test_builtin_shapes_are_detected(label, text):
    assert label in find_secret_shapes(text)


@pytest.mark.parametrize(
    "text",
    [
        "Reverted because the auth token approach put us in PCI scope.",
        "Bumped the retry limit from 3 to 5 after the timeout incident.",
        "Renamed users.email to users.primary_email for clarity.",
        "See commit 4f9a2c1e8b7d6a5f3c2e1d0b9a8f7e6d5c4b3a29 for context.",
        "The password field is now hashed with argon2id.",
        "Set the API key in the environment, never in source.",
        "",
    ],
)
def test_ordinary_reasoning_does_not_warn(text):
    """False positives are the expensive failure here.

    A warning that fires on every write teaches agents to ignore the warnings
    list, which costs every future warning too — including the ones that
    matter. These are all sentences a real agent would plausibly write.
    """
    assert find_secret_shapes(text) == [], f"false positive on: {text!r}"


def test_the_matched_value_is_never_echoed_back():
    """Labels only. Echoing the match copies the secret into agent context."""
    secret = "AKIAIOSFODNN7EXAMPLE"
    warnings = check_for_secrets(f"debugging with {secret}", "")
    assert warnings
    assert secret not in " ".join(warnings)
    assert "aws-access-key-id" in " ".join(warnings)


def test_duplicate_labels_are_reported_once():
    text = "AKIAIOSFODNN7EXAMPLE and also AKIAJJJJJJJJJJJJJJJJ"
    assert find_secret_shapes(text).count("aws-access-key-id") == 1


def test_user_patterns_extend_rather_than_replace_the_builtins():
    text = "internal marker ACME-9999 next to AKIAIOSFODNN7EXAMPLE"
    labels = find_secret_shapes(text, [r"ACME-\d{4}"])
    assert "aws-access-key-id" in labels
    assert any(lbl.startswith("custom:") for lbl in labels)


def test_an_invalid_user_pattern_is_skipped_not_raised():
    """A broken regex in config.toml must not break the write path."""
    assert find_secret_shapes("AKIAIOSFODNN7EXAMPLE", ["(unclosed"]) == [
        "aws-access-key-id"
    ]


# ---------------------------------------------------------------------------
# Wired into log_change — warn, never reject
# ---------------------------------------------------------------------------


def test_log_change_warns_but_still_logs():
    from selvedge.server import log_change

    result = log_change(
        entity_path="src/auth.py",
        change_type="modify",
        reasoning="Reproduced with AKIAIOSFODNN7EXAMPLE before switching to STS.",
    )
    assert result["status"] == "logged", "the secret check must never reject a write"
    assert result["id"]
    assert any("possible secret" in w for w in result["warnings"])


def test_log_change_checks_the_diff_too():
    from selvedge.server import log_change

    result = log_change(
        entity_path="config/app.env", change_type="modify",
        reasoning="Rotated the key.",
        diff='STRIPE_KEY=sk_live_' + "f" * 24,
    )
    assert any("possible secret" in w for w in result["warnings"])


def test_clean_log_change_has_no_secret_warning():
    from selvedge.server import log_change

    result = log_change(
        entity_path="users.email", change_type="add",
        reasoning="Added an email column so password reset has somewhere to send.",
    )
    assert not [w for w in result["warnings"] if "possible secret" in w]


def test_doctor_scans_what_is_already_stored(tmp_path, monkeypatch):
    """The retrospective half — the write-time check can't see old events."""
    from selvedge.diagnostics import run_checks

    db = tmp_path / ".selvedge" / "selvedge.db"
    db.parent.mkdir(parents=True)
    monkeypatch.setenv("SELVEDGE_DB", str(db))
    from selvedge.models import ChangeEvent
    SelvedgeStorage(db).log_event(ChangeEvent(
        entity_path="src/auth.py", change_type="modify",
        reasoning="left AKIAIOSFODNN7EXAMPLE in here months ago",
    ))

    rows = {c["label"]: c for c in run_checks()}
    assert rows["Secret-shaped content"]["status"] == "WARN"
    assert "aws-access-key-id" in rows["Secret-shaped content"]["detail"]
    assert "AKIAIOSFODNN7EXAMPLE" not in rows["Secret-shaped content"]["detail"]


def test_doctor_passes_on_a_clean_store(tmp_path, monkeypatch):
    from selvedge.diagnostics import run_checks
    from selvedge.models import ChangeEvent

    db = tmp_path / ".selvedge" / "selvedge.db"
    db.parent.mkdir(parents=True)
    monkeypatch.setenv("SELVEDGE_DB", str(db))
    SelvedgeStorage(db).log_event(ChangeEvent(
        entity_path="users.email", change_type="add",
        reasoning="Added for password reset.",
    ))

    rows = {c["label"]: c for c in run_checks()}
    assert rows["Secret-shaped content"]["status"] == "PASS"


def test_decision_field_advisories_cli_and_doctor(tmp_path, monkeypatch):
    import json

    from click.testing import CliRunner

    from selvedge.cli import cli
    from selvedge.models import ChangeEvent

    db = tmp_path / "memory.db"
    monkeypatch.setenv("SELVEDGE_DB", str(db))
    runner = CliRunner()
    token = "ghp_" + "Z" * 36
    secret = "sk_test_" + "x" * 24
    result = runner.invoke(cli, ["log", "src/export.py", "reject",
        "--entity-type", "file", "--reasoning", "Rejected a legacy-breaking default.",
        "--constraint", "keep CSV; " + token, "--stale-when", "rotate " + secret])
    assert result.exit_code == 0
    assert token not in result.stderr and secret not in result.stderr
    assert "github-token" in result.stderr and "stripe-secret-key" in result.stderr
    storage = SelvedgeStorage(db)
    old = storage.get_history(limit=10)[0]
    assert old["constraint"] == "keep CSV; " + token
    assert old["stale_when"] == "rotate " + secret
    result = runner.invoke(cli, ["supersede", "src/export.py", "--json",
        "--reasoning", "Updated consumers now accept the change.",
        "--constraint", "still preserve CSV; " + token,
        "--stale-when", "rotate " + secret, "--supersedes", old["id"]])
    assert result.exit_code == 0
    assert json.loads(result.stdout)["constraint"] == "still preserve CSV; " + token
    assert token not in result.stderr and secret not in result.stderr
    assert "github-token" in result.stderr and "stripe-secret-key" in result.stderr
    # Historical import/pre-advisory path: raw storage remains lossless.
    storage.log_event(ChangeEvent(entity_path="src/historical.py", change_type="add",
        reasoning="Legacy history", constraint="old credential " + token))
    before = storage.get_history(limit=10)
    result = runner.invoke(cli, ["doctor", "--json"])
    checks = {r["label"]: r for r in json.loads(result.stdout)["checks"]}
    row = checks["Secret-shaped content"]
    assert row["status"] == "WARN"
    assert "github-token" in row["detail"] and token not in result.stdout
    assert storage.get_history(limit=10) == before


@pytest.mark.parametrize("encoding", ["UTF-8", "UTF-16le", "UTF-16be"])
def test_decision_field_doctor_bounded_unicode_null_and_legacy(tmp_path, encoding):
    import sqlite3
    from contextlib import closing

    from selvedge.models import ChangeEvent
    from selvedge.redaction import _DECISION_FIELD_SCAN_CHARS, scan_store_for_secrets

    db = tmp_path / "encoding.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute(f"PRAGMA encoding='{encoding}'")
        conn.execute("CREATE TABLE encoding_probe(x INTEGER)")
        conn.commit()
    storage = SelvedgeStorage(db)
    token = "ghp_" + "Z" * 36
    within = storage.log_event(ChangeEvent(entity_path="within.py", change_type="add",
        constraint="é😀\0 " + token))
    beyond = storage.log_event(ChangeEvent(entity_path="beyond.py", change_type="add",
        constraint="é" * _DECISION_FIELD_SCAN_CHARS + " " + token))
    legacy = storage.log_event(ChangeEvent(entity_path="legacy.py", change_type="add"))
    with closing(sqlite3.connect(db)) as conn:
        conn.execute('UPDATE events SET "constraint"=NULL, stale_when=? WHERE id=?',
            (sqlite3.Binary(token.encode()), legacy.id))
        conn.commit()
        def snap():
            return (conn.execute("SELECT * FROM events ORDER BY id").fetchall(),
                    conn.execute("SELECT * FROM event_chain ORDER BY seq").fetchall())
        before = snap()
        hits = scan_store_for_secrets(SelvedgeStorage(db, read_only=True))
        assert snap() == before
    labels = {(hit["event_id"], hit["pattern"]) for hit in hits}
    assert labels == {(within.id, "constraint:github-token")}
    assert beyond.id not in {hit["event_id"] for hit in hits}
    assert legacy.id not in {hit["event_id"] for hit in hits}
    assert token not in str(hits)


def test_decision_fields_use_only_bounded_fixed_shapes(monkeypatch):
    from selvedge.redaction import decision_field_secret_labels

    marker = "SYNTHETIC_CUSTOM_LITERAL_99999"
    monkeypatch.setenv("SELVEDGE_REDACTION_PATTERNS", marker)
    assert decision_field_secret_labels(marker, marker) == []
    assert decision_field_secret_labels(None, None) == []
    assert decision_field_secret_labels("normal sentence", "ä😀 ordinary") == []
    excluded = ["password=" + "Z" * 40, "postgres://user:pass@example.test",
                "Bearer " + "Z" * 40, "-----BEGIN PRIVATE KEY-----",
                "eyJ" + "A" * 12 + "." + "B" * 12 + "." + "C" * 12]
    for value in excluded:
        assert decision_field_secret_labels(value, value) == []
    shapes = {"aws-access-key-id": "AKIA" + "Z" * 16,
              "github-token": "ghp_" + "Z" * 36,
              "slack-token": "xoxb-" + "Z" * 24,
              "stripe-secret-key": "sk_test_" + "Z" * 24,
              "openai-api-key": "sk-proj-" + "Z" * 40,
              "google-api-key": "AIza" + "Z" * 35}
    for label, value in shapes.items():
        assert decision_field_secret_labels(value, value) == [
            f"constraint:{label}", f"stale_when:{label}"]
    for text in ("ordinary-identifier-" * 10000, "a_b-9." * 40000,
                 "x" * 200000, "The stable default remains. " * 10000):
        assert decision_field_secret_labels(text, text) == []
    assert decision_field_secret_labels("x " * 4096 + shapes["github-token"], "") == []


def test_agent_trace_import_retains_fields_and_doctor_warns(tmp_path, monkeypatch):
    import json
    import sqlite3
    from contextlib import closing

    from click.testing import CliRunner

    from selvedge.cli import cli
    from selvedge.exporters.agent_trace import events_to_trace_records
    from selvedge.models import ChangeEvent

    db = tmp_path / "memory.db"
    monkeypatch.setenv("SELVEDGE_DB", str(db))
    token = "ghp_" + "Z" * 36
    event = ChangeEvent(entity_path="src/imported.py", change_type="reject", entity_type="file",
        reasoning="Synthetic historical decision", constraint="keep original; " + token,
        stale_when="only after the migration")
    trace = tmp_path / "trace.json"
    trace.write_text(json.dumps(events_to_trace_records([event.to_dict()])))
    runner = CliRunner()
    result = runner.invoke(cli, ["import", str(trace), "--format", "agent-trace"])
    assert result.exit_code == 0, result.output
    assert token not in result.output
    with closing(sqlite3.connect(db)) as conn:
        def snap():
            return (conn.execute("SELECT * FROM events ORDER BY id").fetchall(),
                    conn.execute("SELECT * FROM event_chain ORDER BY seq").fetchall())
        before = snap()
        saved = SelvedgeStorage(db, read_only=True).get_history(limit=10)[0]
        assert saved["constraint"] == event.constraint and saved["stale_when"] == event.stale_when
        result = runner.invoke(cli, ["doctor", "--json"])
        row = next(r for r in json.loads(result.stdout)["checks"] if r["label"] == "Secret-shaped content")
        assert row["status"] == "WARN" and "constraint:github-token" in row["detail"]
        assert token not in result.stdout and snap() == before


@pytest.mark.parametrize("pattern", ["a{999999999999999999999999}", "(" * 1200])
def test_decision_field_bad_custom_regex_does_not_fail_after_commit(tmp_path, monkeypatch, pattern):
    import sqlite3
    from contextlib import closing

    from click.testing import CliRunner

    from selvedge.cli import cli

    db = tmp_path / "memory.db"
    monkeypatch.setenv("SELVEDGE_DB", str(db))
    monkeypatch.setenv("SELVEDGE_REDACTION_PATTERNS", pattern)
    runner = CliRunner()
    result = runner.invoke(cli, ["log", "src/a.py", "add",
        "--entity-type", "file", "--constraint", "test"])
    assert result.exit_code == 0, result.exception
    assert "possible secret in decision fields" not in result.stderr
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM event_chain").fetchone()[0] >= 1


def test_bad_decision_field_regex_guided_json_still_commits_once(tmp_path, monkeypatch):
    import json

    from click.testing import CliRunner

    from selvedge.cli import cli
    from selvedge.models import ChangeEvent

    db = tmp_path / "memory.db"
    monkeypatch.setenv("SELVEDGE_DB", str(db))
    storage = SelvedgeStorage(db)
    original = storage.log_event(ChangeEvent(entity_path="src/a.py", change_type="reject"))
    monkeypatch.setenv("SELVEDGE_REDACTION_PATTERNS", "a{999999999999999999999999}")
    result = CliRunner().invoke(cli, ["supersede", "src/a.py", "--reasoning", "",
        "--constraint", "test", "--supersedes", original.id, "--json"])
    assert result.exit_code == 0, result.exception
    assert not result.stderr
    data = json.loads(result.stdout)
    assert data["constraint"] == "test" and data["supersedes"] == original.id
    rows = storage.get_history(limit=10)
    assert len(rows) == 2 and rows[0]["id"] == data["id"]
