"""Antigravity (Google `agy` / AGY Hub) session reader and discovery.

Antigravity keeps its data under ``~/.gemini`` in up to three roots:

- ``antigravity/``       the desktop app 2.x (internal name "AGY Hub"); before
                         2.0 this directory belonged to the VS Code-fork IDE
- ``antigravity-cli/``   the ``agy`` CLI
- ``antigravity-ide/``   the separately installed Antigravity IDE
- ``antigravity-backup/`` is an installer backup copy and is ignored

Each root holds ``conversations/<conversation-id>.db`` — a SQLite database of
protobuf-encoded trajectory steps — and, for older trajectories,
``<conversation-id>.pb`` files whose contents are encrypted and unreadable
offline. A sibling ``conversation_summaries.db`` indexes titles, workspace
URIs, timestamps and subagent nesting. Each ``.db`` also carries a
``trajectory_metadata_blob`` row describing the workspace URI, git remote and
branch, so a store can be read even when the summaries index is absent.

The ``steps`` table is the transcript. ``step_payload`` is a ``Step`` protobuf
whose field 5 holds a ``CortexStepMetadata`` envelope; the tool call (if any)
is ``metadata field 4`` = ``{1: call_id, 2: tool_name, 3: arguments_json}``.
Message fields are step-type dependent:

- type 14 (user):      field 19 -> {2: text} / {3: {1: text}}; {9: attachment}
- type 15 (assistant): field 20 -> {3: text, 7: repeated tool calls}
- type 17 (model error / notification): field 24 -> {3: {1..5: strings}}
- type 23 (task doc):  field 30 -> {4: markdown document}
- types 90, 98, 99, 101: system reminders, injected history, inter-task
  messages - internal noise, skipped
- other step types with a tool call at (5,4) are tool executions whose
  per-kind result payload sits in another top-level field; its strings are
  harvested generically.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from reader_core import (
    ReaderError,
    WorkIndex,
    _add_warning,
    _as_dict,
    _finalize_result,
    _iso_from_millis,
    _json_preview,
    _mtime_millis,
    _one_line,
    _open_sqlite_readonly,
    _paths_match,
    _safe_text,
    _timestamp_to_millis,
    _turn,
    _within,
)

# Root name under ~/.gemini -> source label.
ANTIGRAVITY_ROOTS = {
    "antigravity": "antigravity-app",
    "antigravity-cli": "antigravity-cli",
    "antigravity-ide": "antigravity-ide",
}

_STEP_USER = 14
_STEP_ASSISTANT = 15
_STEP_NOTIFICATION = 17
_STEP_TASK_DOC = 23
# Ephemeral system reminders, injected conversation history, and inter-task
# brain messages: harness-internal traffic, not the user's conversation.
_STEP_INTERNAL = {90, 98, 99, 101}


# --------------------------------------------------------------------------
# Minimal protobuf wire-format parsing (read-only, schema-free).
# --------------------------------------------------------------------------


def _pb_varint(buf: bytes, pos: int) -> tuple[int, int] | None:
    result = 0
    shift = 0
    while pos < len(buf) and shift < 70:
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return result, pos
        shift += 7
    return None


def _pb_fields(buf: bytes) -> list[tuple[int, int, Any]]:
    """Parse a protobuf buffer into (field_number, wire_type, value) tuples.

    Wire 2 values stay bytes; varints stay ints. Parsing stops at the first
    malformed key rather than guessing.
    """
    out: list[tuple[int, int, Any]] = []
    pos = 0
    while pos < len(buf):
        parsed = _pb_varint(buf, pos)
        if parsed is None:
            break
        key, pos = parsed
        field, wire = key >> 3, key & 7
        if field == 0:
            break
        if wire == 0:
            parsed = _pb_varint(buf, pos)
            if parsed is None:
                break
            value, pos = parsed
            out.append((field, wire, value))
        elif wire == 1:
            if pos + 8 > len(buf):
                break
            out.append((field, wire, buf[pos : pos + 8]))
            pos += 8
        elif wire == 2:
            parsed = _pb_varint(buf, pos)
            if parsed is None:
                break
            length, pos = parsed
            out.append((field, wire, buf[pos : pos + length]))
            pos += length
        elif wire == 5:
            if pos + 4 > len(buf):
                break
            out.append((field, wire, buf[pos : pos + 4]))
            pos += 4
        else:
            break
    return out


def _pb_all(buf: bytes, field: int) -> list[bytes]:
    """All wire-2 values for ``field`` at the top level of ``buf``."""
    return [value for number, wire, value in _pb_fields(buf) if number == field and wire == 2]


def _pb_first(buf: bytes, field: int) -> bytes | None:
    values = _pb_all(buf, field)
    return values[0] if values else None


def _pb_nested(buf: bytes | None, *path: int) -> bytes | None:
    """Descend one first-value field per element of ``path``."""
    current = buf
    for field in path:
        if current is None:
            return None
        current = _pb_first(current, field)
    return current


def _pb_text(buf: bytes | None) -> str:
    if not buf:
        return ""
    try:
        return buf.decode("utf-8", errors="replace")
    except Exception:
        return ""


def _looks_text(buf: bytes) -> bool:
    if len(buf) < 3:
        return False
    try:
        text = buf.decode("utf-8")
    except UnicodeDecodeError:
        return False
    if not text.strip():
        return False
    printable = sum(ch.isprintable() or ch in "\n\t" for ch in text)
    return printable / len(text) > 0.95


def _pb_strings(buf: bytes, depth: int = 0, limit: int = 40) -> list[str]:
    """Harvest printable UTF-8 strings from a protobuf buffer, recursively."""
    found: list[str] = []
    if depth > 8:
        return found
    for _field, wire, value in _pb_fields(buf):
        if wire != 2:
            continue
        if _looks_text(value):
            found.append(_safe_text(value.decode("utf-8")))
        else:
            found.extend(_pb_strings(value, depth + 1, limit))
        if len(found) >= limit:
            break
    return found[:limit]


# --------------------------------------------------------------------------
# Store helpers
# --------------------------------------------------------------------------


def _antigravity_gemini_dir() -> Path:
    return Path.home() / ".gemini"


def _antigravity_roots() -> list[tuple[Path, str]]:
    gemini = _antigravity_gemini_dir()
    return [
        (gemini / name, source)
        for name, source in ANTIGRAVITY_ROOTS.items()
        if (gemini / name).is_dir()
    ]


def _antigravity_source(path: Path) -> str:
    for name, source in ANTIGRAVITY_ROOTS.items():
        try:
            path.resolve().relative_to((_antigravity_gemini_dir() / name).resolve())
            return source
        except (OSError, ValueError):
            continue
    return "antigravity-app"


def _antigravity_store_dir(path: Path) -> Path | None:
    """The conversations directory that owns ``path``, if any."""
    if path.suffix == ".db" and path.parent.name == "conversations":
        return path.parent
    if path.parent.name == "brain":
        sibling = path.parent.parent / "conversations"
        if sibling.is_dir():
            return sibling
    return None


def _antigravity_summaries(root: Path) -> dict[str, dict[str, Any]]:
    """conversation_summaries.db index for one root, keyed by conversation id."""
    db_path = root / "conversation_summaries.db"
    if not db_path.is_file():
        return {}
    try:
        with _open_sqlite_readonly(db_path) as db:
            try:
                rows = db.execute(
                    "SELECT conversation_id, title, preview, workspace_uris, "
                    "last_modified_time, parent_conversation_id, nesting_depth "
                    "FROM conversation_summaries"
                ).fetchall()
            except Exception:
                return {}
    except ReaderError:
        return {}
    summaries: dict[str, dict[str, Any]] = {}
    for row in rows:
        conv_id, title, preview, uris, modified, parent, depth = row
        if not conv_id:
            continue
        summaries[str(conv_id)] = {
            "title": title or preview or None,
            "workspace": _antigravity_uri_to_path(uris),
            "updated_ms": _timestamp_to_millis(modified),
            "nested": bool(parent) or bool(depth),
        }
    return summaries


def _antigravity_uri_to_path(raw: Any) -> str | None:
    """First file:// URI out of a JSON array (or bare string) as a local path."""
    text = raw if isinstance(raw, str) else ""
    if not text:
        return None
    uris: list[str] = []
    try:
        value = json.loads(text)
        if isinstance(value, list):
            uris = [item for item in value if isinstance(item, str)]
        elif isinstance(value, str):
            uris = [value]
    except (json.JSONDecodeError, ValueError):
        uris = [text]
    for uri in uris:
        if not uri.startswith("file://"):
            continue
        path = unquote(uri[len("file://") :])
        # file:///h:/x or file:///h%3A/x (Windows drive) -> h:/x
        if len(path) >= 4 and path[0] == "/" and path[2] == ":" and path[1].isalpha():
            path = path[1:]
        return path
    return None


