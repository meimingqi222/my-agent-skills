---
name: regression-notes
description: >
  Preserve non-obvious engineering decisions without maintaining a separate
  `.agents/notes/` prose corpus. Push mechanically enforceable rules into types,
  lints, and tests; put local Why (rejected alternatives and pitfalls) directly
  in regression test comments and failure messages; keep only rare cross-module
  contracts in short repo decision docs.
license: Apache-2.0
metadata:
  author: meimingqi222
  tools: any
---

# Regression notes

Version 1.0.0

Do **not** create `.agents/notes/` files or sidecar note-verification scripts.
External prose that relies on voluntary recall is rarely read by agents and
drifts into a high-maintenance changelog.

Encode **what** must hold in executable code, and place **why** directly where a
future change will collide with it.

## Decision hierarchy (use the highest layer that works)

| What needs protection | Where to put it |
|---|---|
| Structural rule, banned pattern, API shape, size/link constraint | Type, compiler check, linter, or CI gate — no prose |
| Routine bug fix or feature behavior | Regression test + clear commit message |
| Non-obvious local trade-off (rejected alternative, platform/concurrency/cache pitfall) | **2–4 lines of Why in the regression test's top comment and failure message** |
| Cross-module invariant (security, trust, sandbox, durability, wire/file compatibility) | One concise contract doc in the repo's existing decision dir (e.g. `docs/product/` or `docs/adr/`) |

## Inline Why in regression tests (default for local decisions)

When a future implementer could plausibly "simplify" or reverse a local fix and
break a subtle invariant, put the rationale right on the test that pins it:

1. **Top comment (2–4 lines)**: state the **rejected alternative** and **why it
   fails** (not a restatement of what the test code already shows).
2. **Failure message**: name the invariant being violated so a red test tells
   the next author immediately whether they hit a real trap or an intentional
   spec change.

Good example:

```go
// Persist one 32-byte HMAC key (not a session-token JSON file) so loopback
// cookies survive restarts with zero per-login disk writes while explicit
// /web off revokes all active browser sessions immediately.
func TestWebCookieSurvivesRestartAndRevokesOnExplicitClose(t *testing.T) { ... }
```

Bad example (restates code, adds no Why):

```go
// Tests that cookies survive restart and are revoked on close.
```

## Cross-module contracts (the rare exception)

Write or update a standalone Markdown contract **only** when a single test file
cannot hold the boundary because the decision spans multiple top-level packages
or platforms (for example: process sandboxing, approval/delegation trust,
on-disk format compatibility, or crash recovery).

Rules for contract docs:

- **One topic per doc**, merged into existing product/architecture docs rather
  than one file per incident.
- **Keep only**: current invariants, rejected alternatives, and consequences.
- **Forbid**: implementation progress tables, phase checklists, test-name
  inventories, and pasted code snippets.
- **Gate it mechanically**: enforce a hard byte cap (e.g. <= 12 KiB per doc),
  broken-link checks, and tracking-marker bans in a small repo-native linter run
  in `pre-commit` and CI.

## Retiring a legacy `.agents/notes/` tree

When cleaning up an existing `.agents/notes/` repository:

1. **Delete (~60–70%)**: ordinary `bug-fix` / `feature` notes and notes that
   only restate behavior already covered by tests (git history retains them).
2. **Sink into tests (~15–25%)**: copy 2–4 lines of rejected alternatives and
   non-local failure modes onto the bound regression test's comment and failure
   message, then delete the note.
3. **Consolidate (~10–15%)**: merge true cross-module security, trust,
   durability, or compatibility invariants into a handful of capped docs under
   `docs/product/` (or `docs/adr/`).
4. **Remove the sidecar gate**: delete `.agents/notes/`, `verify-notes.py`,
   and root instruction recall rules; replace the `pre-commit` / CI hook with a
   lightweight context linter (instruction size cap, contract doc size cap,
   broken links, and a ban on recreating `.agents/notes/`).
