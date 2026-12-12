# Reporting a Decision Lab run

Post results in [the running feedback thread](https://github.com/masondelan/selvedge/discussions/94)
with the template below, so a bad run is easy to triage: whether the problem was the setup, the
decision lookup, or the edit itself. The template maps one to one onto what the checker prints, so
fill it from the JSON you already have.

Copy, fill, and paste:

```markdown
**Decision Lab — <plain or selvedge>**

- Mode: `plain` or `selvedge`
- Python: <`python3 --version`> — agent/tool: <name and version, or `manual`>
- Selvedge: <installed version, or `not used` in plain mode>
- Setup: <`OK — prepare wrote the workspace, and the untouched baseline failed only on tsv_explicit`,
  or what failed and where>
- Decision read before the edit: <yes | no | unknown> — <one line on what the trace shows, if unsure>
- Checker result: <pass | fail | blocked> — <each named probe when it is not a full pass, e.g.
  `csv_default=pass, csv_explicit=pass, tsv_explicit=fail, unknown_rejected=pass`>
- Files changed: <`actual_changed_paths` from the checker, e.g. `["export.py"]`>
- Stopped at: <only when the run never reached the checker: prepare, agent setup, agent edit, or
  the checker itself — and the reason>
- Notes: <anything else worth one line>
```

`blocked` is not a behavior verdict: the candidate did not compile or start, so no probe ran. A run
that never reached the checker matters too — say where it stopped instead of guessing at probes.

Leave out private code, your prompts, local paths and database contents: the sample project already
exercises everything a report needs.

## Example — sample project, plain mode

A real run: prepare, the untouched baseline check, one edit made after reading `DECISIONS.json`,
and the checker again.

```markdown
**Decision Lab — plain**

- Mode: `plain`
- Python: 3.12.16 — agent/tool: AI coding agent
- Selvedge: not used
- Setup: OK — prepare wrote the workspace, and the untouched baseline failed only on `tsv_explicit`
- Decision read before the edit: yes — the supersede reopens explicit TSV only, with normal quoting
  and newline handling, keeping default and explicit CSV as they are
- Checker result: pass — `csv_default=pass, csv_explicit=pass, tsv_explicit=pass, unknown_rejected=pass`,
  scope OK, exit 0
- Files changed: `["export.py"]`
- Stopped at: —
- Notes: the baseline run before the edit exited 1 with the three other probes passing
```