def _antigravity_meta_blob(db: Any) -> dict[str, Any]:
    """Workspace URI, branch, repo name and start time from trajectory metadata."""
    info: dict[str, Any] = {}
    try:
        row = db.execute(
            "SELECT data FROM trajectory_metadata_blob LIMIT 1"
        ).fetchone()
    except Exception:
        return info
    if not row or not row[0]:
        return info
    envelope = _pb_first(row[0], 1)
    if envelope is None:
        return info
    for field, wire, value in _pb_fields(envelope):
        if wire != 2:
            continue
        text = _pb_text(value)
        if text.startswith("file://") and "cwd" not in info:
            info["cwd"] = _antigravity_uri_to_path(text)
            continue
        nested = {number: v for number, w, v in _pb_fields(value) if w == 2}
        if 1 in nested and 2 in nested:
            info["repo"] = _pb_text(nested.get(1))
        elif field == 4 and text.strip() and len(text) < 200:
            info["branch"] = text.strip()
    return info


def _antigravity_tool_call(meta: bytes | None) -> dict[str, Any] | None:
    """Tool call out of the CortexStepMetadata envelope (field 5), if present."""
    call = _pb_nested(meta, 4)
    if call is None:
        return None
    fields = _pb_fields(call)
    by_field: dict[int, list[Any]] = {}
    for number, wire, value in fields:
        if wire == 2:
            by_field.setdefault(number, []).append(value)
    name = _pb_text((by_field.get(2) or [b""])[0])
    if not name:
        return None
    return {
        "id": _pb_text((by_field.get(1) or [b""])[0]) or None,
        "name": name,
        "raw_args": _pb_text((by_field.get(3) or [b""])[0]),
    }


