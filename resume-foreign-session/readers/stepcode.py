"""Step Code session reader and discovery.

Step Code stores version 3 sessions as JSONL under
``~/.stepcode/agent/sessions/<encoded-cwd>/<timestamp>_<session-id>.jsonl``.
Records form a parent chain; ``message`` records contain user, assistant, and
tool-result turns, while ``compaction`` records hold hand-written summaries.
Only user/assistant text and documented tool payloads are rendered. Thinking,
runtime context, custom activity, and execution metadata remain inert and are
never replayed.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from reader_core import (
    PRIOR_CONTEXT_CHARS,
    ReaderError,
    WorkIndex,
    _add_warning,
    _finalize_result,
    _is_generated_meta_text,
    _iso_from_millis,
    _json_preview,
    _mtime_millis,
    _one_line,
    _paths_match,
    _read_plain_jsonl,
    _safe_text,
    _timestamp_sort_key,
    _turn,
    _within,
)

STEPCODE_KNOWN_TYPES = {
    "session",
    "session_info",
    "message",
    "model_change",
    "thinking_level_change",
    "compaction",
    "custom",
    "custom_message",
}


def _stepcode_data_dir() -> Path:
    return Path.home() / ".stepcode"


def _stepcode_session_roots() -> list[Path]:
    roots = [_stepcode_data_dir() / "agent" / "sessions"]
    configured = os.environ.get("STEPCODE_CONFIG_DIR") or os.environ.get("STEPCODE_HOME")
    if configured:
        candidate = (Path(configured).expanduser() / "agent" / "sessions").resolve()
        if all(root.resolve() != candidate for root in roots):
            roots.append(candidate)
    return roots


def _stepcode_session_id_from_path(path: Path) -> str:
    return path.stem.split("_", 1)[-1]


def _stepcode_text(content: Any) -> str:
    if not isinstance(content, list):
        return ""
    return "\n".join(
        _safe_text(block["text"])
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
        and block["text"].strip()
    )


def _stepcode_image_count(content: Any) -> int:
    if not isinstance(content, list):
        return 0
    return sum(
        1
        for block in content
        if isinstance(block, dict) and block.get("type") == "image"
    )


def _stepcode_chain(
    records: list[dict[str, Any]], warnings: list[dict[str, str]]
) -> list[dict[str, Any]]:
    graph = {
        str(record["id"]): record
        for record in records
        if isinstance(record.get("id"), str) and record["id"]
    }
    messages = [
        record
        for record in records
        if record.get("type") == "message" and isinstance(record.get("message"), dict)
    ]
    if not messages:
        return []
    positions = {
        str(record.get("id")): position for position, record in enumerate(records)
    }
    parents = {
        str(record["parentId"])
        for record in records
        if isinstance(record.get("parentId"), str) and record["parentId"]
    }
    identifiable = [
        record
        for record in records
        if isinstance(record.get("id"), str) and record["id"]
    ]
    leaves = [record for record in identifiable if str(record["id"]) not in parents]
    leaf = max(
        leaves or identifiable or messages,
        key=lambda record: _timestamp_sort_key(
            record, positions.get(str(record.get("id")), -1)
        ),
    )
    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    current: dict[str, Any] | None = leaf
    while current is not None:
        identifier = str(current.get("id"))
        if identifier in seen:
            _add_warning(
                warnings,
                "parent_cycle",
                "A cycle was detected in the Step Code parent chain; only the "
                "recoverable suffix is shown.",
            )
            break
        seen.add(identifier)
        if current.get("type") in {
            "message",
            "compaction",
            "session_info",
            "custom_message",
            "model_change",
        }:
            chain.append(current)
        parent = current.get("parentId")
        current = graph.get(str(parent)) if isinstance(parent, str) and parent else None
    chain.reverse()
    dropped = len(messages) - sum(item.get("type") == "message" for item in chain)
    if dropped > 0:
        _add_warning(
            warnings,
            "branch_records_skipped",
            f"Skipped {dropped} message record(s) on abandoned Step Code branches "
            "(the session was rewound); only the live thread is shown.",
        )
    return chain


def _stepcode_tool_results(
    turns: list[dict[str, Any]],
    tool_call_id: Any,
    text: str,
    is_error: bool,
    max_tool_chars: int,
) -> bool:
    target = next(
        (
            turn
            for turn in reversed(turns)
            if turn.get("role") == "assistant"
            and any(
                str(call.get("id")) == str(tool_call_id)
                for call in turn.get("tool_calls") or []
            )
        ),
        None,
    )
    if target is None:
        return False
    target["tool_results"].append(
        {
            "tool_use_id": tool_call_id,
            "content": _one_line(text, max_tool_chars * 3),
            "is_error": is_error,
            "unavailable": False,
            "inert": True,
        }
    )
    return True


def _render_stepcode_message(
    record: dict[str, Any], index: WorkIndex, max_tool_chars: int
) -> dict[str, Any] | None:
    message = record["message"]
    role = message.get("role")
    content = message.get("content") if isinstance(message.get("content"), list) else []
    if role == "user":
        text = _stepcode_text(content)
        if _stepcode_image_count(content):
            text = "\n".join(part for part in (text, "[image content unavailable]") if part)
        if not text or _is_generated_meta_text(text):
            return None
        return _turn("user", text=text)
    if role == "assistant":
        texts: list[str] = []
        calls: list[dict[str, Any]] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                if block["text"].strip():
                    texts.append(_safe_text(block["text"]))
            elif block.get("type") == "toolCall":
                name = block.get("name") or "tool"
                arguments = block.get("arguments", {})
                index.record(name, arguments)
                calls.append(
                    {
                        "id": block.get("id"),
                        "name": _safe_text(name),
                        "input": _json_preview(arguments, max_tool_chars),
                        "inert": True,
                    }
                )
        text = "\n".join(texts)
        return _turn("assistant", text=text, tool_calls=calls) if text or calls else None
    return None


def read_stepcode_session(path: Path | str, max_tool_chars: int = 300) -> dict[str, Any]:
    session_path = Path(path).expanduser()
    records, malformed = _read_plain_jsonl(session_path)
    warnings: list[dict[str, str]] = []
    if malformed:
        _add_warning(
            warnings,
            "malformed_records_skipped",
            f"Skipped {malformed} malformed Step Code transcript record(s).",
        )
    if not any(record.get("type") == "session" for record in records):
        raise ReaderError(f"{session_path} is not a Step Code transcript (no session record).")
    unknown = sum(
        1 for record in records if record.get("type") not in STEPCODE_KNOWN_TYPES
    )
    if unknown:
        _add_warning(
            warnings,
            "unknown_records_skipped",
            f"Skipped {unknown} unknown Step Code record(s) without interpreting them.",
        )

    chain = _stepcode_chain(records, warnings)
    index = WorkIndex()
    turns: list[dict[str, Any]] = []
    summaries: list[str] = []
    orphaned_results = 0
    injected_messages = 0
    attachments = 0
    for record in chain:
        record_type = record.get("type")
        if record_type == "compaction":
            summary = record.get("summary")
            if isinstance(summary, str) and summary.strip():
                summaries.append(_safe_text(summary))
            continue
        if record_type != "message":
            continue
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        if message.get("role") == "toolResult":
            content = message.get("content") if isinstance(message.get("content"), list) else []
            image_count = _stepcode_image_count(content)
            attachments += image_count
            text = _stepcode_text(content)
            if not text and image_count:
                text = "[image content unavailable]"
            matched = _stepcode_tool_results(
                turns,
                message.get("toolCallId"),
                text,
                bool(message.get("isError")),
                max_tool_chars,
            )
            if not matched:
                orphaned_results += 1
            continue
        if message.get("role") == "user":
            attachments += _stepcode_image_count(message.get("content"))
        turn = _render_stepcode_message(record, index, max_tool_chars)
        if turn is not None:
            turns.append(turn)
        elif message.get("role") == "user":
            injected_messages += 1

    if summaries:
        _add_warning(
            warnings,
            "history_compacted",
            f"This transcript contains {len(summaries)} Step Code compaction summary "
            "record(s) standing in for earlier turns. The summary is the previous "
            "agent's account, not verified state.",
        )
    if injected_messages:
        _add_warning(
            warnings,
            "harness_text_dropped",
            f"Dropped {injected_messages} empty or harness-generated Step Code user message(s).",
        )
    if orphaned_results:
        _add_warning(
            warnings,
            "tool_results_skipped",
            f"Skipped {orphaned_results} Step Code tool result(s) with no matching call on the live branch.",
        )
    if attachments:
        _add_warning(
            warnings,
            "attachments_skipped",
            f"Skipped {attachments} Step Code image attachment block(s); their content is not replayed.",
        )

    session = next((record for record in records if record.get("type") == "session"), {})
    cwd = session.get("cwd") if isinstance(session.get("cwd"), str) else None
    title = next(
        (
            record["name"]
            for record in reversed(chain)
            if record.get("type") == "session_info" and isinstance(record.get("name"), str)
        ),
        None,
    )
    if not title:
        title = next((turn["text"] for turn in turns if turn["role"] == "user"), None)
    branch = None
    for record in chain:
        details = record.get("details")
        if record.get("type") == "custom_message" and isinstance(details, dict):
            value = details.get("branch")
            if isinstance(value, str) and value.strip():
                branch = value
    model = next(
        (
            record["message"]["model"]
            for record in reversed(chain)
            if record.get("type") == "message"
            and isinstance(record.get("message"), dict)
            and isinstance(record["message"].get("model"), str)
        ),
        None,
    )
    if model is None:
        model = next(
            (
                record["modelId"]
                for record in reversed(chain)
                if record.get("type") == "model_change" and isinstance(record.get("modelId"), str)
            ),
            None,
        )
    summary_text = "\n\n".join(summaries)
    prior_context = None
    if summaries:
        prior_context = {
            "source": "auto-compaction summary",
            "text": summary_text[:PRIOR_CONTEXT_CHARS],
            "truncated": len(summary_text) > PRIOR_CONTEXT_CHARS,
        }
    timestamps = [
        record["timestamp"] for record in records if isinstance(record.get("timestamp"), str)
    ]
    result = {
        "tool": "stepcode",
        "source": "stepcode",
        "session_id": session.get("id") or _stepcode_session_id_from_path(session_path),
        "path": str(session_path),
        "title": _one_line(title, 200) or None,
        "cwd": cwd,
        "branch": branch,
        "created_at": session.get("timestamp") or (timestamps[0] if timestamps else None),
        "updated_at": timestamps[-1] if timestamps else _iso_from_millis(_mtime_millis(session_path)),
        "source_repo_root_path": None,
        "prior_context": prior_context,
        "turns": turns,
        "warnings": warnings,
        "model": model,
    }
    return _finalize_result(result, index)


def _stepcode_quick_meta(path: Path) -> dict[str, Any] | None:
    records, _ = _read_plain_jsonl(path)
    session = next((record for record in records if record.get("type") == "session"), None)
    if session is None:
        return None
    title = next(
        (
            record["name"]
            for record in reversed(records)
            if record.get("type") == "session_info" and isinstance(record.get("name"), str)
        ),
        None,
    )
    return {
        "session_id": session.get("id") or _stepcode_session_id_from_path(path),
        "cwd": session.get("cwd") if isinstance(session.get("cwd"), str) else None,
        "title": _one_line(title, 200) or None,
        "updated_at_ms": _mtime_millis(path),
    }


def _discover_stepcode(
    cwd: str | None, within_min: int, include_subagents: bool = False
) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    paths = {
        path
        for root in _stepcode_session_roots()
        if root.is_dir()
        for path in root.glob("*/*.jsonl")
    }
    for path in sorted(paths, reverse=True):
        meta = _stepcode_quick_meta(path)
        if meta is None:
            continue
        if not include_subagents and str(meta["session_id"]).startswith("subagent-"):
            continue
        if cwd is not None and not _paths_match(meta.get("cwd"), cwd):
            continue
        updated = meta["updated_at_ms"]
        if updated and not _within(updated, within_min):
            continue
        sessions.append(
            {
                "tool": "stepcode",
                "source": "stepcode",
                "session_id": meta["session_id"],
                "path": str(path),
                "title": meta["title"],
                "cwd": meta["cwd"],
                "branch": None,
                "updated_at_ms": updated,
                "updated_at": _iso_from_millis(updated),
                "source_repo_root_path": None,
            }
        )
    return sessions


def _find_stepcode_id(
    session_id: str,
    cwd: str,
    candidate_from_path_fn: Any = None,
) -> dict[str, Any] | None:
    paths = {
        path
        for root in _stepcode_session_roots()
        if root.is_dir()
        for pattern in (f"*/{session_id}.jsonl", "*/" + f"*_{session_id}.jsonl")
        for path in root.glob(pattern)
    }
    if not paths:
        return None
    for path in sorted(paths, reverse=True):
        meta = _stepcode_quick_meta(path)
        if meta is None:
            continue
        if candidate_from_path_fn is not None:
            candidate = candidate_from_path_fn("stepcode", str(path), cwd)
            if candidate is not None:
                return candidate
        return {
            "tool": "stepcode",
            "source": "stepcode",
            "session_id": meta["session_id"],
            "path": str(path),
            "title": meta["title"],
            "cwd": meta.get("cwd") or cwd,
            "branch": None,
            "updated_at_ms": meta["updated_at_ms"],
            "updated_at": _iso_from_millis(meta["updated_at_ms"]),
            "source_repo_root_path": None,
        }
    return None
