import gc
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SKILL_DIR))

import reader_core as rc
import reader_discovery as rd
import reader_render as rr
import session_reader as sr
from readers.amp import read_amp_session
from readers.claude import read_claude_session
from readers.codex import read_codex_session
from readers.commandcode import read_commandcode_session
from readers.cursor import read_cursor_session
from readers.devin import read_devin_cli_session, read_devin_next_session
from readers.grok import read_grok_session
from readers.maka import read_maka_session
from readers.opencode import (
    _discover_opencode_schema,
    read_opencode_session,
    read_opencode2_session,
    read_zcode_session,
)
from readers.pi import read_pi_session
from readers.dsh import read_dsh_session
from readers.qoder import read_qoder_session
from readers.workbuddy import read_workbuddy_session
from readers.stepcode import read_stepcode_session


class TestSessionReaderSuite(unittest.TestCase):
    def test_agent_internal_parts(self):
        for part in (".maka", ".claude", ".codex", ".cursor", ".devin", ".grok", ".opencode", ".zcode", ".amp", ".commandcode"):
            self.assertIn(part, sr.AGENT_INTERNAL_PARTS)
            self.assertIn(part, rc.AGENT_INTERNAL_PARTS)

    def test_normalize_path(self):
        cwd = "D:/code/my-project"
        self.assertIsNone(sr._normalize_path("D:/code/my-project/.maka/runtime.sqlite", cwd))
        self.assertIsNone(sr._normalize_path("D:/code/my-project/.claude/settings.json", cwd))
        self.assertIsNone(sr._normalize_path("D:/code/my-project/.cursor/store.db", cwd))
        self.assertEqual(sr._normalize_path("D:/code/my-project/src/main.py", cwd), "src/main.py")
        self.assertEqual(sr._normalize_path("src/utils.py", cwd), "src/utils.py")

    def test_tool_aliases(self):
        self.assertEqual(sr.TOOL_ALIASES.get("maka-agent"), "maka")
        self.assertEqual(sr.TOOL_ALIASES.get("command-code"), "commandcode")
        self.assertEqual(sr.TOOL_ALIASES.get("cc"), "commandcode")
        self.assertEqual(sr.TOOL_ALIASES.get("grok-build"), "grok")
        self.assertEqual(sr.TOOL_ALIASES.get("grokbuild"), "grok")
        self.assertEqual(sr.TOOL_ALIASES.get("z-code"), "zcode")

    def test_work_index_and_patch_extraction(self):
        index = sr.WorkIndex()
        index.record("read_file", {"path": "src/a.py"})
        index.record("write_file", {"path": "src/b.py"})
        index.record("apply_patch", {"patchText": "*** Update File: src/c.py\n@@ -1 +1 @@\n-old\n+new"})
        index.record("todowrite", {"todos": [{"content": "Task 1", "status": "completed"}, {"content": "Task 2", "status": "pending"}]})
        index.record("bash", {"command": 'git commit -m "feat: test commit" && git push'})
        files = index.files("D:/code/my-project")
        self.assertTrue(any(f["path"] == "src/a.py" and f["read"] > 0 for f in files))
        self.assertTrue(any(f["path"] == "src/b.py" and f["write"] > 0 for f in files))
        self.assertTrue(any(f["path"] == "src/c.py" and f["write"] > 0 for f in files))
        git = index.git_activity()
        self.assertIsNotNone(git)
        self.assertEqual(len(git["commits"]), 1)
        self.assertTrue(git["pushed"])
        plan = index.plan()
        self.assertIsNotNone(plan)
        self.assertEqual(len(plan["items"]), 2)

    def test_cli_list_any_buffered_output(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc_code = sr.main(["any", "list", "--json", "--cwd", str(SKILL_DIR)])
        self.assertEqual(rc_code, 0)
        payload = json.loads(buf.getvalue())
        self.assertIn("sessions", payload)
        self.assertEqual(payload.get("tool"), "any")

    def test_claude_parent_chain_and_fork_discard(self):
        """Test Claude graph resolution when a branch was rewound/forked."""
        td = tempfile.mkdtemp()
        try:
            session_file = Path(td) / "00000000-0000-0000-0000-000000000001.jsonl"
            records = [
                {"type": "user", "uuid": "u1", "parentUuid": None, "timestamp": "2026-08-14T00:00:00Z", "message": {"role": "user", "content": "initial"}},
                # Abandoned fork:
                {"type": "assistant", "uuid": "a_old", "parentUuid": "u1", "timestamp": "2026-08-14T00:00:01Z", "message": {"role": "assistant", "content": "abandoned response"}},
                {"type": "user", "uuid": "u_old", "parentUuid": "a_old", "timestamp": "2026-08-14T00:00:02Z", "message": {"role": "user", "content": "abandoned follow up"}},
                # Active fork (later timestamp):
                {"type": "assistant", "uuid": "a_new", "parentUuid": "u1", "timestamp": "2026-08-14T00:00:03Z", "message": {"role": "assistant", "content": "active response"}},
                {"type": "user", "uuid": "u_new", "parentUuid": "a_new", "timestamp": "2026-08-14T00:00:04Z", "message": {"role": "user", "content": "active follow up"}},
            ]
            with session_file.open("w", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")
            res = read_claude_session(session_file)
            texts = [t["text"] for t in res["turns"]]
            self.assertIn("initial", texts)
            self.assertIn("active response", texts)
            self.assertIn("active follow up", texts)
            self.assertNotIn("abandoned response", texts)
            self.assertNotIn("abandoned follow up", texts)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_commandcode_branch_discard_and_compaction(self):
        """Test CommandCode rewound branch discard and auto-compaction summary extraction."""
        td = tempfile.mkdtemp()
        try:
            session_file = Path(td) / "00000000-0000-0000-0000-000000000003.jsonl"
            records = [
                {"type": "session", "id": "s1", "cwd": td},
                # Compaction summary under user role:
                {"type": "message", "id": "m0", "parentId": "s1", "metadata": {"isSummary": True}, "message": {"role": "user", "content": [{"type": "text", "text": "Summary of prior work"}]}},
                {"type": "message", "id": "m1", "parentId": "m0", "timestamp": "2026-08-14T00:00:01Z", "message": {"role": "user", "content": [{"type": "text", "text": "user step 1"}]}},
                # Dead branch:
                {"type": "message", "id": "m_dead", "parentId": "m1", "timestamp": "2026-08-14T00:00:02Z", "message": {"role": "assistant", "content": [{"type": "text", "text": "rewound work"}]}},
                # Live branch:
                {"type": "message", "id": "m2", "parentId": "m1", "timestamp": "2026-08-14T00:00:03Z", "message": {"role": "assistant", "content": [{"type": "text", "text": "live work"}]}},
            ]
            with session_file.open("w", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")
            res = read_commandcode_session(session_file)
            self.assertEqual(res["tool"], "commandcode")
            # Compaction text moved to prior_context:
            self.assertIsNotNone(res["prior_context"])
            self.assertIn("Summary of prior work", res["prior_context"]["text"])
            # Live thread contains live work, not rewound work:
            texts = [t["text"] for t in res["turns"]]
            self.assertIn("live work", texts)
            self.assertNotIn("rewound work", texts)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_harness_preamble_filtering(self):
        """Test system instructions or injected preambles are filtered out from user queries."""
        preambles = [
            "# AGENTS.md instructions for project\nDo X",
            "<INSTRUCTIONS>\nSome system prompt\n</INSTRUCTIONS>",
            "Another language model started to solve this problem...",
            "[Request interrupted by user]",
        ]
        for p in preambles:
            self.assertTrue(sr._is_generated_meta_text(p))

    def test_maka_session_reader(self):
        td = tempfile.mkdtemp()
        try:
            db_path = Path(td) / "runtime.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE session_metadata (session_id TEXT PRIMARY KEY, title TEXT, payload_json TEXT, "
                "created_at INTEGER, last_used_at INTEGER, last_message_at INTEGER)"
            )
            conn.execute(
                "CREATE TABLE session_metadata_tombstones (session_id TEXT PRIMARY KEY)"
            )
            conn.execute(
                "CREATE TABLE session_messages (session_id TEXT, sequence INTEGER, message_type TEXT, "
                "message_ts INTEGER, record_json TEXT)"
            )
            header = json.dumps({"name": "Test Maka Session", "cwd": td})
            msg1 = json.dumps({"type": "user", "text": "hello maka"})
            msg2 = json.dumps({"type": "assistant", "text": "I will help you"})
            msg3 = json.dumps({"type": "tool_call", "toolName": "read_file", "args": {"path": "test.txt"}})
            conn.execute(
                "INSERT INTO session_metadata VALUES ('s1', 'Test Maka Session', ?, 1000, 2000, 2000)",
                (header,)
            )
            conn.execute("INSERT INTO session_messages VALUES ('s1', 1, 'user', 1000, ?)", (msg1,))
            conn.execute("INSERT INTO session_messages VALUES ('s1', 2, 'assistant', 2000, ?)", (msg2,))
            conn.execute("INSERT INTO session_messages VALUES ('s1', 3, 'tool_call', 2000, ?)", (msg3,))
            conn.commit()
            conn.close()

            res = read_maka_session(db_path, "s1")
            self.assertEqual(res["tool"], "maka")
            self.assertEqual(res["session_id"], "s1")
            self.assertEqual(len(res["turns"]), 2)
            digest = sr.build_digest(res)
            self.assertEqual(digest["turns_total"], 2)
            rendered = sr.render_digest(res)
            self.assertIn("Test Maka Session", rendered)
        finally:
            gc.collect()
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_amp_session_reader(self):
        td = tempfile.mkdtemp()
        try:
            session_file = Path(td) / "thread.json"
            thread = {
                "id": "amp-1",
                "title": "Amp Session",
                "created": 1000000,
                "messages": [
                    {"role": "user", "content": [{"type": "text", "text": "do work"}]},
                    {"role": "assistant", "content": [{"type": "text", "text": "done work"}]}
                ]
            }
            session_file.write_text(json.dumps(thread), encoding="utf-8")
            res = read_amp_session(session_file)
            self.assertEqual(res["tool"], "amp")
            self.assertEqual(res["session_id"], "amp-1")
            self.assertEqual(len(res["turns"]), 2)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_qoder_session_reader(self):
        td = tempfile.mkdtemp()
        try:
            session_file = Path(td) / "00000000-0000-0000-0000-000000000011.jsonl"
            records = [
                {"type": "user", "uuid": "u1", "parentUuid": None, "message": {"role": "user", "content": "qoder task"}},
                {"type": "assistant", "uuid": "a1", "parentUuid": "u1", "message": {"role": "assistant", "content": "qoder reply"}},
            ]
            with session_file.open("w", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")
            res = read_qoder_session(session_file)
            self.assertEqual(res["tool"], "qoder")
            self.assertEqual(len(res["turns"]), 2)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_codex_session_reader(self):
        td = tempfile.mkdtemp()
        try:
            session_file = Path(td) / "rollout-2026-08-14T00-00-00-00000000-0000-0000-0000-000000000002.jsonl"
            records = [
                {"type": "session_meta", "payload": {"id": "00000000-0000-0000-0000-000000000002", "source": "cli"}},
                {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [{"type": "text", "text": "test codex"}]}},
                {"type": "response_item", "payload": {"type": "message", "role": "assistant", "content": [{"type": "text", "text": "codex response"}]}},
            ]
            with session_file.open("w", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")
            res = read_codex_session(session_file)
            self.assertEqual(res["tool"], "codex")
            self.assertEqual(len(res["turns"]), 2)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_grok_session_reader(self):
        td = tempfile.mkdtemp()
        try:
            session_dir = Path(td) / "grok_session_1"
            session_dir.mkdir()
            summary = {
                "info": {"id": "grok-1", "cwd": td},
                "generated_title": "Grok Session Test",
                "last_active_at": 1786000000000,
            }
            (session_dir / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
            records = [
                {"type": "user", "content": [{"type": "text", "text": "<user_query>grok prompt</user_query>"}]},
                {"type": "assistant", "content": [{"type": "text", "text": "grok answer"}]},
            ]
            with (session_dir / "chat_history.jsonl").open("w", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")
            res = read_grok_session(session_dir)
            self.assertEqual(res["tool"], "grok")
            self.assertEqual(res["session_id"], "grok-1")
            self.assertEqual(len(res["turns"]), 2)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_opencode_and_zcode_reader(self):
        td = tempfile.mkdtemp()
        try:
            db_path = Path(td) / "opencode.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT, title TEXT, "
                "time_created INTEGER, time_updated INTEGER, agent TEXT, model TEXT, task_type TEXT, time_archived INTEGER)"
            )
            conn.execute(
                "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)"
            )
            conn.execute(
                "CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT)"
            )
            conn.execute(
                "INSERT INTO session VALUES ('ses_1', ?, 'Opencode Title', 1000, 2000, 'agent', 'model', NULL, 0)",
                (td,)
            )
            msg1 = json.dumps({"role": "user"})
            part1 = json.dumps({"type": "text", "text": "opencode query"})
            msg2 = json.dumps({"role": "assistant"})
            part2 = json.dumps({"type": "text", "text": "opencode answer"})
            conn.execute("INSERT INTO message VALUES ('m1', 'ses_1', 1000, ?)", (msg1,))
            conn.execute("INSERT INTO part VALUES ('p1', 'm1', 'ses_1', 1000, ?)", (part1,))
            conn.execute("INSERT INTO message VALUES ('m2', 'ses_1', 2000, ?)", (msg2,))
            conn.execute("INSERT INTO part VALUES ('p2', 'm2', 'ses_1', 2000, ?)", (part2,))
            conn.commit()
            conn.close()

            res = read_opencode_session(db_path, "ses_1")
            self.assertEqual(res["tool"], "opencode")
            self.assertEqual(len(res["turns"]), 2)

            res_z = read_zcode_session(db_path, "ses_1")
            self.assertEqual(res_z["tool"], "zcode")
            self.assertEqual(len(res_z["turns"]), 2)
        finally:
            gc.collect()
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_zcode_latest_schema_model_and_subagent_filter(self):
        """zcode 0.17 drops session.model, names the field modelId, and marks children."""
        td = tempfile.mkdtemp()
        try:
            db_path = Path(td) / "zcode.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE session (id TEXT PRIMARY KEY, directory TEXT, title TEXT, "
                "time_created INTEGER, time_updated INTEGER, time_archived INTEGER, "
                "time_deleted INTEGER, task_type TEXT, parent_id TEXT)"
            )
            conn.execute(
                "CREATE TABLE message (id TEXT PRIMARY KEY, session_id TEXT, time_created INTEGER, data TEXT)"
            )
            conn.execute(
                "CREATE TABLE part (id TEXT PRIMARY KEY, message_id TEXT, session_id TEXT, time_created INTEGER, data TEXT)"
            )
            conn.executemany(
                "INSERT INTO session VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?)",
                [
                    ("ses_main", td, "Main", 1000, 3000, "interactive", None),
                    ("ses_child", td, "Child", 1000, 4000, "workflow_child", "ses_main"),
                    ("ses_deleted", td, "Deleted", 1000, 5000, "interactive", None),
                ],
            )
            conn.execute("UPDATE session SET time_deleted = 6000 WHERE id = 'ses_deleted'")
            conn.execute(
                "INSERT INTO message VALUES ('m1', 'ses_main', 1000, ?)",
                (json.dumps({"role": "user"}),),
            )
            conn.execute(
                "INSERT INTO part VALUES ('p1', 'm1', 'ses_main', 1000, ?)",
                (json.dumps({"type": "text", "text": "fix it"}),),
            )
            conn.execute(
                "INSERT INTO message VALUES ('m2', 'ses_main', 2000, ?)",
                (json.dumps({"role": "assistant", "modelId": "GLM-5.3-Flash", "agent": "zcode-agent"}),),
            )
            conn.execute(
                "INSERT INTO part VALUES ('p2', 'm2', 'ses_main', 2000, ?)",
                (json.dumps({"type": "text", "text": "done"}),),
            )
            conn.commit()
            conn.close()

            res = read_zcode_session(db_path, "ses_main")
            self.assertEqual(res["model"], "GLM-5.3-Flash")
            self.assertEqual(res["agent"], "zcode-agent")
            self.assertEqual(len(res["turns"]), 2)

            listed = _discover_opencode_schema([db_path], "zcode", "zcode-cli", None, 0)
            self.assertEqual([row["session_id"] for row in listed], ["ses_main"])
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_readonly_uri_avoids_stale_wal_index(self):
        """An empty WAL (checkpointed) must not make read-only opens depend on -shm."""
        td = tempfile.mkdtemp()
        try:
            db_path = Path(td) / "store.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE session (id TEXT)")
            conn.commit()
            conn.close()

            uri = rc._sqlite_readonly_uri(db_path)
            self.assertIn("mode=ro", uri)
            self.assertIn("immutable=1", uri)

            Path(str(db_path) + "-wal").write_bytes(b"x" * 32)
            uri = rc._sqlite_readonly_uri(db_path)
            self.assertIn("mode=ro", uri)
            self.assertNotIn("immutable=1", uri)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_opencode2_reader(self):
        """Test opencode v2 reader (session_v2 + session_message schema)."""
        td = tempfile.mkdtemp()
        try:
            db_path = Path(td) / "opencode.db"
            conn = sqlite3.connect(db_path)
            # v2 schema: session_v2 + session_message + todo
            conn.execute(
                "CREATE TABLE session_v2 (id TEXT PRIMARY KEY, directory TEXT, "
                "title TEXT, time_created INTEGER, time_updated INTEGER, "
                "time_archived INTEGER, agent TEXT, model TEXT, parent_id TEXT, "
                "version TEXT)"
            )
            conn.execute(
                "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, "
                "type TEXT, seq INTEGER, time_created INTEGER, time_updated INTEGER, "
                "data TEXT)"
            )
            conn.execute(
                "CREATE TABLE session_part (message_id TEXT, session_id TEXT, "
                "ordinal INTEGER, type TEXT, call_id TEXT, time_created INTEGER, "
                "time_updated INTEGER, data TEXT)"
            )
            conn.execute(
                "CREATE TABLE todo (session_id TEXT, content TEXT, status TEXT, "
                "priority TEXT, position INTEGER, time_created INTEGER, time_updated INTEGER)"
            )
            conn.execute(
                "INSERT INTO session_v2 VALUES ('ses_v2_1', ?, 'V2 Title', 1000, 2000, "
                "NULL, 'build', '{\"id\":\"test-model\",\"providerID\":\"opencode\"}', NULL, '0.0.0-beta')",
                (td,)
            )
            # user message: text at top level
            msg1_data = json.dumps({"time": {"created": 1000}, "text": "v2 user query"})
            # assistant message: production layout carries an EMPTY content
            # array; the real text/tool parts live in session_part rows.
            msg2_data = json.dumps({
                "time": {"created": 2000, "completed": 2001},
                "agent": "build",
                "model": {"id": "test-model", "providerID": "opencode"},
                "content": [],
            })
            conn.execute("INSERT INTO session_message VALUES ('m1', 'ses_v2_1', 'user', 0, 1000, 1000, ?)", (msg1_data,))
            conn.execute("INSERT INTO session_message VALUES ('m2', 'ses_v2_1', 'assistant', 1, 2000, 2001, ?)", (msg2_data,))
            part_text = json.dumps({"type": "text", "text": "v2 assistant reply"})
            part_tool = json.dumps({
                "type": "tool",
                "id": "call_1",
                "name": "edit",
                "state": {
                    "status": "completed",
                    "input": {"path": "src/main.rs", "oldString": "old", "newString": "new"},
                    "content": [{"type": "text", "text": "File updated"}],
                },
            })
            conn.execute(
                "INSERT INTO session_part VALUES ('m2', 'ses_v2_1', 1, 'text', NULL, 2000, 2000, ?)",
                (part_text,),
            )
            conn.execute(
                "INSERT INTO session_part VALUES ('m2', 'ses_v2_1', 2, 'tool', 'call_1', 2000, 2000, ?)",
                (part_tool,),
            )
            # todo entry
            conn.execute("INSERT INTO todo VALUES ('ses_v2_1', 'Fix bug', 'completed', 'high', 0, 1000, 1000)")
            conn.commit()
            conn.close()

            res = read_opencode2_session(db_path, "ses_v2_1")
            self.assertEqual(res["tool"], "opencode2")
            self.assertEqual(res["source"], "opencode-v2")
            self.assertEqual(res["session_id"], "ses_v2_1")
            self.assertEqual(res["title"], "V2 Title")
            self.assertEqual(res["cwd"], td)
            self.assertEqual(res["model"], "test-model")
            self.assertEqual(res["agent"], "build")
            # 2 turns: user + assistant
            self.assertEqual(len(res["turns"]), 2)
            # user turn
            self.assertEqual(res["turns"][0]["role"], "user")
            self.assertIn("v2 user query", res["turns"][0]["text"])
            # assistant turn with tool call
            self.assertEqual(res["turns"][1]["role"], "assistant")
            self.assertIn("v2 assistant reply", res["turns"][1]["text"])
            self.assertEqual(len(res["turns"][1]["tool_calls"]), 1)
            self.assertEqual(res["turns"][1]["tool_calls"][0]["name"], "edit")
            # tool result extracted from state.content
            self.assertEqual(len(res["turns"][1]["tool_results"]), 1)
            self.assertIn("File updated", res["turns"][1]["tool_results"][0]["content"])
            # files touched via WorkIndex
            files = res.get("files_touched", [])
            self.assertTrue(any("src/main.rs" in f.get("path", "") for f in files))
            # plan state from todo table
            plan = res.get("plan_state")
            self.assertIsNotNone(plan)
            self.assertTrue(any("Fix bug" in item.get("label", "") for item in plan["items"]))
            # digest renders
            digest = sr.build_digest(res)
            self.assertGreaterEqual(digest["turns_total"], 2)
            rendered = sr.render_digest(res)
            self.assertIn("V2 Title", rendered)
        finally:
            gc.collect()
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_opencode2_reader_error_and_compaction(self):
        """Test opencode v2 reader handles error states and compaction markers."""
        td = tempfile.mkdtemp()
        try:
            db_path = Path(td) / "opencode.db"
            conn = sqlite3.connect(db_path)
            conn.execute(
                "CREATE TABLE session_v2 (id TEXT PRIMARY KEY, directory TEXT, "
                "title TEXT, time_created INTEGER, time_updated INTEGER, "
                "time_archived INTEGER, agent TEXT, model TEXT, parent_id TEXT, "
                "version TEXT)"
            )
            conn.execute(
                "CREATE TABLE session_message (id TEXT PRIMARY KEY, session_id TEXT, "
                "type TEXT, seq INTEGER, time_created INTEGER, time_updated INTEGER, "
                "data TEXT)"
            )
            conn.execute(
                "INSERT INTO session_v2 VALUES ('ses_v2_2', ?, 'Error Test', 1000, 2000, "
                "NULL, 'build', NULL, NULL, '0.0.0-beta')",
                (td,)
            )
            # user message
            msg1 = json.dumps({"time": {"created": 1000}, "text": "do something"})
            # assistant with a failed tool call (error in state)
            msg2 = json.dumps({
                "time": {"created": 2000, "completed": 2001},
                "content": [
                    {
                        "type": "tool",
                        "id": "call_err",
                        "name": "read",
                        "state": {
                            "status": "error",
                            "input": {"path": "missing.rs"},
                            "error": {"type": "unknown", "message": "File not found"},
                        },
                    },
                ],
            })
            # compaction marker
            msg3 = json.dumps({"time": {"created": 1500}})
            # synthetic message (should be dropped)
            msg4 = json.dumps({"time": {"created": 1600}, "text": "harness injected"})
            conn.execute("INSERT INTO session_message VALUES ('m1', 'ses_v2_2', 'user', 0, 1000, 1000, ?)", (msg1,))
            conn.execute("INSERT INTO session_message VALUES ('m2', 'ses_v2_2', 'assistant', 1, 2000, 2001, ?)", (msg2,))
            conn.execute("INSERT INTO session_message VALUES ('m3', 'ses_v2_2', 'compaction', 2, 1500, 1500, ?)", (msg3,))
            conn.execute("INSERT INTO session_message VALUES ('m4', 'ses_v2_2', 'synthetic', 3, 1600, 1600, ?)", (msg4,))
            conn.commit()
            conn.close()

            res = read_opencode2_session(db_path, "ses_v2_2")
            self.assertEqual(res["tool"], "opencode2")
            # 2 turns: user + assistant (compaction and synthetic dropped)
            self.assertEqual(len(res["turns"]), 2)
            # tool result is an error
            assistant_turn = res["turns"][1]
            self.assertEqual(len(assistant_turn["tool_results"]), 1)
            self.assertTrue(assistant_turn["tool_results"][0]["is_error"])
            self.assertIn("File not found", assistant_turn["tool_results"][0]["content"])
            # warnings: history_compacted + harness_text_dropped
            warning_codes = {w["code"] for w in res["warnings"]}
            self.assertIn("history_compacted", warning_codes)
            self.assertIn("harness_text_dropped", warning_codes)
        finally:
            gc.collect()
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_pi_reader(self):
        """Test pi (pi-coding-agent) JSONL session reader."""
        td = tempfile.mkdtemp()
        try:
            session_file = Path(td) / "2026-08-21T08-56-34-036Z_test-pi-session.jsonl"
            records = [
                {"type": "session", "version": 3, "id": "test-pi-session", "timestamp": "2026-08-21T08:56:34.036Z", "cwd": td},
                {"type": "model_change", "id": "m1", "parentId": None, "timestamp": "2026-08-21T08:56:34.099Z", "provider": "openrouter", "modelId": "test-model"},
                {"type": "thinking_level_change", "id": "t1", "parentId": "m1", "timestamp": "2026-08-21T08:56:34.099Z", "thinkingLevel": "medium"},
                {"type": "message", "id": "u1", "parentId": "t1", "timestamp": "2026-08-21T08:57:23.443Z", "message": {"role": "user", "content": [{"type": "text", "text": "hello pi"}], "timestamp": 1787302643439}},
                {"type": "message", "id": "a1", "parentId": "u1", "timestamp": "2026-08-21T08:57:25.000Z", "message": {"role": "assistant", "content": [
                    {"type": "thinking", "thinking": "user said hello"},
                    {"type": "text", "text": "Hi! I'm pi."},
                    {"type": "toolCall", "id": "call-1", "name": "bash", "arguments": {"command": "ls -la"}},
                ]}},
                {"type": "message", "id": "r1", "parentId": "a1", "timestamp": "2026-08-21T08:57:26.000Z", "message": {"role": "toolResult", "toolCallId": "call-1", "toolName": "bash", "content": [{"type": "text", "text": "total 0\ndrwxr-xr-x 2 user staff 64"}]}},
                {"type": "message", "id": "a2", "parentId": "r1", "timestamp": "2026-08-21T08:57:27.000Z", "message": {"role": "assistant", "content": [
                    {"type": "text", "text": "Done!"},
                ]}},
            ]
            with session_file.open("w", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")

            res = read_pi_session(session_file)
            self.assertEqual(res["tool"], "pi")
            self.assertEqual(res["source"], "pi-coding-agent")
            self.assertEqual(res["session_id"], "test-pi-session")
            self.assertEqual(res["cwd"], td)
            self.assertEqual(res["model"], "test-model")
            # 3 turns: user + 2 assistant (toolResult 附加到 assistant)
            self.assertEqual(len(res["turns"]), 3)
            # user turn
            self.assertEqual(res["turns"][0]["role"], "user")
            self.assertIn("hello pi", res["turns"][0]["text"])
            # first assistant turn with tool call + result
            self.assertEqual(res["turns"][1]["role"], "assistant")
            self.assertIn("Hi! I'm pi.", res["turns"][1]["text"])
            self.assertEqual(len(res["turns"][1]["tool_calls"]), 1)
            self.assertEqual(res["turns"][1]["tool_calls"][0]["name"], "bash")
            # tool result attached
            self.assertEqual(len(res["turns"][1]["tool_results"]), 1)
            self.assertIn("total 0", res["turns"][1]["tool_results"][0]["content"])
            # second assistant turn (no tools)
            self.assertEqual(res["turns"][2]["role"], "assistant")
            self.assertIn("Done!", res["turns"][2]["text"])
            # thinking records skipped -> warning
            warning_codes = {w["code"] for w in res["warnings"]}
            self.assertIn("unsafe_records_skipped", warning_codes)
            # digest renders
            digest = sr.build_digest(res)
            self.assertGreaterEqual(digest["turns_total"], 3)
            rendered = sr.render_digest(res)
            self.assertIn("pi", rendered.lower())
        finally:
            gc.collect()
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_dsh_reader(self):
        """Test DSH (DeepSeek Harness) zstd-compressed JSONL session reader."""
        try:
            import zstandard
        except ImportError:
            self.skipTest("zstandard not available")
        td = tempfile.mkdtemp()
        try:
            session_dir = Path(td) / "session-test-dsh-uuid"
            session_dir.mkdir()
            session_file = session_dir / "session.jsonl.zstd"
            records = [
                {"type": "session", "version": 0, "id": "session-test-dsh-uuid", "createdAt": 1787305966585, "cwd": td, "delegationDepth": 0, "agentPreset": "standard"},
                {"type": "permission/preset", "seq": 0, "time": 1787305966706, "data": {"preset": "workspace-write", "origin": "default"}},
                {"type": "session/title", "seq": 11, "time": 1787306265633, "data": {"title": "测试 DSH", "source": {"kind": "fallback"}}},
                {"type": "user/message", "seq": 7, "time": 1787306087428, "data": {"content": [{"type": "text", "text": "你好"}], "source": {"kind": "user"}, "role": "user", "id": "u1"}},
                {"type": "user/message", "seq": 8, "time": 1787306087429, "data": {"content": [{"type": "text", "text": "system context"}], "source": {"kind": "plugin"}, "role": "user", "id": "u2"}},
                {"type": "assistant/message", "seq": 291, "time": 1787306091847, "data": {"turn": 1, "step": 1, "message": {"role": "assistant", "content": [
                    {"type": "reasoning", "text": "user said hello"},
                    {"type": "text", "text": "你好！我是 DSH。"},
                ], "source": {"kind": "model", "model": "deepseek-v4-flash"}}}},
                {"type": "tool/call", "seq": 398, "time": 1787306298999, "data": {"turn": 3, "step": 1, "callId": "call-1", "name": "web_search", "arguments": '{"queries":["test query"]}'}},
                {"type": "tool/result", "seq": 399, "time": 1787306299011, "data": {"turn": 3, "step": 1, "message": {"source": {"kind": "tool", "callId": "call-1"}, "content": [
                    {"type": "tool-result", "toolCallId": "call-1", "content": [{"type": "text", "text": "Search results here"}], "isError": False},
                ], "role": "user", "id": "r1"}}},
            ]
            # 写入 zstd 压缩的 JSONL
            jsonl_content = "\n".join(json.dumps(r) for r in records) + "\n"
            cctx = zstandard.ZstdCompressor()
            compressed = cctx.compress(jsonl_content.encode("utf-8"))
            session_file.write_bytes(compressed)

            res = read_dsh_session(session_file)
            self.assertEqual(res["tool"], "dsh")
            self.assertEqual(res["source"], "deepseek-harness")
            self.assertEqual(res["session_id"], "session-test-dsh-uuid")
            self.assertEqual(res["cwd"], td)
            self.assertEqual(res["title"], "测试 DSH")
            self.assertEqual(res["model"], "deepseek-v4-flash")
            # 3 turns: user (plugin 消息被跳过) + assistant + tool/call
            self.assertEqual(len(res["turns"]), 3)
            # user turn
            self.assertEqual(res["turns"][0]["role"], "user")
            self.assertIn("你好", res["turns"][0]["text"])
            # assistant turn
            self.assertEqual(res["turns"][1]["role"], "assistant")
            self.assertIn("你好！我是 DSH。", res["turns"][1]["text"])
            # tool/call turn with result
            self.assertEqual(res["turns"][2]["role"], "assistant")
            self.assertEqual(len(res["turns"][2]["tool_calls"]), 1)
            self.assertEqual(res["turns"][2]["tool_calls"][0]["name"], "web_search")
            self.assertEqual(len(res["turns"][2]["tool_results"]), 1)
            self.assertIn("Search results", res["turns"][2]["tool_results"][0]["content"])
            # plugin message dropped -> warning
            warning_codes = {w["code"] for w in res["warnings"]}
            self.assertIn("harness_text_dropped", warning_codes)
            # digest renders
            digest = sr.build_digest(res)
            self.assertGreaterEqual(digest["turns_total"], 3)
            rendered = sr.render_digest(res)
            self.assertIn("DSH", rendered)
        finally:
            gc.collect()
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_devin_cli_reader(self):
        td = tempfile.mkdtemp()
        try:
            session_file = Path(td) / "devin-cli-1.json"
            data = {
                "session_id": "devin-cli-1",
                "steps": [
                    {"source": "user", "message": "hello devin", "timestamp": "2026-08-14T00:00:00Z"},
                    {"source": "agent", "message": "hello user", "timestamp": "2026-08-14T00:00:01Z"}
                ]
            }
            session_file.write_text(json.dumps(data), encoding="utf-8")
            res = read_devin_cli_session(session_file)
            self.assertEqual(res["tool"], "devin")
            self.assertEqual(res["source"], "devin-cli")
            self.assertEqual(len(res["turns"]), 2)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_cursor_reader(self):
        td = tempfile.mkdtemp()
        try:
            transcript = Path(td) / "cursor_session.jsonl"
            records = [
                {"role": "user", "content": [{"type": "text", "text": "cursor user query"}]},
                {"role": "assistant", "content": [{"type": "text", "text": "cursor assistant answer"}]},
            ]
            with transcript.open("w", encoding="utf-8") as f:
                for r in records:
                    f.write(json.dumps(r) + "\n")
            candidate = {
                "tool": "cursor",
                "source": "cursor-transcript",
                "session_id": "cur-1",
                "path": str(transcript),
                "title": "Cursor Test",
                "cwd": td,
                "updated_at_ms": 1786000000000,
            }
            res = read_cursor_session(candidate)
            self.assertEqual(res["tool"], "cursor")
            self.assertEqual(len(res["turns"]), 2)
        finally:
            import shutil
            shutil.rmtree(td, ignore_errors=True)

    def test_render_human_and_digest(self):
        sample_result = {
            "tool": "claude",
            "source": "claude-code",
            "session_id": "test-id",
            "title": "Test Title",
            "cwd": "D:/test",
            "branch": "main",
            "updated_at": "2026-08-14T00:00:00+00:00",
            "path": "D:/test/file.jsonl",
            "turns": [
                {"role": "user", "text": "do something", "tool_calls": [], "tool_results": []},
                {"role": "assistant", "text": "did it", "tool_calls": [], "tool_results": []},
            ],
            "warnings": [],
        }
        human = rr.render_human(sample_result)
        digest = rr.render_digest(sample_result)
        self.assertIn("INERT FOREIGN HISTORY", human)
        self.assertIn("INERT FOREIGN HISTORY", digest)
        self.assertIn("Test Title", human)
        self.assertIn("Test Title", digest)

    def test_digest_defaults_stay_compact(self):
        turns = []
        for index in range(20):
            turns.append({"role": "user", "text": f"request {index}", "tool_calls": [], "tool_results": []})
            turns.append({"role": "assistant", "text": f"answer {index}", "tool_calls": [], "tool_results": []})
        sample = {
            "tool": "claude",
            "source": "claude-code",
            "session_id": "compact-id",
            "title": "Compact",
            "cwd": "D:/test",
            "updated_at": "2026-08-14T00:00:00+00:00",
            "path": "D:/test/file.jsonl",
            "turns": turns,
            "warnings": [],
            "files_touched": [
                {"path": f"src/file-{index}.py", "write": 1, "read": 0, "mentioned": 0}
                for index in range(12)
            ],
            "plan_state": {
                "source": "TaskCreate/TaskUpdate",
                "items": [
                    {"status": "completed", "label": f"done {index}"}
                    for index in range(10)
                ] + [
                    {"status": "in_progress", "label": "open one"},
                    {"status": "pending", "label": "open two"},
                ],
            },
            "last_user_request": "request 19",
            "last_assistant_action": "answer 19",
        }
        digest = rr.build_digest(sample)
        self.assertEqual(len(digest["request_arc"]), 8)
        self.assertEqual(digest["request_arc_total"], 20)
        self.assertEqual(digest["request_arc_omitted"], 12)
        self.assertLessEqual(digest["narration_shown"], 10)
        self.assertLessEqual(digest["turns_shown"], 16)
        self.assertEqual(len(digest["files_touched"]), 10)
        self.assertEqual(digest["files_total"], 12)
        self.assertEqual(digest["plan_state"]["completed"], 10)
        self.assertEqual(digest["plan_state"]["open"], 2)
        self.assertEqual(digest["plan_state"]["omitted"], 7)
        rendered = rr.render_digest(sample)
        self.assertIn("last 8 of 20 user requests", rendered)
        self.assertIn("10 done, 2 open", rendered)
        self.assertIn("7 more plan item(s) omitted", rendered)
        self.assertIn("12 total, showing 10", rendered)


if __name__ == "__main__":
    unittest.main()


class SafeTextTests(unittest.TestCase):
    def test_matches_unicode_categories_over_every_code_point(self):
        # The regex must replace exactly General_Category Cc/Cs, minus tab and
        # newline -- the definition the per-character loop it replaced used.
        import unicodedata

        expected = []
        for cp in range(0x110000):
            ch = chr(cp)
            unsafe = ch not in ("\n", "\t") and unicodedata.category(ch) in {"Cc", "Cs"}
            expected.append("�" if unsafe else ch)
        text = "".join(chr(cp) for cp in range(0x110000))
        self.assertEqual(rc._safe_text(text), "".join(expected))

    def test_terminal_escapes_are_neutralised(self):
        self.assertEqual(rc._safe_text("a\tb\nc\x1b[31m\r"), "a\tb\nc�[31m�")
        self.assertEqual(rc._safe_text(None), "")
        self.assertEqual(rc._safe_text(12), "12")


class WorkBuddyTests(unittest.TestCase):
    """WorkBuddy (CodeBuddy-based) transcripts under ~/.workbuddy/projects."""

    MAIN_ID = "11111111-2222-4333-8444-555555555555"

    def setUp(self):
        from unittest import mock

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / ".workbuddy"
        self.project = self.root / "projects" / "Users-me-proj"
        self.project.mkdir(parents=True)
        self.cwd = "/Users/me/proj"
        patcher = mock.patch.dict(os.environ, {"WORKBUDDY_CONFIG_DIR": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def write(self, name, records):
        path = self.project / name
        path.write_text("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n"
                                for r in records), encoding="utf-8")
        return path

    def user(self, text, **provider):
        return {"type": "message", "role": "user", "cwd": self.cwd, "sessionId": self.MAIN_ID,
                "timestamp": 1791625966510, "providerData": provider,
                "content": [{"type": "input_text", "text": text}]}

    def main_session(self):
        reminder = ('<system-reminder data-role="user-context">\n<user_info>\nOS Version: darwin\n'
                    '</user_info>\n</system-reminder>\n')
        return self.write(f"{self.MAIN_ID}.jsonl", [
            {"type": "session-meta", "sessionId": self.MAIN_ID, "timestamp": 1791625967469, "meta": {}},
            self.user(reminder + "<user_query>\nfix the login retry\n</user_query>", agent="cli"),
            {"type": "reasoning", "content": [], "rawContent": [{"type": "reasoning_text", "text": "secret"}]},
            {"type": "function_call", "name": "Write", "callId": "c1", "cwd": self.cwd,
             "arguments": json.dumps({"file_path": "/Users/me/proj/src/login.py", "content": "x"})},
            {"type": "function_call", "name": "Write", "callId": "c2", "cwd": self.cwd,
             "arguments": json.dumps({"file_path": "/Users/me/proj/.workbuddy/memory/today.md", "content": "x"})},
            {"type": "function_call_result", "callId": "c1", "status": "completed",
             "output": {"type": "text", "text": "ok"}},
            {"type": "function_call_result", "callId": "c2", "status": "incomplete",
             "output": {"type": "text", "text": "\u001b[31mUnknown command\u001b[0m"}},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "Fixed it."}],
             "providerData": {"model": "hy3"}},
            self.user("/compact", agent="compact", isCompactInternal=True),
            self.user("<cb_summary>\nSummary of the conversation so far: login work.\n</cb_summary>",
                      agent="cli", isCompactInternal=True, isCompacted=True),
            self.user('<teammate-message teammate_id="analyst">report</teammate-message>', agent="cli"),
            {"type": "message", "role": "user", "content": [
                {"type": "image_blob_ref", "blob_id": "b1"}, {"type": "input_text", "text": "and this screenshot"}]},
            {"type": "ai-title", "aiTitle": "AI title", "sessionId": self.MAIN_ID},
            {"type": "custom-title", "customTitle": "Login retry fix", "sessionId": self.MAIN_ID},
        ])

    def test_reader_separates_requests_from_harness_text(self):
        res = read_workbuddy_session(self.main_session())
        self.assertEqual(res["tool"], "workbuddy")
        self.assertEqual(res["source"], "workbuddy")
        self.assertEqual(res["session_id"], self.MAIN_ID)
        self.assertEqual(res["title"], "Login retry fix")
        self.assertEqual(res["model"], "hy3")
        requests = [t["text"] for t in res["turns"] if t["role"] == "user"]
        self.assertEqual(requests, ["fix the login retry", "and this screenshot"])
        self.assertIn("login work", res["prior_context"]["text"])
        codes = {w["code"] for w in res["warnings"]}
        self.assertTrue({"history_compacted", "harness_text_dropped", "unsafe_records_skipped",
                         "attachments_skipped"} <= codes)
        self.assertNotIn("subagent_session", codes)
        results = res["turns"][1]["tool_results"]
        self.assertEqual([r["is_error"] for r in results], [False, True])
        self.assertNotIn("\u001b", results[1]["content"])
        touched = [f["path"] for f in res["files_touched"]]
        self.assertIn("src/login.py", touched)
        self.assertFalse(any(".workbuddy" in p for p in touched))
        self.assertNotIn("secret", sr.render_digest(res))

    def test_listing_skips_teammates_and_uses_sidecar_cwd(self):
        from reader_discovery import discover_sessions, resolve_session

        self.main_session()
        self.write("agent-abc12345.jsonl", [
            self.user('<teammate-message teammate_id="team-lead">analyse</teammate-message>', agent="analyst"),
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "done"}]},
        ])
        migrated = "0123456789abcdef0123456789abcdef"
        self.write(f"{migrated}.jsonl", [
            {"type": "message", "role": "user", "content": "clean the 8085 port"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]},
        ])
        (self.project / f"{migrated}.meta.json").write_text(json.dumps({"cwd": self.cwd}))

        listed = {s["session_id"]: s for s in discover_sessions("workbuddy", self.cwd, 0)}
        self.assertEqual(set(listed), {self.MAIN_ID, migrated})
        self.assertEqual(listed[migrated]["title"], "clean the 8085 port")
        self.assertEqual(listed[self.MAIN_ID]["title"], "Login retry fix")

        for native in (migrated, "agent-abc12345"):
            found = resolve_session("workbuddy", native, "/elsewhere")
            self.assertEqual(Path(found["path"]).stem, native)
        teammate = read_workbuddy_session(self.project / "agent-abc12345.jsonl")
        self.assertIn("subagent_session", {w["code"] for w in teammate["warnings"]})
        self.assertEqual([t["role"] for t in teammate["turns"]], ["assistant"])

    def test_aliases(self):
        self.assertEqual(sr.TOOL_ALIASES.get("work-buddy"), "workbuddy")
        self.assertIn("workbuddy", sr.TOOLS)

    def test_running_inside_workbuddy_skips_its_own_session(self):
        from unittest import mock
        from reader_discovery import current_session_ids, resolve_session

        older = "99999999-8888-4777-8666-555555555555"
        path = self.write(f"{older}.jsonl", [
            {"type": "message", "role": "user", "cwd": self.cwd, "sessionId": older,
             "content": "earlier work"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]},
        ])
        os.utime(path, (1_700_000_000, 1_700_000_000))
        self.main_session()  # newest: the session this agent is running in
        with mock.patch.dict(os.environ, {"CODEBUDDY_SESSION_ID": self.MAIN_ID.upper(),
                                          "CLAUDE_SESSION_ID": ""}):
            exclude = current_session_ids()
            self.assertIn(self.MAIN_ID, exclude)
            latest = resolve_session("workbuddy", "latest", self.cwd, exclude=exclude)
            self.assertEqual(latest["session_id"], older)
            # Naming the running session explicitly is still honoured.
            named = resolve_session("workbuddy", self.MAIN_ID, self.cwd, exclude=exclude)
            self.assertEqual(named["session_id"], self.MAIN_ID)