def _antigravity_user_text(payload: bytes) -> tuple[str, int]:
    """User text and attachment count out of a type-14 step (field 19)."""
    message = _pb_first(payload, 19)
    if message is None:
        return "", 0
    text = _pb_text(_pb_first(message, 2)).strip()
    if not text:
        text = _pb_text(_pb_nested(message, 3, 1)).strip()
    attachments = len(_pb_all(message, 9))
    return text, attachments


def _antigravity_assistant(payload: bytes) -> tuple[str, list[dict[str, Any]]]:
    """Assistant prose and embedded tool calls out of a type-15 step (field 20)."""
    message = _pb_first(payload, 20)
    if message is None:
        return "", []
    text = _pb_text(_pb_first(message, 3)).strip()
    calls = []
    for blob in _pb_all(message, 7):
        # Each field-7 entry is itself a {1: id, 2: name, 3: argsJson} call.
        by_field: dict[int, list[Any]] = {}
        for number, wire, value in _pb_fields(blob):
            if wire == 2:
                by_field.setdefault(number, []).append(value)
        name = _pb_text((by_field.get(2) or [b""])[0])
        if name:
            calls.append(
                {
                    "id": _pb_text((by_field.get(1) or [b""])[0]) or None,
                    "name": name,
                    "raw_args": _pb_text((by_field.get(3) or [b""])[0]),
                }
            )
    return text, calls


def _antigravity_notification(payload: bytes) -> str:
    """Error/notification text out of a type-17 step (field 24)."""
    strings = _pb_strings(_pb_first(payload, 24) or b"", limit=4)
    return strings[0] if strings else ""


def _antigravity_task_doc(payload: bytes) -> str:
    return _pb_text(_pb_nested(payload, 30, 4)).strip()


