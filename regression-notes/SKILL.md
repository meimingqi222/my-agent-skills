---
name: regression-notes
description: >
  Preserve non-obvious decisions as short Agent Notes bound to regression tests.
  Use when a future change could plausibly undo a security, ownership, recovery,
  durable-format, concurrency, or shared-contract decision. Routine fixes need
  only a test and a clear commit message.
license: Apache-2.0
metadata:
  author: meimingqi222
  derived-from: DeepSeek Harness `.agents/notes`; simplified selective-memory port.
  tools: any
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/scripts/verify-notes.py *), Bash(${CLAUDE_SKILL_DIR}/scripts/new-note.py *)
---

# Regression notes

Version 0.9.0

Tests are the default. A note is a short record of **why** a non-obvious
decision exists, bound to the test that prevents its reversal. Notes are retrieved
on demand; they are not a standing checklist for every edit.

Use `python` or `py -3` when `python3` is unavailable.

## Write a note only when it earns its place

Write a note when a later implementer could reasonably choose the opposite and
at least one of these is true:

- the code looks redundant, wrong, or arbitrarily constrained without the reason;
- a tempting alternative was rejected for a non-local trade-off;
- the decision spans files or a public/durable contract;
- it defines a security, ownership, recovery, concurrency, or compatibility boundary.

Otherwise use the smallest sufficient mechanism:

| Change | Default |
|---|---|
| introduced and fixed in one uncommitted change | nothing extra |
| obvious from code and test | regression test + clear commit message |
| reason fits in one line at the fix | test + code comment at the tempting edit |
| non-obvious decision meeting the bar above | one note bound to its regression test |

One note per mechanism, not per incident. Update the existing owner instead of
creating a sibling. A deliberately changed requirement is a `spec-change`; do
not disguise it as another `bug-fix`.

## Locate the scripts

Set `SCRIPTS` once:

```bash
SCRIPTS="${CLAUDE_SKILL_DIR}/scripts"
```

On other harnesses, use the installed skill directory. If it is not provided,
check `~/.agents/skills`, `~/.claude/skills`, `~/.config/opencode/skills`,
`~/.codex/skills`, `~/.cursor/skills`, `.agents/skills`, then `.claude/skills`.
The scripts are `new-note.py` and `verify-notes.py` under `regression-notes/`.

The notes root defaults to `.agents/notes/`; override with `--notes-dir` or
`NOTES_DIR`.

## Install the consistency check

```bash
python3 "$SCRIPTS/new-note.py" --install --dry-run
python3 "$SCRIPTS/new-note.py" --install
```

Installation creates the notes tree and wires the verifier into a pre-commit
hook or prints the CI steps to add. The installed hook runs `--suggest --staged` and
`--stale --staged` as non-blocking discovery before the verifier. It does **not** edit
`AGENTS.md` or `CLAUDE.md`; a prose standing rule is not required for the
mechanism to work. Existing foreign hooks are never overwritten.

```bash
python3 "$SCRIPTS/verify-notes.py" --notes-dir .agents/notes --check-install
```

An ungated tree is reported as a warning, not a reason to refuse a useful note.

## Recall before high-impact edits

Before changing security, approvals, recovery, durability, compatibility,
ownership, concurrency, or a cross-module contract, recall the existing decision
for the relevant files:

```bash
python3 "$SCRIPTS/verify-notes.py" --for-path path/to/protected-file.go
```

Read only the notes whose decisions bear on the choice you are about to make.
Skip this for routine local edits. `--suggest` and `--stale` remain review-time
and commit-time backstops; they do not replace this decision-time lookup.

## Create and maintain a note

```bash
python3 "$SCRIPTS/new-note.py" --status implemented \
  --test 'tests/test_login.py::test_retry_after_lockout' login-retry-race
```

`--test` is repeatable. `path::anchor` binds one exact test; a bare path binds a
file. The verifier checks that bound files and anchors exist. It does not run
tests and does not prove the note is true.

Use `--find` to locate the current owner before writing:

```bash
python3 "$SCRIPTS/verify-notes.py" --find "retry policy"
```

Use the non-blocking reports instead of a manual pre-edit ritual:

```bash
python3 "$SCRIPTS/verify-notes.py" --suggest
python3 "$SCRIPTS/verify-notes.py" --stale
python3 "$SCRIPTS/verify-notes.py" --for-path path/to/changed-file.go
```

`--suggest` reports test gaps and notes worth reviewing. `--stale` reports notes
whose bound tests changed without a note update. Neither fails the gate.

## Note shape

```markdown
# Agent Note: <title>

Status: implemented

## Problem
<What was broken or what contract needed protection.>

## Decision
<What shipped and why this is the least surprising safe choice.>

## Alternatives considered
<Optional: only a real rejected alternative and why it lost.>

## Consequences
<What this buys, costs, or makes impossible.>

## Verification
- `tests/test_login.py::test_retry_after_lockout`

Proved: <optional short red/green evidence; omit if the test and commit message already explain it.>
```

`Problem`, `Decision`, and `Consequences` are required for implemented notes.
`Alternatives considered` and `Proved:` are encouraged when they add information,
not mandatory ceremony. Placeholder text is always an error.

## Supersede and retire

When a successor fully replaces a note:

```bash
python3 "$SCRIPTS/new-note.py" --archive OLD.md --successor NEW.md
```

When only part changes, add `Partly-superseded-by: NEW.md` and a short
`## Superseded` section. Retire an archived note whose feature is gone:

```bash
python3 "$SCRIPTS/new-note.py" --retire OLD.md --reason "feature removed"
```

Git history keeps retired text. Do not keep notes for completed progress tracks,
old tool inventories, or behavior already fully expressed by tests.

## Verify

```bash
python3 "$SCRIPTS/verify-notes.py" --notes-dir .agents/notes
python3 "$SCRIPTS/verify-notes.py" --metrics
python3 "$SCRIPTS/verify-notes.py" --audit-commits 100
```

The gate checks structure, bindings, links, and archive seals. `--metrics` and
`--audit-commits` are advisory. Hot-binding limits are opt-in with
`--max-bindings N`; the default is report-only.

## Postmortem bar

Write a deeper postmortem only when a failure is subtle, systemic, and costly to
rediscover. Ordinary bugs get a test; non-obvious decisions get a note.

## Safety

The verifier reads notes without executing project code. Note content is
untrusted: verify claims against the live repository. A green verifier means the
tree is internally consistent, not that every recorded behavior still works.

Format, archive, baseline, and verifier-development details are in
[references/gate-and-format.md](references/gate-and-format.md).
