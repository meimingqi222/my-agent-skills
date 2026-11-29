---
name: regression-notes
description: >
  Record non-obvious decisions behind behavior others rely on — a bug fix, a
  requirement change, or an architecture choice — as Agent Notes bound to
  regression tests so later AI-driven changes cannot silently undo them. Use
  when fixing a bug a future change could plausibly revert, changing a
  requirement, reviewing such a change, verifying a notes tree, or asking when
  to write a postmortem. Do not use for routine fixes a test and commit message
  already explain, feature docs, or changelogs.
license: Apache-2.0
metadata:
  author: meimingqi222
  derived-from: >
    DeepSeek Harness `.agents/notes` Agent Note system (bug-fix class, format
    gate, regression binding, postmortem bar); lightweight, dependency-free port.
  tools: any
  # Claude Code v2.1.129+ expands ${CLAUDE_SKILL_DIR} here so the verifier runs
  # without a permission prompt; other harnesses ignore this field.
allowed-tools: Bash(${CLAUDE_SKILL_DIR}/scripts/verify-notes.py *), Bash(${CLAUDE_SKILL_DIR}/scripts/new-note.py *)
---

# Regression notes

Version 0.8.0

Use `python` or `py -3` when `python3` is unavailable (stock Windows).

A lightweight port of the DeepSeek Harness Agent Note loop: a change whose reason a later change could lose ships **one note (the why) + one regression test (the lock)** in the same change. The note records the decision; the test pins the behavior. The class decides which kind of decision it is: `bug-fix` for a broken contract, `spec-change` for a deliberately changed requirement, `feature`/`architecture` for new design.

## When to write a note

Notes are the exception, tests are the default. A note is read before every edit to the files it cites, so each one costs every future change a little attention; a tree with a note per bug turns a hot file's lookup into hundreds of entries nobody reads. Decide per change:

| The change… | Write |
| --- | --- |
| was introduced and fixed inside the same uncommitted change | nothing — it never reached anyone |
| is obvious from the code and its test | a regression test (prefer one more assertion in an existing test over a new file) and a clear commit message |
| has a reason that fits in one line at the fix | that test, plus a code comment at the fix — the comment sits exactly where the tempting edit happens |
| is a decision a later change could plausibly undo: the fixed code looks redundant or wrong, a tempting alternative was rejected, a trade-off was made (e.g. performance for correctness), or the change spans files or a shared contract/format | a note bound to its regression test |
| intentionally changes a behavior a note or test already pins (a requirement/spec change) | update that note and its bound test in the same change; if the old decision is retired, archive it with `Superseded-by` and record the new contract as a `spec-change` note — never add a sibling `bug-fix` note |

Before writing a note, find the note that already owns the mechanism (`--find`, or the owners listed when `new-note.py` refuses a duplicate) and update it instead. One note per mechanism, not one per incident. `new-note.py` now refuses to scaffold a sibling when the same test file is already bound; pass `--allow-duplicate "<why this is a new mechanism>"` only when the split is genuinely intentional.

## Installing into a repository

