# Which attempt is a verdict about?

Attribution, project isolation and chronology ask one question, so they share
one rule. It lives in `selvedge/attribution.py`. Recall, status, blame, diff,
stale, the session digest, the edit hook, the ledger, the Markdown export and
every write path use it. `tests/test_verdict_surfaces.py` builds random
histories and holds all of them to the same answer.

## The rule

1. **A verdict is a fact about itself.** Every `reject` and `revert` is its own
   row with `confidence: "exact"`. What it says about any other row is inferred
   and never `exact`. A `reject` is never tied to an attempt, because nothing
   recorded says which option it turned down.
2. **Projects and entities are separate.** An event labeled `alpha` and one
   labeled `beta` never affect each other. If only one side has a label, the
   connection is unknown. Unknown can appear at `proximity_low`. It never changes
   a status. In the same way, adding `users.name` says nothing about a revert on
   `users.email`.
3. **A supersede re-opens only what it names.** The link must point to a stored
   event on the same entity, or a dotted child of it, with the same label, and
   must not lead back to itself, through old links or new ones. This is checked
   inside the write lock on every path: single, batch and import. If several name
   one verdict, every reader credits the first one written. Releases up to 0.3.22
   stored links unchecked. Readers skip one that crosses entities or named
   projects, and keep one with a label missing: the author named the id, so it
   is a record, not a guess.
4. **A rejection stands until a supersede names it.** A later change does not say
   which rejection it overrides, so it clears none. A removal or `revert` is
   different: it stops standing once something live follows it, because the
   entity is visibly back.
5. **A wrong date cannot clear a rejection.** A future-dated or unreadable row
   goes right after the last event of its own entity written before it. Anything
   that looks like a date but is not one, such as `2026-99-99`, is unreadable. A
   link by id needs no date at all.
6. **Screens print no more than the rule says.** A verdict that a filter left out
   is named, with its project. A stored link that readers skip is not printed as
   a revision. The edit hook names an earlier attempt only when recall would
   show it by default.
7. **One answer, one state.** A read that takes several queries makes them in one
   transaction, so it describes the store before a write or after it, never both.

## What callers will notice

| Situation | 0.3.22 | Now |
|---|---|---|
| Add Redis, then reject memcached | Redis is `reverted / exact` | memcached is `rejected / exact`; Redis is `active`, shown at `proximity_low` |
| One attempt, then a revert | One row, `exact` | Two rows: the revert `exact`, the attempt `proximity_high` inside the window |
| Several attempts, then one revert | All `exact` | The revert `exact`, the attempts `proximity_low` |
| Supersede without a project, one label in the history | Stored without a label | Takes that label |
| Supersede without a project, several labels | Takes the newest verdict | Refused; the error names the id to pass |
| Supersede without an id, one verdict with a future or unreadable date | Takes the latest date | Refused; the error names the id to pass |
| Two rejections, one re-opened | Status `reopened`, digest empty, hook allows the edit | Status `reverted`, the other rejection shows in both |
| Reject, then any later change | Status `active`, digest empty | Status `reverted` until a supersede names the rejection |
| Supersede without an id, repeated | Re-opens the same verdict again | The same while nothing else stands; refused, naming the id, once an older verdict does |
| Edit hook on a rejection | Prints an earlier change as `tried:` | Prints the rejection alone |
| Supersede on `users` naming a verdict on `users.email` | Recall and digest still say rejected | Re-opened everywhere |
| `blame` on an entity two projects share | One project's row, another's status | The status belongs to the row |
| Revert `users.email`, then add `users.name` | `users` is `active` | `users` is `reverted`, and the line names `users.email` |
| Markdown export with `--since`, `--limit` or `--entity` | Status from the rows exported | Status from the whole history; a deciding event that is not listed is named |
| Several projects on one entity, on any screen | No label | The project is printed beside the decision |
| Ledger, for a stored link that re-opens nothing | `Explicitly supersedes` | `Link ignored`, or that the event is not in the store |
| One unreadable date | `stale_decisions` raises | Only that row's time-based rules are skipped |
| Bad `supersedes` through `log_event` or a batch | Stored | Refused |
| Unreadable legacy timestamp | Can raise and hide the path | Read, never high confidence |

`get_decision_status` gains three keys, `project`, `event_id` and `attempt_id`,
and optional `project` and `exact` arguments. Ledger events gain
`supersedes_link`: `valid`, `invalid`, `missing` or empty. There is no schema change,
migration, dependency or new tool. Stored history is not edited. Links between
entities or named projects that 0.3.22 already stored stay in the log, and
readers skip them.

## Decisions to confirm

1. **Adding something you once rejected does not clear the rejection.** The edit
   hook keeps asking for a `prior_attempts` check on that entity until someone
   records a supersede. The alternative is what 0.3.22 does: any later change,
   even an unrelated one, silently clears every rejection on the entity.
2. **Mixed labels in one repo.** Labeled and unlabeled events on one path are
   treated as separate. A store that starts using labels partway through keeps
   its old unlabeled rejections standing until someone re-opens them by id.
3. **Future-dated verdicts can be re-opened by id.** The earlier chronology
   candidate refused this. Refusing leaves the rejection stuck until its date
   passes, and also fails when two events share a clock tick.
4. **`stale_decisions` is scoped without a filter too.** The earlier candidate
   scoped it only when `project` was passed, which leaves the default call
   expiring one project's decision on another project's change.
5. **A parent entity reports its children's standing verdicts.** Status on
   `users` is `reverted` while `users.email` has a standing `reject` or `revert`,
   and the status line names the child. A child's plain removal does not count
   once anything else happens: dropping a column rejects nothing about the table.
   `blame` looks at the exact entity only.
6. **Stored links with one label missing still count.** The alternative is to
   ignore them, which brings back rejections that someone re-opened by id.

## Not covered

- A clock that ran fast and was then corrected, once its date has passed: a
  later add dated before it can read as older. A rejection's own row stays right.
- A labeled path for a `reject` to name the attempt it means. That needs a new
  input, so it is a separate proposal.
- `diff`, `history`, `search` and `changeset` list rows by stored date, as before.
- `render_markdown` called without a store, on events whose dates are wrong.
  Event rows carry no write order, so such a verdict is shown as standing. The
  `export` command always uses the store.
- An old link to an id that is not in the store, if an event is later written
  with exactly that id. The link then counts, because it names the event.
- Success receipts (#145) and the Explorer (#129).
