"""Tests for the parts that do not need the model or the network.

    python3 -m unittest discover tests

Every test runs against a throwaway notes folder and database.
"""
import datetime as dt
import importlib
import json
import os
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


class BuddyCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.record = pathlib.Path(self.tmp.name) / "notes"
        (self.record / "days").mkdir(parents=True)
        (self.record / "LOG.md").write_text("# Log\n\n")
        os.environ["BUDDY_RECORD"] = str(self.record)
        os.environ["BUDDY_STATE"] = str(pathlib.Path(self.tmp.name) / "state")
        # modules read their paths at import time, so load them fresh for each test
        import settings, record, day, adapters, memory
        self.record_mod, self.day, self.adapters, self.memory = (
            importlib.reload(m) for m in (record, day, adapters, memory))
        self.today = self.day.today()

    def tearDown(self):
        self.tmp.cleanup()
        os.environ.pop("BUDDY_RECORD", None)
        os.environ.pop("BUDDY_STATE", None)


class DayFile(BuddyCase):
    def test_writes_land_in_the_right_sections_and_are_logged(self):
        today, tomorrow = self.day.today(), self.day.today() + dt.timedelta(days=1)
        self.day.add_todo("Email Sam", tomorrow, "14:00")
        self.day.add_todo("Finish problem set", today)
        self.day.add_update("started the daemon", today)
        self.day.add_reflection("Good morning, lost the afternoon", today)
        text = self.day.day_path(today).read_text()
        self.assertIn("- [ ] Finish problem set [S-", self.day.get_section(text, "To-do"))
        self.assertIn("started the daemon", self.day.get_section(text, "Running update"))
        self.assertIn("lost the afternoon", self.day.get_section(text, "Reflection"))
        self.assertIn("- [ ] 14:00 Email Sam", self.day.day_path(tomorrow).read_text())
        log = (self.record / "LOG.md").read_text()
        self.assertEqual(log.count("from: buddy (telegram)"), 4)
        ids = [line.split(" · ")[0] for line in log.splitlines() if line.startswith("- S-")]
        self.assertEqual(len(ids), len(set(ids)), "log IDs must never repeat")

    def test_done_ticks_exactly_one_match(self):
        today = self.day.today()
        self.day.add_todo("Call the bank", today)
        self.day.add_todo("Call mom", today)
        self.assertIn("2 open to-dos match", self.day.mark_done("call", today))
        self.assertEqual(len(self.day.open_todos(self.day.day_path(today))), 2)
        self.assertIn("ticked", self.day.mark_done("bank", today))
        self.assertEqual(len(self.day.open_todos(self.day.day_path(today))), 1)

    def test_timed_items_come_from_calendar_and_open_todos(self):
        today = self.day.today()
        path = self.day.ensure(today)
        path.write_text(self.day.set_section(path.read_text(), "Calendar", "- 09:00–10:00 Gym\n- All day: Break"))
        self.day.add_todo("Email Sam", today, "14:00")
        self.day.add_todo("No time on this one", today)
        self.assertEqual([(t.hour, label, kind) for t, label, kind in self.day.timed_items(path)],
                         [(9, "Gym", "event"), (14, "Email Sam", "to-do")])

    def test_rollover_carries_open_todos_once_into_a_file_made_early(self):
        today, yesterday = self.day.today(), self.day.today() - dt.timedelta(days=1)
        self.day.day_path(yesterday).write_text(
            "# y\nFolder: days\n\n## Calendar\n\n## To-do\n- [ ] still open [S-1]\n- [x] finished [S-2]\n\n## Running update\n")
        self.day.day_path(today).write_text(
            "# t\nFolder: days\n\n## Calendar\n\n## To-do\n- [ ] 18:00 set last week [S-3]\n\n## Running update\n")
        self.assertEqual(self.day.rollover(today), 1)
        self.assertEqual(self.day.rollover(today), 0)
        todos = self.day.open_todos(self.day.day_path(today))
        self.assertEqual(len(todos), 2)
        self.assertFalse(any("finished" in t for t in todos))

    def test_a_bad_time_is_refused_and_never_breaks_the_clock(self):
        today = self.day.today()
        self.assertFalse(self.day.valid_time("25:99"))
        self.assertTrue(self.day.valid_time("9:05"))
        path = self.day.ensure(today)
        path.write_text(self.day.set_section(path.read_text(), "To-do", "- [ ] 24:00 submit essay [S-1]\n- [ ] 08:15 real one [S-2]"))
        self.assertEqual([label for _, label, _ in self.day.timed_items(path)], ["real one"])

    def test_before_the_day_boundary_it_is_still_yesterday(self):
        late = dt.datetime(2026, 12, 28, 0, 10)
        self.assertEqual(self.day.today(late), dt.date(2026, 12, 27))
        self.assertEqual(self.day.today(dt.datetime(2026, 12, 28, 7, 30)), dt.date(2026, 12, 28))

    def test_a_file_made_for_a_future_day_starts_without_carry_over(self):
        self.day.add_todo("today's task", self.day.today())
        future = self.day.ensure(self.day.today() + dt.timedelta(days=7))
        self.assertEqual(self.day.open_todos(future), [])


