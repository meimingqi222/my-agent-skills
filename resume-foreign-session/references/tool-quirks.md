# Tool names, aliases, and listing quirks

Run `session_reader.py --help` for the authoritative CLI list. `any` sweeps all
supported tools; prefer a named tool when the user names one.

## Accepted tool names

| Tool | Accepted aliases |
| --- | --- |
| `claude` | — |
| `codex` | — |
| `cursor` | — |
| `amp` | — |
| `devin` | — |
| `opencode` | — |
| `opencode2` | `opencode-2`, `opencodev2` |
| `qoder` | — |
| `commandcode` | `command-code`, `cc` |
| `grok` | `grok-build`, `grokbuild` |
| `zcode` | `z-code` |
| `maka` | `maka-agent` |
| `pi` | `pi-coding-agent`, `pi-agent` |
| `dsh` | `deepseek`, `deepseek-harness`, `deepseek-cli` |
| `workbuddy` | `work-buddy`, `workbuddy-ai` |
| `antigravity` | `agy`, `antigravity-ide`, `antigravity-cli` |
| `stepcode` | `step-code`, `stepcode-cli` |

## Native path hints

- Grok: session directory under `~/.grok/sessions/`, or its `chat_history.jsonl`.
- Antigravity: `conversations/<id>.db` or matching `brain/<id>/` under
  `~/.gemini/antigravity`, `~/.gemini/antigravity-cli`, or
  `~/.gemini/antigravity-ide`. Older `.pb` trajectories are encrypted and cannot
  be read offline.
- StepCode: session `.jsonl` under `~/.stepcode/agent/sessions/<encoded-cwd>/`,
  or the root configured by `STEPCODE_CONFIG_DIR` / `STEPCODE_HOME`.
- OpenCode: one SQLite store per machine at
  `~/.local/share/opencode/opencode.db` (newer `session_v2` schema) or
  `opencode-next.db` (older `session` schema), both under
  `XDG_DATA_HOME/opencode` when set. The `opencode` tool name reads both
  generations; `opencode2` restricts to the newer one. In the v2 schema,
  assistant content lives in the `session_part` table keyed by
  `message_id`/`ordinal` — the `content` array inside
  `session_message.data` is empty in production builds and only carries
  parts in older betas.

## Listing omissions

| Tool | Left out of listings | Still reachable |
| --- | --- | --- |
| Devin CLI | transcripts whose project root cannot be inferred are left out of per-directory listings | by native session ID |
| Qoder | transcripts from pre-1.1 builds and its IDE-side stores use schemas this reader does not render | no |
| Command Code | transcripts older than its `version: 3` schema record no working directory | under their own project directory, or with `--any-cwd` |
| Grok, zcode | separate subagent transcripts | by native session ID; Grok adds a `subagent_session` warning |
| OpenCode v2 | sessions with a non-null `parent_id` | by native session ID, with a `subagent_session` warning |
| WorkBuddy | teammate-agent transcripts (`agent-<hex>.jsonl`) | by native session ID, with a `subagent_session` warning |
| Antigravity | nested trajectories and older encrypted `.pb` files | nested trajectories by native session ID; `.pb` files are unreachable |
| StepCode | `subagent-*` sessions are hidden by default; malformed/unknown records and image blocks are skipped with warnings; rewound branches are omitted | subagents by native session ID or with `--include-subagents`; other sessions by ID or `.jsonl` path |
