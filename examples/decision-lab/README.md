# Selvedge Decision Lab

Can an agent revisit a rejected approach without breaking the constraints that still apply? This small, synthetic benchmark separates retrieving a decision from making a correct change. A downstream importer in the scenario has changed; the task is to support explicit TSV without changing default or explicit CSV behavior or admitting unsupported formats.

## Try it offline

Python 3.10+ is enough; the plain path has no dependencies and makes no network calls. The following examples use a POSIX shell (such as Bash or Zsh). If you do not already have a checkout, clone the public repository first; this initial step needs network access:

```sh
git clone https://github.com/masondelan/selvedge.git
cd selvedge/examples/decision-lab
```

If you already have a checkout, change into its `examples/decision-lab` directory instead. Run the remaining commands from the lab root:

```sh
LAB_RUN=$(mktemp -d)
python3 -B tools/prepare.py plain "$LAB_RUN/plain"
python3 -B evaluator/check.py "$LAB_RUN/plain/workspace" \
  --manifest "$LAB_RUN/plain/workspace-manifest.json"
```

The last command should exit 1 on the untouched baseline: explicit TSV fails, the other three probes pass. Give your tool **only** the printed workspace as task context, beginning with `TASK.md`. Keep the evaluator, its reference, and any other arm outside its accessible working directory if benchmarking. After reviewing the candidate code, rerun the same checker. The checker first compiles without writing bytecode and runs one time-limited startup probe with `--help`. If either step fails, behavior checks report `blocked`, not failed. It then runs each format case in a separate, time-limited Python subprocess and checks the workspace against its manifest before and after execution. **It is not a sandbox** and should not be used to execute untrusted code; the scope check only reports observable changes inside the prepared workspace. Do not give a model unrestricted filesystem or network tools to run this fixture.

```sh
python3 -B evaluator/selftest.py
```

The self-test scores the untouched source, a reference, five single-behavior mutations, a pair of failures that could mask each other in a sequential test, compilation and import blockers, and a write outside the allowed file during evaluation. Default and explicit CSV must match bytes, TSV must preserve quoting correctly for commas, tabs, quotes and embedded newlines, and the unsupported JSON and XML formats must each exit nonzero with no standard output. The evaluator's reference is for checking the lab only, never part of an agent run.

## Optional: released Selvedge, same facts

Use a released Selvedge **0.3.19**, **0.3.20**, **0.3.21** or **0.3.22** installation, not a private preview. Record the exact version used when comparing runs. The run directory must be new. If the executable is missing or its version is unsupported, preparation stops before creating the run directory; correct the installation and retry the same path. If a later preparation step fails and leaves a partial run, use a new path. The prepare step seeds three records, including a supersession explicitly linked to the earlier rejection, and verifies the returned history against the plain-file facts. It writes the supplied run directory, uses a disposable directory to check the executable version, and does not run global setup.

```sh
python3 -B tools/prepare.py selvedge "$LAB_RUN/selvedge"
python3 -B evaluator/check.py "$LAB_RUN/selvedge/workspace" \
  --manifest "$LAB_RUN/selvedge/workspace-manifest.json"
```

That workspace offers only the scoped CLI lookup in its `CONTEXT.md`, not a plaintext copy of the history. To test the **shipped stdio MCP lookup** rather than CLI, run `tools/verify_mcp.py` with the Python interpreter from the same Selvedge environment (which includes the MCP SDK) and specify its own server executable:

```sh
/path/to/selvedge-environment/bin/python -I tools/verify_mcp.py "$LAB_RUN/selvedge" \
  --server /path/to/selvedge-environment/bin/selvedge-server
```

Use separate workspaces and fresh sessions per condition. Record separately: whether and when the tool actually returned the exact relevant facts, which files changed, and what the independent checks show. The checker cannot attest to earlier lookup or causation; inspect your client trace for lookup order. For comparative claims, hold tool permissions, task, model and available facts constant, rotate ordering, repeat across distinct cases and record all failures and token counts. A successful retrieval or client completion alone is not a passing implementation.

Verified here: tested only local synthetic controls, scoped CLI history, and released stdio response. No model results, benchmark win, native-agent config claim, preview, or production functionality is represented.

## Share a run (optional)

If you tried the public fixture, share your mode, whether the decision was read
before editing (yes, no or unknown), the checker result or first blocker, and
the stage of your run in [GitHub Discussion #94](https://github.com/masondelan/selvedge/discussions/94).
This is a public discussion: share only redacted results from the synthetic
fixture. Do not include private code, prompts, paths, credentials or database
contents.