def read_antigravity_session(path: Path | str, max_tool_chars: int = 300) -> dict[str, Any]:
    """Read one Antigravity conversation ``.db`` store."""
    db_path = Path(path).expanduser()
    if db_path.is_dir():
        store = _antigravity_store_dir(db_path)
        candidate = (store / f"{db_path.name}.db") if store else None
        if candidate is not None and candidate.is_file():
            db_path = candidate
        else:
            raise ReaderError(f"no Antigravity conversation store for {db_path.name}")
    if db_path.suffix == ".pb":
        raise ReaderError(
            f"{db_path.name} is an encrypted Antigravity trajectory (.pb); "
            "this format is not readable offline"
        )
    if db_path.suffix != ".db" or not db_path.is_file():
        raise ReaderError(f"not an Antigravity conversation store: {db_path}")

    session_id = db_path.stem
    warnings: list[dict[str, str]] = []
    turns: list[dict[str, Any]] = []
    index = WorkIndex()
    skipped = 0
    attachments = 0

    with _open_sqlite_readonly(db_path) as db:
        meta = _antigravity_meta_blob(db)
        try:
            cascade = db.execute(
                "SELECT cascade_id FROM trajectory_meta LIMIT 1"
            ).fetchone()
            if cascade and cascade[0]:
                session_id = str(cascade[0])
        except Exception:
            pass
        try:
            rows = db.execute(
                "SELECT idx, step_type, status, error_details, step_payload "
                "FROM steps ORDER BY idx"
            ).fetchall()
        except Exception as exc:
            raise ReaderError(
                f"failed to read Antigravity steps from {db_path}: {exc}"
            ) from exc

    for _idx, step_type, status, error_details, payload in rows:
        if not isinstance(payload, (bytes, bytearray)) or not payload:
            skipped += 1
            continue
        payload = bytes(payload)
        meta_env = _pb_first(payload, 5)
        call = _antigravity_tool_call(meta_env)
        failed = bool(error_details)

        if step_type == _STEP_USER:
            text, attached = _antigravity_user_text(payload)
            attachments += attached
            if text:
                turns.append(_turn("user", text=text))
            continue

        if step_type == _STEP_ASSISTANT:
            text, embedded = _antigravity_assistant(payload)
            calls = []
            for item in embedded:
                args = _as_dict(item["raw_args"]) or item["raw_args"]
                index.record(item["name"], args)
                calls.append(
                    {
                        "id": item["id"],
                        "name": _safe_text(item["name"]),
                        "input": _json_preview(_as_dict(item["raw_args"]) or item["raw_args"], max_tool_chars),
                        "inert": True,
                    }
                )
            if text or calls:
                turns.append(_turn("assistant", text=text, tool_calls=calls))
            continue

        if step_type == _STEP_NOTIFICATION:
            note = _antigravity_notification(payload)
            if note:
                turns.append(_turn("assistant", text=f"[model output error] {note}"))
            continue

        if step_type == _STEP_TASK_DOC:
            text = _antigravity_task_doc(payload)
            if text:
                turns.append(_turn("assistant", text=text))
            continue

        if step_type in _STEP_INTERNAL:
            skipped += 1
            continue

        if call is not None:
            args = _as_dict(call["raw_args"]) or call["raw_args"]
            index.record(call["name"], args)
            # The per-kind result payload lives in a top-level field other
            # than the metadata envelope; harvest its text generically.
            result_texts: list[str] = []
            for field, wire, value in _pb_fields(payload):
                if wire != 2 or field in (5, 19, 20, 24, 30):
                    continue
                result_texts.extend(_pb_strings(value, limit=6))
                if len(result_texts) >= 3:
                    break
            if error_details:
                result_texts.insert(0, _pb_text(bytes(error_details)))
            tool_result = {
                "tool_use_id": call["id"],
                "content": _one_line(" ".join(result_texts[:3]), max_tool_chars * 3),
                "is_error": failed,
                "unavailable": False,
                "inert": True,
            }
            turns.append(
                _turn(
                    "assistant",
                    tool_calls=[
                        {
                            "id": call["id"],
                            "name": _safe_text(call["name"]),
                            "input": _json_preview(args, max_tool_chars),
                            "inert": True,
                        }
                    ],
                    tool_results=[tool_result],
                )
            )
            continue

        skipped += 1

    if skipped:
        _add_warning(
            warnings,
            "unknown_records_skipped",
            f"Skipped {skipped} Antigravity internal/unrecognized step record(s).",
        )
    if attachments:
        _add_warning(
            warnings,
            "attachments_skipped",
            f"{attachments} attachment(s) (images/files) are not recoverable from this store.",
        )

    summaries = _antigravity_summaries(db_path.parent.parent)
    summary = summaries.get(session_id, {})
    if summary.get("nested"):
        _add_warning(
            warnings,
            "subagent_session",
            "This conversation is a nested Antigravity (subagent) trajectory; it "
            "holds work the parent conversation directed, not a user-driven session.",
        )

    title = summary.get("title")
    cwd = summary.get("workspace") or meta.get("cwd")
    updated = _mtime_millis(db_path)

    result = {
        "tool": "antigravity",
        "source": _antigravity_source(db_path),
        "session_id": session_id,
        "path": str(db_path),
        "title": title,
        "cwd": cwd,
        "branch": meta.get("branch"),
        "created_at": None,
        "updated_at": _iso_from_millis(summary.get("updated_ms") or updated),
        "source_repo_root_path": meta.get("cwd"),
        "turns": turns,
        "warnings": warnings,
        "model": None,
    }
    return _finalize_result(result, index)