class StepCodeTests(unittest.TestCase):
    """Step Code v3 JSONL sessions under ~/.stepcode/agent/sessions."""

    MAIN_ID = "11111111-2222-4333-8444-555555555555"
    OLDER_ID = "99999999-8888-4777-8666-555555555555"

    def setUp(self):
        from unittest import mock

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / ".stepcode"
        self.project = self.root / "agent" / "sessions" / "--tmp-proj--"
        self.project.mkdir(parents=True)
        self.cwd = str(Path(self.tmp.name) / "proj")
        patcher = mock.patch.dict(os.environ, {"STEPCODE_CONFIG_DIR": str(self.root)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, session_id, records, name=None):
        path = self.project / (name or f"2026-12-05T00-00-00-000Z_{session_id}.jsonl")
        path.write_text(
            "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records),
            encoding="utf-8",
        )
        return path

    def message(self, identifier, parent, role, content, timestamp="2026-12-05T00:00:01Z", **extra):
        return {
            "type": "message",
            "id": identifier,
            "parentId": parent,
            "timestamp": timestamp,
            "message": {"role": role, "content": content, **extra},
        }

    def main_session(self):
        return self.write(self.MAIN_ID, [
            {"type": "session", "id": self.MAIN_ID, "parentId": None,
             "timestamp": "2026-12-05T00:00:00Z", "cwd": self.cwd, "version": 3},
            {"type": "custom_message", "customType": "step-runtime-context",
             "id": "ctx", "parentId": "s", "timestamp": "2026-12-05T00:00:00Z",
             "content": "<system-reminder>branch: main</system-reminder>",
             "display": False, "details": {"branch": "main"}},
            {"type": "session_info", "id": "info", "parentId": "ctx",
             "timestamp": "2026-12-05T00:00:00Z", "name": "StepCode handoff"},
            self.message("u1", "info", "user", [{"type": "text", "text": "fix the parser"}]),
            self.message("dead", "u1", "assistant", [{"type": "text", "text": "abandoned work"}],
                         timestamp="2026-12-05T00:00:02Z"),
            self.message("a1", "u1", "assistant", [
                {"type": "thinking", "thinking": "private reasoning", "thinkingSignature": "sig"},
                {"type": "text", "text": "I will inspect it."},
                {"type": "toolCall", "id": "call-1", "name": "write_file",
                 "arguments": {"path": self.cwd + "/src/parser.py", "content": "x"}},
            ], timestamp="2026-12-05T00:00:03Z", model="step-5"),
            self.message("r1", "a1", "toolResult", [{"type": "text", "text": "write failed"}],
                         timestamp="2026-12-05T00:00:04Z", toolCallId="call-1",
                         toolName="write_file", isError=True),
            {"type": "compaction", "id": "compact", "parentId": "r1",
             "timestamp": "2026-12-05T00:00:05Z", "summary": "Prior context: parser work."},
            self.message("u2", "compact", "user", [
                {"type": "text", "text": "continue with tests"},
                {"type": "image", "data": "not-replayed"},
            ], timestamp="2026-12-05T00:00:06Z"),
            self.message("a2", "u2", "assistant", [{"type": "text", "text": "Tests are next."}],
                         timestamp="2026-12-05T00:00:07Z", model="step-5"),
            {"type": "custom", "customType": "step.activity", "id": "tail",
             "parentId": "a2", "timestamp": "2026-12-05T00:00:08Z",
             "data": {"kind": "tool", "stage": "completed"}},
        ])

    def test_reader_renders_live_branch_and_compaction_safely(self):
        result = read_stepcode_session(self.main_session())
        self.assertEqual(result["tool"], "stepcode")
        self.assertEqual(result["source"], "stepcode")
        self.assertEqual(result["session_id"], self.MAIN_ID)
        self.assertEqual(result["title"], "StepCode handoff")
        self.assertEqual(result["branch"], "main")
        self.assertEqual(result["model"], "step-5")
        requests = [turn["text"] for turn in result["turns"] if turn["role"] == "user"]
        self.assertEqual(requests, ["fix the parser", "continue with tests\n[image content unavailable]"])
        texts = [turn["text"] for turn in result["turns"] if turn["role"] == "assistant"]
        self.assertNotIn("abandoned work", texts)
        self.assertNotIn("private reasoning", sr.render_digest(result))
        self.assertIn("Prior context: parser work.", result["prior_context"]["text"])
        calls = [call for turn in result["turns"] for call in turn["tool_calls"]]
        self.assertEqual([call["name"] for call in calls], ["write_file"])
        self.assertTrue(result["turns"][1]["tool_results"][0]["is_error"])
        self.assertIn("src/parser.py", [item["path"] for item in result["files_touched"]])
        codes = {warning["code"] for warning in result["warnings"]}
        self.assertTrue({"branch_records_skipped", "history_compacted", "attachments_skipped"} <= codes)

    def test_discovery_and_native_resolution(self):
        from reader_discovery import discover_sessions, resolve_session

        path = self.main_session()
        listed = discover_sessions("stepcode", self.cwd, 0)
        self.assertEqual([item["session_id"] for item in listed], [self.MAIN_ID])
        self.assertEqual(listed[0]["title"], "StepCode handoff")
        self.assertEqual(discover_sessions("stepcode", "/elsewhere", 0), [])
        self.assertEqual(
            Path(resolve_session("stepcode", self.MAIN_ID, "/elsewhere")["path"]).resolve(),
            path.resolve(),
        )
        self.assertEqual(resolve_session("stepcode", str(path), "/elsewhere")["session_id"], self.MAIN_ID)

    def test_json_uses_compact_digest_payload(self):
        self.main_session()
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = sr.main(["stepcode", "show", self.MAIN_ID, "--cwd", self.cwd, "--json"])
        self.assertEqual(rc, 0)
        payload = json.loads(buf.getvalue())
        self.assertIn("digest", payload)
        self.assertNotIn("turns", payload)
        self.assertNotIn("files_touched", payload)
        self.assertNotIn("plan_state", payload)

    def test_subagents_hidden_by_default_but_reachable_by_id(self):
        from reader_discovery import discover_sessions, resolve_session

        self.main_session()
        subagent_id = "subagent-aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        subagent = self.write(subagent_id, [
            {"type": "session", "id": subagent_id, "parentId": None,
             "timestamp": "2026-12-05T00:00:10Z", "cwd": self.cwd, "version": 3},
            self.message("sub-u", "s", "user", [{"type": "text", "text": "child work"}]),
        ], name=f"2026-12-05T00-00-10-000Z_{subagent_id}.jsonl")
        os.utime(subagent, (1_800_000_000, 1_800_000_000))

        listed = discover_sessions("stepcode", self.cwd, 0)
        self.assertEqual([item["session_id"] for item in listed], [self.MAIN_ID])
        included = discover_sessions("stepcode", self.cwd, 0, include_subagents=True)
        self.assertEqual({item["session_id"] for item in included}, {self.MAIN_ID, subagent_id})
        self.assertEqual(resolve_session("stepcode", "latest", self.cwd)["session_id"], self.MAIN_ID)
        self.assertEqual(
            resolve_session("stepcode", "latest", self.cwd, include_subagents=True)["session_id"],
            subagent_id,
        )
        self.assertEqual(
            resolve_session("stepcode", subagent_id, self.cwd)["session_id"],
            subagent_id,
        )

    def test_current_session_exclusion_and_aliases(self):
        from unittest import mock
        from reader_discovery import current_session_ids, resolve_session

        older = self.write(self.OLDER_ID, [
            {"type": "session", "id": self.OLDER_ID, "parentId": None,
             "timestamp": "2026-12-04T00:00:00Z", "cwd": self.cwd, "version": 3},
            self.message("old-u", "s", "user", [{"type": "text", "text": "older work"}]),
        ], name=f"2026-12-04T00-00-00-000Z_{self.OLDER_ID}.jsonl")
        os.utime(older, (1_700_000_000, 1_700_000_000))
        self.main_session()
        with mock.patch.dict(os.environ, {"STEPCODE_SESSION_ID": self.MAIN_ID.upper()}):
            excluded = current_session_ids()
            self.assertIn(self.MAIN_ID, excluded)
            latest = resolve_session("stepcode", "latest", self.cwd, exclude=excluded)
            self.assertEqual(latest["session_id"], self.OLDER_ID)
            named = resolve_session("stepcode", self.MAIN_ID, self.cwd, exclude=excluded)
            self.assertEqual(named["session_id"], self.MAIN_ID)
        self.assertEqual(sr.TOOL_ALIASES.get("step-code"), "stepcode")
        self.assertIn("stepcode", sr.TOOLS)