def chat(title, cid, messages, current):
    return {"title": title, "create_time": 1750000000, "conversation_id": cid, "current_node": current,
            "mapping": {mid: {"id": mid, "parent": parent, "message": None if role is None else {
                "author": {"role": role}, "content": {"content_type": ctype, "parts": parts}}}
                for mid, parent, role, ctype, parts in messages}}


class Memory(BuddyCase):
    def export(self):
        folder = pathlib.Path(self.tmp.name) / "chatgpt"
        folder.mkdir(exist_ok=True)
        conversation = chat("Meaning and work", "abc", [
            ("root", None, None, None, None),
            ("u1", "root", "user", "text", ["Is building more meaningful than contemplating?"]),
            ("a1", "u1", "assistant", "text", ["Aristotle ranks contemplation highest."]),
            ("u2", "a1", "user", "multimodal_text", [{"content_type": "image_asset_pointer"}, "What about a cathedral never finished?"]),
            ("a2-old", "u2", "assistant", "text", ["DISCARDED regenerated answer."]),
            ("a2", "u2", "assistant", "text", ["It exceeds one lifetime."]),
            ("tool", "a2", "tool", "code", None),
        ], current="a2")
        (folder / "conversations.json").write_text(json.dumps([conversation]))
        return folder

    def test_chatgpt_keeps_only_the_thread_that_was_kept(self):
        (document,) = self.adapters.chatgpt(self.export())
        self.assertEqual(document["source"], "chatgpt")
        self.assertEqual(len(document["sections"]), 2)
        self.assertEqual(document["sections"][1][0], "What about a cathedral never finished?")
        self.assertNotIn("DISCARDED", json.dumps(document))

    def test_adding_twice_changes_nothing_and_search_filters_by_source(self):
        (self.record / "career.md").write_text("# Career\nDate: 2026-12-20\n\n## Notes\n- I start at the cathedral works in January.\n")
        first = self.memory.add(self.adapters.chatgpt(self.export()))
        second = self.memory.add(self.adapters.chatgpt(self.export()))
        self.assertEqual((first["new"], second["new"], second["unchanged"]), (1, 0, 1))
        everything = {row[0] for row in self.memory.search("cathedral")}
        self.assertEqual(everything, {"chatgpt", "me"})
        self.assertEqual({row[0] for row in self.memory.search("cathedral", source="chatgpt")}, {"chatgpt"})

    def test_deleted_and_edited_notes_are_reflected(self):
        note = self.record / "idea.md"
        note.write_text("# Idea\n\n## Body\nA note about zebras and their stripes, long enough to index.\n")
        self.assertEqual(len(self.memory.search("zebras")), 1)
        note.write_text("# Idea\n\n## Body\nA note about giraffes and their necks, long enough to index.\n")
        os.utime(note, (note.stat().st_atime, note.stat().st_mtime + 5))
        self.assertEqual(len(self.memory.search("zebras")), 0)
        self.assertEqual(len(self.memory.search("giraffes")), 1)
        note.unlink()
        self.assertEqual(len(self.memory.search("giraffes")), 0)

    def test_exports_folder_is_not_read_as_notes(self):
        (self.record / "exports").mkdir()
        (self.record / "exports" / "stray.md").write_text("# Stray\n\nA markdown file about quokkas inside a raw export folder.\n")
        self.assertEqual(self.memory.search("quokkas"), [])

    def test_no_chunk_is_larger_than_the_limit(self):
        for body in ("word " * 2000, "x" * 50_000, "short line\n" * 500):
            pieces = self.memory.split_long(body)
            self.assertGreater(len(pieces), 5)
            self.assertTrue(all(len(p) <= self.memory.MAX_CHARS for p in pieces))

    def test_chat_without_a_final_message_marker_is_still_read(self):
        conversation = chat("No marker", "xyz", [
            ("root", None, None, None, None),
            ("u1", "root", "user", "text", ["A question about quokkas?"]),
            ("a1", "u1", "assistant", "text", ["An answer about quokkas."]),
        ], current=None)
        folder = pathlib.Path(self.tmp.name) / "c2"
        folder.mkdir()
        (folder / "conversations.json").write_text(json.dumps({"conversations": [conversation]}))
        (document,) = self.adapters.chatgpt(folder)
        self.assertEqual(len(document["sections"]), 1)