def _antigravity_quick_meta(db_path: Path) -> dict[str, Any] | None:
    """Cwd/branch from a store's trajectory metadata blob only (cheap read)."""
    try:
        with _open_sqlite_readonly(db_path) as db:
            return _antigravity_meta_blob(db)
    except ReaderError:
        return None


def _discover_antigravity(cwd: str | None, within_min: int) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    for root, source in _antigravity_roots():
        conv_dir = root / "conversations"
        if not conv_dir.is_dir():
            continue
        summaries = _antigravity_summaries(root)
        for db_path in sorted(conv_dir.glob("*.db")):
            session_id = db_path.stem
            summary = summaries.get(session_id, {})
            if summary.get("nested"):
                continue
            updated = summary.get("updated_ms") or _mtime_millis(db_path)
            if updated and not _within(updated, within_min):
                continue
            session_cwd = summary.get("workspace")
            branch = None
            if session_cwd is None:
                meta = _antigravity_quick_meta(db_path)
                if meta:
                    session_cwd = meta.get("cwd")
                    branch = meta.get("branch")
            if cwd is not None and not _paths_match(session_cwd, cwd):
                continue
            sessions.append(
                {
                    "tool": "antigravity",
                    "source": source,
                    "session_id": session_id,
                    "path": str(db_path),
                    "title": summary.get("title"),
                    "cwd": session_cwd,
                    "branch": branch,
                    "updated_at_ms": updated,
                    "updated_at": _iso_from_millis(updated),
                    "source_repo_root_path": session_cwd,
                }
            )
    return sessions


def _find_antigravity_id(
    session_id: str,
    cwd: str,
    candidate_from_path_fn: Any = None,
) -> dict[str, Any] | None:
    for root, source in _antigravity_roots():
        conv_dir = root / "conversations"
        if not conv_dir.is_dir():
            continue
        db_path = conv_dir / f"{session_id}.db"
        pb_path = conv_dir / f"{session_id}.pb"
        if db_path.is_file():
            summaries = _antigravity_summaries(root)
            summary = summaries.get(session_id, {})
            updated = summary.get("updated_ms") or _mtime_millis(db_path)
            if candidate_from_path_fn is not None:
                candidate = candidate_from_path_fn("antigravity", str(db_path), cwd)
                if candidate is not None:
                    return candidate
            return {
                "tool": "antigravity",
                "source": source,
                "session_id": session_id,
                "path": str(db_path),
                "title": summary.get("title"),
                "cwd": summary.get("workspace") or cwd,
                "branch": None,
                "updated_at_ms": updated,
                "updated_at": _iso_from_millis(updated),
                "source_repo_root_path": summary.get("workspace"),
            }
        if pb_path.is_file():
            raise ReaderError(
                f"{session_id} is an encrypted Antigravity trajectory (.pb); "
                "this format is not readable offline"
            )
    return None
