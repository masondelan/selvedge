"""Actual verify/prune concurrency, version recognition, and read-only controls."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from selvedge import chain, verify
from selvedge.cli import cli
from selvedge.models import ChangeEvent
from selvedge.storage import SelvedgeStorage


@pytest.fixture
def db_path(tmp_path, monkeypatch):
    # URI special characters must remain an ordinary path, not query syntax.
    path = tmp_path / "fixture #1.db"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SELVEDGE_DB", str(path))
    monkeypatch.setenv("SELVEDGE_NO_TELEMETRY", "1")
    monkeypatch.setenv("SELVEDGE_NO_UPDATE_CHECK", "1")
    monkeypatch.setenv("SELVEDGE_QUIET", "1")
    monkeypatch.setenv("HOME", str(tmp_path))
    return path


def _seed(db_path: Path) -> SelvedgeStorage:
    storage = SelvedgeStorage(db_path)
    storage.log_event(ChangeEvent(
        id="fixture-event", entity_path="fixture.old", change_type="add",
        timestamp="2000-01-01T00:00:00Z", reasoning="Synthetic old fixture row.",
        git_commit="fixture",
    ))
    return storage


def _cli_verify():
    result = CliRunner().invoke(cli, ["verify", "--json"])
    assert result.exception is None or isinstance(result.exception, SystemExit), result
    parsed = json.loads(result.output)
    assert parsed["exit_code"] == result.exit_code
    return result.exit_code, {row["id"]: row for row in parsed["checks"]}


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_verify_snapshot_survives_legitimate_concurrent_prune(db_path, monkeypatch):
    """The chain page must not be older than the event table or coverage."""
    storage = _seed(db_path)
    assert _cli_verify()[0] == 0
    with storage._session() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"

    original = chain.core_hash_for_event_id
    pruned = False

    def interleave(conn, event_id):
        nonlocal pruned
        if not pruned:
            pruned = True
            # The chain page has already been fetched. A separate connection
            # runs the real supported destructive command against ONLY this
            # disposable fixture, with both explicit gates satisfied.
            env = dict(os.environ)
            env.update({
                "SELVEDGE_DB": str(db_path), "SELVEDGE_DESTRUCTIVE": "1",
                "PYTHONPATH": str(Path(__file__).resolve().parents[1]),
                "PYTHONDONTWRITEBYTECODE": "1",
            })
            proc = subprocess.run(
                [sys.executable, "-c", "from selvedge.cli import cli; cli()",
                 "prune", "--include-events", "--event-days", "1", "--yes", "--json"],
                env=env, cwd=db_path.parent, capture_output=True, text=True, timeout=20,
            )
            assert proc.returncode == 0, proc
            assert json.loads(proc.stdout)["events"]["pruned"] == 1
        return original(conn, event_id)

    monkeypatch.setattr(chain, "core_hash_for_event_id", interleave)
    code, checks = _cli_verify()
    assert pruned
    assert code == 0
    assert checks["chain_intact"]["status"] == "PASS"
    assert "2 chain record(s) verified, 1 chained event(s)" in checks["chain_intact"]["detail"]
    assert checks["chain_coverage"]["detail"] == "all 1 event row(s) have chain records"

    # The writer did commit; a NEW verification sees the complete tombstone.
    assert storage.count() == 0
    code, checks = _cli_verify()
    assert code == 0
    assert "3 chain record(s) verified" in checks["chain_intact"]["detail"]
    assert "1 pruned row(s) accounted for by tombstones" in checks["chain_intact"]["detail"]
    assert checks["chain_coverage"]["detail"] == "all 0 event row(s) have chain records"


@pytest.mark.parametrize("unsupported", ["canon", "kind"])
def test_self_consistent_unsupported_chain_is_not_verified(db_path, unsupported):
    _seed(db_path)
    with sqlite3.connect(db_path) as conn:
        if unsupported == "canon":
            # A future version signed with the same digest shape can be
            # mathematically self-consistent without a known interpreter.
            seq, kind, core, prev = conn.execute(
                "SELECT seq,kind,core_hash,prev_hash FROM event_chain ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            canon = "selvedge-chain/2"
            digest = chain.link_hash(core=core, kind=kind, prev=prev, seq=seq, canon=canon)
            conn.execute(
                "UPDATE event_chain SET canon=?,chain_hash=? WHERE seq=?",
                (canon, digest, seq),
            )
        else:
            # Preserve the real event and append an unknown boundary kind.
            prev_seq, prev = chain.read_head(conn)
            seq = prev_seq + 1
            kind, core = "future_record", chain.detail_core_hash({})
            digest = chain.link_hash(core=core, kind=kind, prev=prev, seq=seq)
            conn.execute(
                "INSERT INTO event_chain(seq,kind,event_id,core_hash,prev_hash,chain_hash,canon,detail) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (seq, kind, "", core, prev, digest, chain.CANON_VERSION, "{}"),
            )
    # Separate chain-format incompatibility from SQLite corruption or a
    # recognized v1 digest mismatch. Neither changed format is approved.
    before = _digest(db_path)
    code, checks = _cli_verify()
    assert code == 1
    assert checks["integrity_check"]["status"] == "PASS"
    assert checks["chain_intact"]["status"] == "FAIL"
    assert "unsupported chain format" in checks["chain_intact"]["detail"]
    assert "cannot verify with this Selvedge version" in checks["chain_intact"]["detail"]
    assert "core_hash mismatch" not in checks["chain_intact"]["detail"]
    assert _digest(db_path) == before


@pytest.mark.parametrize("journal_mode", ["wal", "delete"])
def test_verify_readonly_snapshot_sees_current_valid_store(db_path, monkeypatch, journal_mode):
    storage = _seed(db_path)
    # Keep a connection open in WAL mode so the new committed event resides
    # in the live WAL, not solely in the main file. Do not use immutable=1.
    anchor = sqlite3.connect(db_path)
    try:
        if journal_mode == "delete":
            assert anchor.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
        else:
            assert anchor.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
            anchor.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            anchor.execute("PRAGMA wal_autocheckpoint=0")
            storage.log_event(ChangeEvent(
                id="committed-wal-event", entity_path="fixture.new",
                change_type="add", reasoning="Committed WAL-only fixture row.",
                git_commit="fixture",
            ))
        wal = Path(str(db_path) + "-wal")
        expected = 2 if journal_mode == "wal" else 1
        paths = [db_path] + ([wal] if journal_mode == "wal" else [])
        if journal_mode == "wal":
            assert wal.stat().st_size > 0
        digests = {path: _digest(path) for path in paths}
        seen = []
        original = verify._check_integrity

        def observe(conn):
            seen.append((conn.in_transaction, conn.execute("PRAGMA query_only").fetchone()[0]))
            return original(conn)

        monkeypatch.setattr(verify, "_check_integrity", observe)
        # Source main + WAL bytes must be unchanged by the verifier. SQLite
        # may maintain shared-memory locks independently of database content.
        code, checks = _cli_verify()
        assert code == 0
        assert seen == [(True, 1)]
        assert checks["chain_intact"]["status"] == "PASS"
        assert checks["chain_coverage"]["detail"] == f"all {expected} event row(s) have chain records"
        assert {path: _digest(path) for path in paths} == digests
    finally:
        anchor.close()


def test_verify_supported_format_corruption_remains_distinct(db_path):
    _seed(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE events SET reasoning='Changed fixture reasoning.'")
    before = _digest(db_path)
    code, checks = _cli_verify()
    assert code == 1
    assert checks["integrity_check"]["status"] == "PASS"
    assert checks["chain_intact"]["status"] == "FAIL"
    assert "core_hash mismatch" in checks["chain_intact"]["detail"]
    assert "unsupported chain format" not in checks["chain_intact"]["detail"]
    assert _digest(db_path) == before