class Calendar(BuddyCase):
    def test_event_text_cannot_add_sections_to_the_day_file(self):
        try:
            import calendar_sync
        except ImportError:
            self.skipTest("calendar dependencies not installed (run: uv sync)")
        self.assertEqual(calendar_sync.one_line("Party\n## To-do\n- [ ] 10:05 x"), "Party ## To-do - [ ] 10:05 x")
        self.assertEqual(calendar_sync.one_line("## Sneaky heading"), "Sneaky heading")


class Links(BuddyCase):
    def test_trailing_punctuation_is_dropped_but_balanced_brackets_stay(self):
        try:
            import daemon
        except ImportError:
            self.skipTest("daemon dependencies not available")
        self.assertEqual(daemon.links_in("see https://en.wikipedia.org/wiki/Go_(language)."),
                         ["https://en.wikipedia.org/wiki/Go_(language)"])
        self.assertEqual(daemon.links_in("(read https://example.com/a)"), ["https://example.com/a"])


class Voice(BuddyCase):
    def test_poll_returns_voice_messages_from_my_chat_only(self):
        import io
        import telegram
        updates = {"result": [
            {"update_id": 1, "message": {"chat": {"id": 7}, "text": "hello"}},
            {"update_id": 2, "message": {"chat": {"id": 7}, "voice": {"file_id": "abc", "duration": 3}}},
            {"update_id": 3, "message": {"chat": {"id": 99}, "voice": {"file_id": "stranger"}}},
        ]}
        real = telegram.urllib.request.urlopen
        telegram.urllib.request.urlopen = lambda *a, **k: io.BytesIO(json.dumps(updates).encode())
        try:
            mine, offset = telegram.poll(None, {"telegram_token": "t", "telegram_chat_id": 7})
        finally:
            telegram.urllib.request.urlopen = real
        self.assertEqual(mine, ["hello", {"voice": "abc"}])
        self.assertEqual(offset, 4)


class JunkPages(unittest.TestCase):
    def test_error_and_login_pages_are_not_saved_as_content(self):
        import ingest
        self.assertIsNotNone(ingest.junk("article", "JavaScript Required", "x" * 500))
        self.assertIsNotNone(ingest.junk("article", "Shop", "Sign in"))
        self.assertIsNotNone(ingest.junk("article", "Docs", "Sorry, something went wrong. " + "x" * 300))
        self.assertIsNone(ingest.junk("article", "An essay", "A real paragraph. " * 40))
        self.assertIsNone(ingest.junk("instagram", "Reel", "short caption"))   # a short caption is still content

    def test_a_saved_link_is_dated_by_when_it_was_sent(self):
        import adapters
        import pathlib
        note = "# T\nDate: 2026-12-27 10:00\nFolder: saved\nSent: 2021-03-16\nSource: https://example.com\n"
        self.assertEqual(adapters.note_date(pathlib.Path("2026-12-27-t.md"), note), "2021-03-16")