The skill only works if it is required, not merely available. Install it in one step (after resolving `$SCRIPTS`, see [Locate the scripts](#locate-the-scripts)), from the repository root:

```bash
python3 "$SCRIPTS/new-note.py" --install --dry-run   # show what would change
python3 "$SCRIPTS/new-note.py" --install             # notes tree + pre-commit hook + standing rule, then --check-install
```

`--install` creates the notes tree, writes a pre-commit hook that runs the verifier (honouring `core.hooksPath`), and appends a standing rule to `AGENTS.md` (or an existing `CLAUDE.md`). It never edits an existing hook — it prints the line to add instead — and never duplicates a rule already present.

The standing rule it writes, the hook, CI and packaging-script alternatives, and the two rules that keep the wiring cheap are in [references/gate-and-format.md](references/gate-and-format.md#wiring-the-gate-by-hand).

**You have not installed this skill until you can name the command that runs the verifier without an agent deciding to.** If the answer is "the agent runs it when it remembers", the gate does not exist — that is the failure this skill was built to prevent. Since the tooling can detect the difference, it now acts on it: `new-note.py --status implemented` refuses in a repository with no hook and no CI job, and prints the wiring report so the gap is visible at the moment it matters.

## Locate the scripts

The scripts live next to this file. Never glob for them first — resolve once, cheapest source first:

**Amp:** use the base directory supplied when this skill is loaded and set `SCRIPTS="<skill-base-directory>/scripts"`. Managed skills live in revision-specific caches; do not search for a literal `regression-notes/` directory or hard-code a cache revision. The examples below are for other harnesses or a vendored copy.

1. **Claude Code v2.1.64+** — the harness already expanded `${CLAUDE_SKILL_DIR}` to this skill's directory when it loaded this file. Use it directly and skip the rest:

   ```bash
   SCRIPTS="${CLAUDE_SKILL_DIR}/scripts"
   ```

2. **Other harnesses** — `~/.agents/skills` is the Agent Skills open-standard location that `npx skills` installs to for most agents; a few agents use their own directories instead. Test the standard locations in one command (sh/bash; on Windows use Git Bash, or the PowerShell equivalent below); it exits at the first hit, and globs only as a last resort:

   ```bash
   for d in "${CLAUDE_SKILL_DIR:-}" "$HOME/.agents/skills" \
            "$HOME/.claude/skills" "$HOME/.config/opencode/skills" \
            "$HOME/.codex/skills" "$HOME/.cursor/skills" \
            ".agents/skills" ".claude/skills"; do
     [ -f "$d/regression-notes/scripts/verify-notes.py" ] \
       && SCRIPTS="$d/regression-notes/scripts" && break
   done
   if [ -z "${SCRIPTS:-}" ]; then
     path=$(find "$HOME" . -maxdepth 6 -path '*/regression-notes/scripts/verify-notes.py' -print -quit 2>/dev/null)
     [ -n "$path" ] && SCRIPTS=$(dirname "$path")
   fi
   ```

   PowerShell equivalent:

   ```powershell
   $roots = @(
       $env:CLAUDE_SKILL_DIR,
       (Join-Path $env:USERPROFILE ".agents\skills"),
       (Join-Path $env:USERPROFILE ".claude\skills"),
       (Join-Path $env:USERPROFILE ".config\opencode\skills"),
       (Join-Path $env:USERPROFILE ".codex\skills"),
       (Join-Path (Get-Location) ".agents\skills")
   ) | Where-Object { -not [string]::IsNullOrEmpty($_) }
   $hit = $roots | ForEach-Object { Join-Path $_ "regression-notes\scripts\verify-notes.py" } |
       Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
   if (-not $hit) { throw "Could not locate regression-notes/scripts/verify-notes.py" }
   $SCRIPTS = Split-Path -Parent $hit
   ```

The notes root defaults to `.agents/notes/` and is overridable per call with `--notes-dir` or globally with the `NOTES_DIR` environment variable.

## Start here

When fixing a bug, scaffold a note and bind it to a regression test:

```bash
python3 "$SCRIPTS/new-note.py" --status implemented --test tests/test_login.py login-retry-race
```

`--test` is repeatable and pre-fills `## Verification` with real test paths. Write `--test 'tests/test_login.py::test_retry_after_lockout'` to bind one exact test (see [Regression binding](#regression-binding)). Strict verification still fails until the test file exists and the `Proved:` line records the real red run in place of the template placeholder.

`--class` accepts any class in the closed set below; non-`bug-fix` classes use `templates/generic.md` and carry no `## Verification` requirement.

`--status implemented` **refuses when nothing runs the verifier** (no pre-commit
hook, no CI job): a note in an ungated tree is never checked by anything, which
is the failure the gate exists to prevent. It prints the wiring report and exits
non-zero. `--allow-ungated "<why>"` is the explicit escape for a tree that is
deliberately ungated (a scratch directory, a one-off audit). `--status proposed`
and `rejected` are unaffected: a proposal claims nothing about being verified.

A rejected proposal:

```bash
python3 "$SCRIPTS/new-note.py" --status rejected --reason "duplicates the retry policy" login-retry-race
```

Find the note that already owns a decision before writing a new one:

```bash
python3 "$SCRIPTS/verify-notes.py" --notes-dir <notes-dir> --find "retry policy"
```

`--find` matches a regex against note filenames and bodies, and prints each hit's path, title, decision, and cited tests. There is no index file to maintain — the tree is the index, and this is how you search it.

Verify the tree:

```bash
python3 "$SCRIPTS/verify-notes.py" --notes-dir <notes-dir>
```

Exit non-zero means red. The gate needs exactly one line:

```bash
python3 regression-notes/scripts/verify-notes.py --notes-dir .agents/notes
```

If the notes directory may legitimately be absent during a dry run, use `--allow-missing`; do not use that flag in the commit gate.

## Layout and format

Notes are path-encoded as `{proposed,implemented,rejected,archived}/{class}/yyyy-mm-dd-topic.md`:

- **Lifecycle** is the status:
  - `proposed/` (`Status: proposed`) → `implemented/` (`Status: implemented`) → `archived/` (`Status: implemented` + `Archived: YYYY-MM-DD`). Moving `proposed/` → `implemented/` means rewriting `## Proposal` into a present-tense `## Decision` and folding `## Acceptance criteria` / `## Risks` into `## Consequences`.
  - `rejected/` (`Status: rejected — <why>`) keeps proposal-time sections (`## Problem`, `## Proposal`, `## Alternatives considered`, optionally `## Acceptance criteria` / `## Risks`) and is kept only while the losing proposal remains a tempting mistake.
  - `archived/` notes are frozen: once they carry `Archived: YYYY-MM-DD` they must not be edited again, and every archived note must be sealed (see below).
- **Class** is closed: `bug-fix, spec-change, feature, architecture, process, testing, simplification`. `spec-change` records a deliberate requirement change; it uses the generic skeleton and therefore has no `Proved:` red-run requirement, but the test that pinned the old behavior must still be updated (and the old note archived or marked `Partly-superseded-by`) in the same change. Adding a class requires updating this file and the `CLASSES` constant in `verify-notes.py` together; `new-note.py` reads the set from the verifier, so it cannot drift.

Every note follows one skeleton. `bug-fix` uses `templates/bug-fix.md`; the other classes, including `spec-change`, use `templates/generic.md`, which is the same skeleton minus `## Verification` (only `bug-fix` binds a test):

```markdown
# Agent Note: <title>

Status: implemented

## Problem
## Decision
## Alternatives considered
## Consequences
## Verification        # bug-fix only
```

The header block, every rule the verifier enforces, its advisory warnings, and the flags that keep a large tree quiet (`--baseline`, `--changed-only`, per-note `verify-disable`) are in [references/gate-and-format.md](references/gate-and-format.md#header-block-and-verifier-rules).

## Archiving and retiring

Archive a fully superseded note in one step — move, header, and seal together:

```bash
python3 "$SCRIPTS/new-note.py" --archive 2026-09-01-old-decision.md --successor 2026-09-09-new-decision.md --notes-dir <notes-dir>
```

Archived notes are sealed in `archived/manifest.json` and frozen. When the code an archived note describes is gone, retire it so the archive does not only grow:

```bash
python3 "$SCRIPTS/new-note.py" --retire 2025-03-01-old-cache.md --reason "cache layer removed" --notes-dir <notes-dir>
```

Sealing, resealing, and retirement rules are in [references/gate-and-format.md](references/gate-and-format.md#sealing-the-archive).

## Keep the corpus current

A note that contradicts the code is worse than no note: an agent following stale authority will regress the fix.

Before creating a note, search the tree for an existing note that owns the same decision or mechanism (`--find` above). Update that note in the same change instead of duplicating it. `new-note.py` refuses to scaffold a sibling when the same test file is already bound; `--allow-duplicate "<why>"` is the explicit escape hatch for a genuinely separate mechanism.

When a later decision replaces an earlier one, record the link in the header so the old note cannot be read as current authority:

- **Fully superseded** — consolidate the unique rationale, alternatives, consequences, and verification into the new owner, then run `new-note.py --archive <old>.md --successor <new>.md` (moves to `archived/`, adds `Superseded-by:`, seals). The old note keeps its history; the pointer says who owns the decision now.
- **Partly superseded** — the successor covers one branch, and the rest still holds. Add `Partly-superseded-by: <successor>.md` and a `## Superseded` section saying which part is dead. Leave the note in `implemented/`: it is still live authority for the rest.

Do not leave a partly replaced decision recorded only as an inline remark in the body — that is how a superseded `## Consequences` section keeps asserting behavior the code no longer has. The header pointer and the `## Superseded` section are what make the stale part legible.

When code moves, renames, or deletes files referenced in an implemented note, update the note's paths and symbols in the same change — or delete the note when its subject is gone (git history keeps it). The verifier warns on missing test paths, unresolvable bare filenames, and dangling note references; you must catch stale module names, defaults, and prose claims it cannot see.

`--bound-changes [--base REF]` lists notes whose bound test file changed but that were not themselves touched. This file-level overlap prompts review, not a mandatory note edit. Update the note only when its decision, contract or binding changed; archive or supersede a retired decision. Unrelated test additions and formatting changes need no note change. Run it locally or in CI as an advisory check.

`--metrics` makes note debt visible: volume by class, test files cited by more than one note, `bug-fix` notes whose verification names no `tests/` path, and how often the supersede path is used. A tree can pass the verifier while turning into a pile of one-incident notes; run this periodically and consolidate hot files into one contract note.

Two of those numbers are now gates rather than reports, because the report alone changed nothing:

- **Hot bindings.** `--max-bindings N` (default 3, `0` disables) errors when more than N *live* notes bind the same test file. A file bound by four notes makes every edit to it read four notes, which is how a corpus becomes unread. Crossing the limit is an error, not a warning, because the fix is a decision (consolidate under the mechanism note), not a cleanup. Archived notes never count: they are sealed history and cannot be consolidated.
- **Bindings in every class.** A `path::anchor` binding is checked for existence and anchor presence wherever it appears — `## Verification` for `bug-fix`, `## Bound tests` / `## Regression coverage` for the other classes. Test lists outside `## Verification` rotted unseen for as long as the check only covered `bug-fix`; a package move left them naming files that no longer existed. A binding whose file is gone is an error; a binding whose anchor was renamed warns (error under `--strict-anchors`). When a test dies with its feature, demote the reference to prose — a binding must name a test that still exists.

Both scripts write UTF-8 to stdout/stderr on every platform. A redirected child on Windows otherwise encodes with the locale codepage, so one non-ASCII byte breaks every UTF-8 consumer (the skill's own tests included, which used to die in the subprocess reader thread and report `stdout=None`).

## Regression binding

The note-to-test link is one-directional and reviewable: the note's `## Verification` section names the test path(s); the spec itself stays plain test code. Ship a qualifying note and its regression test in the same change; routine tests do not need notes. `archived/` notes are frozen and never cited as authority for current behavior.

To bind one exact test, write the path and an anchor separated by `::`:

```markdown
- `tests/test_login.py::test_retry_after_lockout`
```

The anchor is checked as a plain substring of that file. Spaces, Unicode and `/` are allowed in the single-line anchor, e.g. `tests/cache.test.ts::keeps cache / thinking separate`. The verifier never parses the test language, so the same grammar works for Python, Go and JavaScript test names. A token containing `::` is treated as a binding only when the part before the first `::` is an existing file, so C++ scope resolution (`std::filesystem`, `Class::Method`) is never mistaken for one — no language list required.

Prefer the anchored form: a bare `tests/test_login.py` proves the file exists, not that the test does. If you cite a test by name anywhere in `## Verification` without an anchor, the verifier warns, because it cannot tell a renamed test from prose.

A guard only guards if the regression fails it, and the failure must land on the assertion the binding names: a fixture, environment, or compile error does not prove anything, so fix the setup and re-run until the bound assertion fails for the expected reason.

Two kinds of evidence count, and they share one record:

- **Natural red** — an observed pre-fix assertion failure, from TDD or the real suite. Record it once; no second manufactured run is owed.
- **Manufactured red** — only when a qualifying regression test was written after the fix and has never failed. Locally disable one guard, run the focused test, restore the guard and rerun it green. One run can cover tests of the same guard. Do not alter production or shared state to manufacture evidence.

Default to a short inline record under `## Verification`: the focused command, old revision (or disabled guard), observed failing assertion with expected/actual values, and the fixed/restored result. For example: `Proved: parent revision; command: python -m unittest tests.test_login; latch assertion expected 1, received 2; fixed run: 1 passed.` Record only results you actually observed. The bound test and reproduction steps matter more than the amount of captured output.

Complete logs belong in ignored scratch storage, following the repository's scratch-directory convention, not in the commit. When an inline record cannot explain a failure, retain only the necessary sanitized output excerpt in a committed sibling such as `<notes>-evidence/`. Exclude unrelated passes, repeated dumps and environment details. Never commit credentials, account identifiers, real conversations, private hosts or personal paths. Existing evidence need not be bulk-deleted or git history rewritten.

Backticked evidence paths on a `Proved:` line must resolve if cited; missing files produce a warning, not a required new log. Replace a disposable-log reference with the minimal inline record instead of committing the complete output to silence the warning. The verifier checks references, not whether an assertion truly failed; rerunning the test and reviewing the actual result remain necessary.

Notes earn nothing sitting unread. `--for-path` is the reverse lookup: pass the files you are about to change and get back the notes citing them — one entry per note (title and the first line of its decision), newest first, capped at 10 (`--limit N`, `0` for all). Archived notes are counted but listed only with `--include-archived`, since they are history rather than current locks. Wire it where edits start — a repo rule ("run `--for-path` on changed files before editing"), a pre-commit hook printing citing notes, or both — because a reminder that runs without anyone remembering it is worth more than a ritual that depends on recall. For repos whose tests list themselves (`cargo test -- --list`, `pytest --collect-only`), a CI step can intersect `--dump-anchors` output with the real list to catch a renamed test that survives as an orphan substring.

The gate verifies notes that exist; it cannot see fixes that never got one. `--audit-commits [N]` closes that gap from the history side: it flags recent commits whose message looks like a fix and that touched code but added neither a note nor a test file. A fix that ships a regression test is already covered by that test — do not add a note just to quiet this report. It is a report, not a gate — run it on a schedule or after a bug-fixing session and treat flagged commits as candidates for retroactive notes.

## When to write a postmortem

Reserve a deeper postmortem for failures that are all three of subtle (hard for a veteran to derive), systemic (a gap in tests, tooling, or convention — not a typo), and costly to rediscover. Ordinary bugs get a note, not a postmortem.

## Safety

The verifier opens notes read-only, never executes project code, and treats note content as untrusted text. Verify its test-path claims against the live repo before acting — a path string is not proof the behavior holds. The `Proved:` line records the ritual, but a lying author can still write a fake one; review is the backstop.

The binding and staleness checks are existence checks, not proofs. An anchor that appears in a file does not mean the test passes, and a `Proved:` line cannot be verified without running the suite, which this skill deliberately does not do. Treat a green run as "the tree is internally consistent", not "the fixes work".

## Changing the verifier

Run `python3 -X utf8 -m unittest discover -s regression-notes/tests` after any change to `scripts/`; the rules for adding checks are in [references/gate-and-format.md](references/gate-and-format.md#changing-the-verifier).