def _pbi(n):
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        if n:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pbs(field, value):
    raw = value.encode("utf-8") if isinstance(value, str) else value
    return _pbi((field << 3) | 2) + _pbi(len(raw)) + raw


def _pbv(field, n):
    return _pbi(field << 3) + _pbi(n)


class AntigravityTests(unittest.TestCase):
    """Antigravity SQLite-of-protobuf stores under ~/.gemini/<root>/conversations."""

    CONV_ID = "aaaaaaaa-0000-4000-8000-00000000000a"

    def setUp(self):
        from readers.antigravity import read_antigravity_session

        self.read = read_antigravity_session
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "antigravity"
        self.conv_dir = self.root / "conversations"
        self.conv_dir.mkdir(parents=True)
        self.cwd = str(Path(self.tmp.name) / "proj")
        Path(self.cwd).mkdir()

    def make_db(self, conv_id=None, nested=False):
        conv_id = conv_id or self.CONV_ID
        db_path = self.conv_dir / f"{conv_id}.db"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE steps (idx integer, step_type integer, status integer, "
                     "has_subtrajectory numeric, metadata blob, error_details blob, "
                     "permissions blob, task_details blob, render_info blob, step_payload blob)")
        conn.execute("CREATE TABLE trajectory_meta (trajectory_id text, cascade_id text, "
                     "trajectory_type integer, source integer)")
        conn.execute("CREATE TABLE trajectory_metadata_blob (id text, data blob)")
        uri = "file:///" + self.cwd.replace("\\", "/")
        envelope = (_pbs(1, uri) + _pbs(1, uri)
                    + _pbs(3, _pbs(1, "me/proj") + _pbs(2, "https://example.com/x.git"))
                    + _pbs(4, "main"))
        conn.execute("INSERT INTO trajectory_metadata_blob VALUES ('main', ?)",
                     (_pbs(1, envelope),))
        conn.execute("INSERT INTO trajectory_meta VALUES (?, ?, 4, 1)", ("traj-1", conv_id))
        meta = lambda call: _pbs(5, _pbs(4, call))
        steps = [
            (0, 14, 3, _pbv(1, 14) + _pbs(19, _pbs(2, "hello antigravity"))),
            (1, 15, 3, _pbv(1, 15) + _pbs(20, _pbs(3, "ag answer"))),
            (2, 132, 3, _pbv(1, 132) + meta(_pbs(1, "c1") + _pbs(2, "run_command")
                + _pbs(3, json.dumps({"CommandLine": 'git commit -m "ship it"'})))),
            (3, 8, 3, _pbv(1, 8) + meta(_pbs(1, "c2") + _pbs(2, "write_to_file")
                + _pbs(3, json.dumps({"TargetFile": self.cwd + "/src/a.py", "CodeContent": "x"})))
                + _pbs(14, _pbs(4, "file written"))),
            (4, 101, 3, _pbv(1, 101) + _pbs(114, _pbs(1, "task noise"))),
        ]
        conn.executemany("INSERT INTO steps (idx, step_type, status, step_payload) "
                         "VALUES (?, ?, ?, ?)", steps)
        conn.commit()
        conn.close()

        summaries = sqlite3.connect(self.root / "conversation_summaries.db")
        try:
            summaries.execute("CREATE TABLE conversation_summaries ("
                              "conversation_id text, title text, preview text, step_count integer, "
                              "last_modified_time datetime, workspace_uris text, status text, "
                              "source text, project_id text, agent_name text, "
                              "parent_conversation_id text, nesting_depth integer)")
        except sqlite3.OperationalError:
            pass
        summaries.execute(
            "INSERT INTO conversation_summaries (conversation_id, title, preview, "
            "last_modified_time, workspace_uris, parent_conversation_id, nesting_depth) "
            "VALUES (?, 'AG Title', '', '2026-10-21 04:45:47+00:00', ?, ?, ?)",
            (conv_id, json.dumps([uri]), "parent-1" if nested else "", 1 if nested else 0))
        summaries.commit()
        summaries.close()
        return db_path

    def test_reader_decodes_protobuf_steps(self):
        res = self.read(self.make_db())
        self.assertEqual(res["tool"], "antigravity")
        self.assertEqual(res["session_id"], self.CONV_ID)
        self.assertEqual(res["branch"], "main")
        self.assertEqual(res["title"], "AG Title")
        texts = [t["text"] for t in res["turns"]]
        self.assertIn("hello antigravity", texts)
        self.assertIn("ag answer", texts)
        calls = [c for t in res["turns"] for c in t["tool_calls"]]
        self.assertEqual([c["name"] for c in calls], ["run_command", "write_to_file"])
        self.assertEqual(res["git_activity"]["commits"], ["ship it"])
        touched = [f["path"] for f in res["files_touched"]]
        self.assertIn("src/a.py", touched)
        codes = {w["code"] for w in res["warnings"]}
        self.assertIn("unknown_records_skipped", codes)
        self.assertNotIn("subagent_session", codes)

    def test_nested_trajectory_warns_and_pb_rejected(self):
        nested_id = "bbbbbbbb-0000-4000-8000-00000000000b"
        res = self.read(self.make_db(nested_id, nested=True))
        self.assertIn("subagent_session", {w["code"] for w in res["warnings"]})
        pb = self.conv_dir / "cccccccc-0000-4000-8000-00000000000c.pb"
        pb.write_bytes(os.urandom(64))
        with self.assertRaises(sr.ReaderError):
            self.read(pb)

    def test_discovery_filters_cwd_and_skips_nested(self):
        from unittest import mock
        import readers.antigravity as ag

        self.make_db()
        self.make_db("bbbbbbbb-0000-4000-8000-00000000000b", nested=True)
        gemini = Path(self.tmp.name)
        with mock.patch.object(ag, "_antigravity_gemini_dir", return_value=gemini):
            listed = rd.discover_sessions("antigravity", self.cwd, 0)
            self.assertEqual([s["session_id"] for s in listed], [self.CONV_ID])
            self.assertEqual(listed[0]["title"], "AG Title")