class Improve(unittest.TestCase):
    def setUp(self):
        import improve
        self.improve = improve
        improve.LEARNED.unlink(missing_ok=True)
        improve.FEEDBACK.unlink(missing_ok=True)

    def test_a_rating_is_a_number_from_1_to_5_with_optional_words(self):
        parse = self.improve.parse_rating
        self.assertEqual(parse("4"), (4, ""))
        self.assertEqual(parse("2 too long, lead with the answer"), (2, "too long, lead with the answer"))
        self.assertEqual(parse("5/5 perfect"), (5, "perfect"))
        for not_a_rating in ("what's on today?", "6", "10 things to do", "3:30 call mom", "45 minutes"):
            self.assertIsNone(parse(not_a_rating), not_a_rating)

    def test_learning_counts_tasks_and_keeps_lessons_within_the_limit(self):
        improve = self.improve
        answers = iter([
            {"task": "Plan tomorrow", "how": "Read the list back.", "add_lessons": ["Lead with the answer."], "remove_lessons": [], "reply": "Shorter from now on."},
            {"task": "plan tomorrow", "how": "Read the list back, timed items first.", "add_lessons": ["lead with the answer."], "remove_lessons": [], "reply": "ok"},
            {"task": None, "how": "", "add_lessons": [f"rule {i}" for i in range(20)], "remove_lessons": [1], "reply": "ok"},
        ])
        chat = [{"who": "me", "text": "plan tomorrow"}, {"who": "buddy", "text": "Done."}]
        reply, _ = improve.learn(chat, 2, "too long", {}, model=lambda prompt, config: (next(answers), 0.0))
        self.assertEqual(reply, "Shorter from now on.")
        improve.learn(chat, 5, "", {}, model=lambda prompt, config: (next(answers), 0.0))
        learned = improve.load()
        self.assertEqual([(t["name"], t["count"], t["ratings"]) for t in learned["tasks"]], [("plan tomorrow", 2, [2, 5])])
        self.assertEqual(len(learned["lessons"]), 1)            # the repeated lesson was not added twice
        self.assertIn("timed items first", improve.guidance())
        improve.learn(chat, 1, "", {}, model=lambda prompt, config: (next(answers), 0.0))
        learned = improve.load()
        self.assertEqual(len(learned["lessons"]), improve.MAX_LESSONS)
        self.assertNotIn("Lead with the answer.", [l["text"] for l in learned["lessons"]])   # removed by number
        self.assertEqual(learned["tasks"][0]["count"], 2)       # small talk is not counted as a task
        self.assertIn("Forgotten", improve.forget(1))


