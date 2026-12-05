# Regression notes — wiring and format reference

Read on demand. `SKILL.md` is the authoring policy; this file records the exact
mechanical contract.

## Wiring

`new-note.py --install` creates `.agents/notes/README.md` and a pre-commit hook.
The hook runs non-blocking discovery against staged paths first, then the
verifier. It does not edit agent instruction files. If the repo uses CI, add the same three steps:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- name: Suggest regression coverage
  continue-on-error: true
  run: >-
    python3 regression-notes/scripts/verify-notes.py --notes-dir .agents/notes
    --suggest --base "${{ github.event.pull_request.base.sha || github.event.before }}"
- name: Review stale notes
  continue-on-error: true
  run: >-
    python3 regression-notes/scripts/verify-notes.py --notes-dir .agents/notes
    --stale --base "${{ github.event.pull_request.base.sha || github.event.before }}"
- name: Verify regression notes
  run: python3 regression-notes/scripts/verify-notes.py --notes-dir .agents/notes
```

For push workflows, use `github.event.before`; for a new branch where that is
all zeroes, compute a fallback such as `HEAD^` before passing `--base`.

Check the wiring:

```bash
python3 regression-notes/scripts/verify-notes.py --notes-dir .agents/notes --check-install
```

A pre-commit hook or CI config satisfies the install check. Query-only commands
(`--suggest`, `--stale`, `--for-path`, `--metrics`, `--audit-commits`) do not.

## Header and lifecycle

Notes live at `{proposed,implemented,rejected,archived}/{class}/YYYY-MM-DD-topic.md`.
Classes are `bug-fix`, `spec-change`, `feature`, `architecture`, `process`,
`testing`, and `simplification`.

```markdown
# Agent Note: <title>

Status: implemented
Archived: YYYY-MM-DD
Superseded-by: successor.md
Partly-superseded-by: successor.md
```

Rules:

- Exactly one `Status:` line, on line 3, matching the lifecycle folder.
- Implemented and archived notes open with `## Problem` and require
  `## Decision` and `## Consequences`.
- `## Alternatives considered` is optional. Include it only when a real
  alternative was rejected.
- `bug-fix` notes require `## Verification` with at least one existing test path.
- `Proved:` is optional. If present it must not contain template placeholders.
- `path::anchor` bindings are checked in every section of implemented and
  archived notes. Missing files are errors under strict mode; missing anchors
  warn unless `--strict-anchors` is set.
- `Partly-superseded-by` requires a `## Superseded` section.
- Supersede pointers resolve, are not self-references, and form no cycle.
- Note basenames are unique across the tree.
- Only `.md` notes are checked; `*.zh.md` translations are skipped.
- Archived notes are sealed in `archived/manifest.json`; modification or deletion
  fails unless retired through `new-note.py --retire`.

## Binding grammar

```markdown
- `tests/test_login.py::test_retry_after_lockout`
```

The anchor is a plain substring of the file, so the same grammar works across
languages. A bare `tests/test_login.py` binds the file. Machine-absolute paths
and URLs are references, not bindings.

`--dump-anchors` prints live bindings for a repo-side test-list intersection.
Archived notes are skipped because they are sealed history.

## Advisory reports

```bash
python3 "$SCRIPTS/verify-notes.py" --suggest
python3 "$SCRIPTS/verify-notes.py" --stale
python3 "$SCRIPTS/verify-notes.py" --metrics
python3 "$SCRIPTS/verify-notes.py" --audit-commits 100
python3 "$SCRIPTS/verify-notes.py" --for-path path/to/file.go
```

- `--suggest` reports code changes without test changes and bound notes that may
  need review. It never fails.
- `--stale` is the friendly alias for `--bound-changes`.
- `--metrics` reports volume, hot files, duplicate bindings, and bug-fix notes
  without a test.
- `--audit-commits` reports fix-shaped commits with neither note nor test. A test
  is sufficient; do not add a note just to silence the report.
- `--for-path` is a reverse lookup for relevant notes. It is available on demand,
  not a mandatory pre-edit command.

## Optional gates and baselines

Hot bindings are advisory by default. Opt in when a repository wants a hard cap:

```bash
python3 "$SCRIPTS/verify-notes.py" --max-bindings 3
```

`--max-bindings 0` disables the cap. `--metrics` remains the default report.

Adopt incrementally with a baseline:

```bash
python3 "$SCRIPTS/verify-notes.py" --baseline .agents/notes-baseline.json --update-baseline
python3 "$SCRIPTS/verify-notes.py" --baseline .agents/notes-baseline.json
```

Errors are never baselined. `--changed-only` limits warnings to changed notes but
always checks errors across the tree.

## Archive seal

`--archive` moves the note, adds `Archived:` and `Superseded-by:`, verifies, and
seals in one step. `--seal` records SHA-256 over LF-normalized content. `--reseal`
is only for tooling migrations. `--retire` removes an archived note and records
the retirement in the manifest.

## Changing the verifier

Run:

```bash
PYTHONUTF8=1 python -X utf8 -m unittest discover -s regression-notes/tests
```

New language-shaped heuristics must be warnings with an opt-out. Errors are for
structural facts the grammar fully determines. Keep the scripts dependency-free
and portable; git is an optional fast path with a walk fallback.
