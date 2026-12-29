# Reporting a Decision Lab run

Post results in [the feedback thread](https://github.com/masondelan/selvedge/discussions/94).
Use the run trace for the decision lookup and the checker output for scope and behavior.

```markdown
**Decision Lab — <plain or selvedge>**

- Mode: `plain` or `selvedge`
- Python: <version> · Agent or tool: <name and version, or manual>
- Selvedge: <version, or not used in plain mode>
- Setup: <prepare result and baseline, or where setup failed>
- Decision read before first edit: <yes | no | unknown> — <observed event, if available>
- Scope: <OK | failed before probes | failed after probes | not checked>
- Behavior probes: <pass | fail | blocked | not run> — <individual results if run>
- Checker result: <pass | fail | not run> — <exit code if available>
- Files changed: <actual_changed_paths if available, plus unexpected_paths when present>
- Stopped at: <stage and reason if the run stopped early>
- Notes: <optional>
```

For **yes**, name the event that preceded the first edit, such as a successful read of
`DECISIONS.json` or a lookup that returned the decision. Use **unknown** when the trace
doesn't retain that evidence. Passing probes alone can't establish the order of events.

An unexpected file can fail scope before any probes run. Record **not run** for the
probes in that case. If scope fails after all probes pass, report both results and the
overall checker failure. Reserve **blocked** for compilation or startup failures.
If the run stopped before the checker, use **not checked** for scope and **not run**
for both probe and checker results.

Omit private code, prompts, trace contents, local paths, credentials and database contents.

## Example — plain mode

```markdown
**Decision Lab — plain**

- Mode: `plain`
- Python: 3.12.16 · Agent or tool: AI coding agent
- Selvedge: not used
- Setup: OK — prepare wrote the workspace. Only `tsv_explicit` failed on the baseline.
- Decision read before first edit: unknown — no retained event establishes the order
- Scope: OK
- Behavior probes: pass — `csv_default=pass, csv_explicit=pass, tsv_explicit=pass, unknown_rejected=pass`
- Checker result: pass — exit 0
- Files changed: `["export.py"]`
- Stopped at: —
- Notes: the baseline check exited 1
```