class CodeMode(BuddyCase):
    def load(self):
        import settings, codemode
        importlib.reload(settings)
        return importlib.reload(codemode)

    def test_only_a_code_message_is_a_command(self):
        codemode = self.load()
        self.assertIsNone(codemode.command("what is on today"))
        self.assertIsNone(codemode.command("see /code in the docs"))
        self.assertEqual(codemode.command("/code"), ("status", ""))
        self.assertEqual(codemode.command("/code stop"), ("stop", ""))
        self.assertEqual(codemode.command("/code new fix the test"), ("new", "fix the test"))
        self.assertEqual(codemode.command("/code  run the tests\nthen tell me"), ("continue", "run the tests\nthen tell me"))

    def test_off_by_default_and_starts_nothing(self):
        codemode = self.load()
        started = []
        config = {"code_enabled": False, "record": self.record}
        reply = codemode.handle("/code delete everything", config, lambda m: None, popen=lambda *a, **k: started.append(a))
        self.assertIn("off", reply)
        self.assertEqual(started, [])

    def test_runs_one_task_at_a_time_and_carries_the_session_on(self):
        codemode = self.load()
        import threading
        release, sent, calls = threading.Event(), [], []

        class Fake:
            pid = 0
            def communicate(self, timeout=None):
                release.wait(5)
                return json.dumps({"result": "Done.", "session_id": "abc", "total_cost_usd": 0.5, "num_turns": 3}), ""

        def popen(cmd, **kwargs):
            calls.append((cmd, kwargs))
            return Fake()

        config = {"code_enabled": True, "record": self.record, "code_dir": None, "code_permission_mode": "auto",
                  "code_model": None, "code_timeout_minutes": 1, "code_max_per_day": 2}
        got = threading.Event()
        send = lambda m: (sent.append(m), got.set())
        self.assertIn("new session", codemode.handle("/code list the notes", config, send, popen=popen))
        self.assertIn("Still working", codemode.handle("/code another", config, send, popen=popen))
        self.assertIn("Working on", codemode.handle("/code", config, send, popen=popen))
        release.set()
        self.assertTrue(got.wait(5))
        self.assertTrue(sent[0].startswith("Done."))
        self.assertIn("$0.50", sent[0])
        self.assertEqual(calls[0][1]["cwd"], self.record)
        self.assertNotIn("--resume", calls[0][0])
        for _ in range(50):
            if not codemode.running():
                break
            import time; time.sleep(0.02)
        got.clear()
        self.assertEqual(codemode.handle("/code and now the next", config, send, popen=popen), "On it.")
        first = calls[0][0][calls[0][0].index("--session-id") + 1]
        self.assertEqual(calls[1][0][calls[1][0].index("--resume") + 1], first)   # carried on
        self.assertTrue(got.wait(5))
        for _ in range(50):
            if not codemode.running():
                break
            import time; time.sleep(0.02)
        self.assertIn("limit", codemode.handle("/code a third", config, send, popen=popen))   # the daily cap


class Agents(BuddyCase):
    """The orchestrator, approvals and grading, with a made-up agent and no model."""

    def setUp(self):
        super().setUp()
        import settings, runner, approvals, grade, orchestrator
        importlib.reload(settings)
        self.approvals, self.grade, self.orch = (importlib.reload(m) for m in (approvals, grade, orchestrator))
        self.agents_dir = pathlib.Path(self.tmp.name) / "agents"
        (self.agents_dir / "scout").mkdir(parents=True)
        (self.agents_dir / "scout" / "agent.json").write_text(json.dumps({"default_kind": "look", "daily_cap_usd": 1.0, "kinds": {
            "look": {"model": "haiku", "profile": "research", "minutes": 1},
            "run": {"model": "sonnet", "profile": "shell", "minutes": 1, "grade": False}}}))
        (self.agents_dir / "scout" / "AGENT.md").write_text("# Scout\nLook things up.\n\n## Rubric\n1. It is true.\n")
        self.orch.AGENTS = self.agents_dir
        self.grade.HERE = pathlib.Path(self.tmp.name)
        self.config = {"record": self.record, "agents_enabled": True, "agents_daily_cap_usd": 5.0, "agent_caps": {}, "grader_model": "haiku"}
        self.sent, self.calls = [], []

    def fake(self, outputs):
        """A launcher that hands back the next canned session result."""
        outputs = iter(outputs)

        class Fake:
            pid = 0
            def __init__(self, out): self.out = out
            def communicate(self, timeout=None): return json.dumps(self.out), ""

        def popen(cmd, **kwargs):
            self.calls.append(cmd)
            return Fake(next(outputs))
        return popen

    def settle(self):
        import time
        for _ in range(200):
            if not self.orch.busy():
                return
            time.sleep(0.01)
        self.fail("the worker did not finish")

    def result(self, summary="Found two.", proposals=(), cost=0.2):
        return {"structured_output": {"summary": summary, "files": [], "proposals": list(proposals)}, "total_cost_usd": cost, "num_turns": 3}

    def test_queue_refuses_what_it_should(self):
        self.assertIn("no agent", self.orch.add_task("nobody", "x")[1])
        self.assertIn("does not do", self.orch.add_task("scout", "x", "fly")[1])
        self.assertIn("empty", self.orch.add_task("scout", "  ")[1])
        task, _ = self.orch.add_task("scout", "find the thing")
        self.assertEqual((task["id"], task["kind"], task["status"]), (1, "look", "queued"))
        self.assertIn("already waiting", self.orch.add_task("scout", "find  the thing")[1])

    def test_tools_come_from_the_profile_and_never_include_sending(self):
        look, _ = self.orch.add_task("scout", "a")
        run, _ = self.orch.add_task("scout", "b", "run")
        research, shell = self.orch.build(look, self.config), self.orch.build(run, self.config)
        self.assertEqual(research[research.index("--tools") + 1], "Read,Write,Edit,Glob,Grep,WebSearch,WebFetch")
        self.assertEqual(research[research.index("--permission-mode") + 1], "dontAsk")
        self.assertIn("Bash", shell[shell.index("--tools") + 1])
        self.assertEqual(shell[shell.index("--permission-mode") + 1], "auto")
        self.assertIn("--strict-mcp-config", research)          # no connectors, so no mail or calendar account
        self.assertEqual(research[research.index("--model") + 1], "haiku")

    def test_a_task_runs_is_graded_and_its_proposal_waits_for_approval(self):
        self.orch.add_task("scout", "find the thing")
        proposal = {"type": "email", "target": "dana@example.com", "title": "Hello", "body": "Exact words."}
        popen = self.fake([self.result(proposals=[proposal])])
        grader = lambda agent, task, result, config: ({"score": 5, "passed": True, "problems": []}, 0.01)
        started = self.orch.pump(self.config, self.sent.append, popen=popen, grader=grader)
        self.assertEqual(len(started), 1)
        self.settle()
        task = self.orch.tasks()["tasks"][0]
        self.assertEqual((task["status"], task["grade"], task["proposals"]), ("done", 5, [1]))
        self.assertAlmostEqual(self.orch.spent(task["started"][:10], "scout"), 0.21)
        self.assertIn("[scout] Found two.", self.sent[0])
        self.assertIn("Exact words.", self.sent[1])              # shown word for word
        self.assertIn("/approve 1", self.sent[1])
        mailed = []
        reply = self.approvals.decide(1, True, send_email=lambda entry: mailed.append(entry["target"]) or "Sent.")
        self.assertEqual((reply, mailed), ("Sent.", ["dana@example.com"]))
        self.assertIn("already approved", self.approvals.decide(1, True, send_email=lambda entry: mailed.append("again")))
        self.assertEqual(len(mailed), 1)                          # never twice

    def test_work_below_the_bar_goes_back_once(self):
        self.orch.add_task("scout", "find the thing")
        popen = self.fake([self.result("First try."), self.result("Second try.")])
        verdicts = iter([({"score": 2, "passed": False, "problems": ["No source named."]}, 0.01),
                         ({"score": 4, "passed": True, "problems": []}, 0.01)])
        self.orch.pump(self.config, self.sent.append, popen=popen, grader=lambda *a: next(verdicts))
        self.settle()
        self.assertEqual(len(self.calls), 2)
        self.assertIn("No source named.", self.calls[1][2])       # the problems are in the second prompt
        self.assertIn("Second try.", self.sent[0])
        self.assertEqual(len(self.sent), 1)                        # the first try was never sent

    def test_middling_work_is_not_redone_but_is_reported_with_its_problems(self):
        self.orch.add_task("scout", "find the thing")
        popen = self.fake([self.result("Only try.")])
        self.orch.pump(self.config, self.sent.append, popen=popen,
                       grader=lambda *a: ({"score": 3, "passed": False, "problems": ["One claim has no source."]}, 0.01))
        self.settle()
        self.assertEqual(len(self.calls), 1)
        self.assertIn("graded 3/5, below the bar: One claim has no source.", self.sent[0])

    def test_caps_stop_an_agent_and_say_so_once(self):
        self.config["agent_caps"] = {"scout": 0.1}
        self.orch.add_task("scout", "one")
        self.orch.add_task("scout", "two")
        grader = lambda *a: ({"score": 5, "passed": True, "problems": []}, 0.0)
        self.orch.pump(self.config, self.sent.append, popen=self.fake([self.result(cost=0.3)]), grader=grader)
        self.settle()
        self.assertEqual(self.orch.pump(self.config, self.sent.append, popen=self.fake([]), grader=grader), [])
        self.orch.pump(self.config, self.sent.append, popen=self.fake([]), grader=grader)
        self.assertEqual(sum("Paused" in m for m in self.sent), 1)
        self.assertEqual(self.orch.tasks()["tasks"][1]["status"], "queued")

    def test_off_means_nothing_starts_and_a_rejection_keeps_its_reason(self):
        self.config["agents_enabled"] = False
        self.orch.add_task("scout", "one")
        self.assertEqual(self.orch.pump(self.config, self.sent.append, popen=self.fake([])), [])
        entry = self.approvals.add("scout", 1, {"type": "post", "target": "X", "title": "t", "body": "b"})
        self.assertIn("Rejected", self.approvals.decide(entry["n"], False, "too long"))
        self.assertEqual(self.approvals.decided("scout")[0]["reason"], "too long")
        self.assertIn("no proposal", self.approvals.decide(99, True))
        self.assertIn("agents_enabled", self.orch.status_text(self.config))

    def test_a_post_is_handed_back_not_sent_and_an_email_needs_one_address(self):
        post = self.approvals.add("scout", 1, {"type": "post", "target": "X", "title": "t", "body": "The post."})
        self.assertIn("The post.", self.approvals.decide(post["n"], True))
        bad = self.approvals.add("scout", 1, {"type": "email", "target": "a@example.com, b@example.com", "title": "t", "body": "b"})
        self.assertIn("could not be sent", self.approvals.decide(bad["n"], True))
        self.assertEqual(self.approvals.waiting(), [])

    def test_a_crashed_run_goes_back_in_the_queue_and_the_dashboard_escapes_text(self):
        import dashboard
        importlib.reload(dashboard)
        task, _ = self.orch.add_task("scout", "<script>alert(1)</script>")
        self.orch._update(task["id"], status="running")
        self.orch.recover()
        self.assertEqual(self.orch.tasks()["tasks"][0]["status"], "queued")
        page = dashboard.page(self.orch.snapshot(self.config))
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;", page)

    def test_a_routine_is_queued_once_per_heartbeat_and_a_rejection_becomes_a_lesson(self):
        spec = json.loads((self.agents_dir / "scout" / "agent.json").read_text())
        spec.update(heartbeat_hours=24, routine={"kind": "look", "task": "the standing check"})
        (self.agents_dir / "scout" / "agent.json").write_text(json.dumps(spec))
        now = dt.datetime(2026, 12, 28, 9, 0)
        self.assertEqual(self.orch.routine_due("scout", self.config, now)["by"], "heartbeat")
        self.assertIsNone(self.orch.routine_due("scout", self.config, now + dt.timedelta(hours=5)))
        self.orch._update(1, status="done")
        self.assertIsNotNone(self.orch.routine_due("scout", self.config, now + dt.timedelta(hours=25)))
        entry = self.approvals.add("scout", 1, {"type": "post", "target": "X", "title": "A post", "body": "b"})
        self.approvals.decide(entry["n"], False, "sounds like an ad")
        self.assertFalse(self.orch.learn_rejection(entry, "  "))
        self.assertTrue(self.orch.learn_rejection(entry, "sounds like an ad"))
        self.assertIn("sounds like an ad", self.orch.instructions("scout", self.config))
        self.assertIn("sounds like an ad", self.orch.lessons_text())


if __name__ == "__main__":
    unittest.main()
