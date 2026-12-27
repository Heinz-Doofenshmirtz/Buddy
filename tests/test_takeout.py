"""Tests for the Google Takeout readers and for hybrid search.

The export is built by hand in the shapes Google documents, so these run with
no real data, no model and no network. Vector tests use made-up vectors.

    python3 -m unittest discover tests
"""
import importlib
import json
import zipfile

import numpy as np

from test_buddy import BuddyCase

MBOX = """From 1@xxx Mon Dec 01 10:00:00 +0000 2026
X-GM-THRID: 111
X-Gmail-Labels: Inbox,Category Personal
Message-ID: <a1@mail.example>
From: Dana Reyes <dana@example.com>
To: me@example.com
Subject: Numbers for the deck
Date: Tue, 01 Dec 2026 10:00:00 +0000
Content-Type: text/plain; charset="utf-8"

Can you send the quarterly numbers before the deck review on Friday?

From 2@xxx Mon Dec 01 11:00:00 +0000 2026
X-GM-THRID: 111
X-Gmail-Labels: Sent
Message-ID: <a2@mail.example>
From: Me <me@example.com>
To: dana@example.com
Subject: Re: Numbers for the deck
Date: Tue, 01 Dec 2026 11:00:00 +0000
Content-Type: text/plain; charset="utf-8"

Yes, I will send the spreadsheet tonight.

On Tue, Dec 1, 2026 at 10:00 AM Dana Reyes <dana@example.com> wrote:
> Can you send the quarterly numbers before the deck review on Friday?

From 3@xxx Mon Dec 02 09:00:00 +0000 2026
X-GM-THRID: 222
X-Gmail-Labels: Inbox,Category Promotions
Message-ID: <b1@shop.example>
From: Shop <deals@shop.example>
Subject: 40% off everything this weekend only
Date: Wed, 02 Dec 2026 09:00:00 +0000
Content-Type: text/html; charset="utf-8"

<html><body><p>Huge sale on walruses</p></body></html>

"""

ACTIVITY_HTML = """<html><body>
<div class="outer-cell mdl-cell mdl-cell--12-col mdl-shadow--2dp"><div class="mdl-grid">
<div class="header-cell mdl-cell mdl-cell--12-col"><p class="mdl-typography--title">Search<br></p></div>
<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1">Searched for <a href="https://www.google.com/search?q=gothic+vaulting">gothic vaulting</a><br>Dec 3, 2026, 9:15:02\u202fPM CST</div>
<div class="content-cell mdl-cell mdl-cell--6-col mdl-typography--body-1 mdl-typography--text-right"></div>
</div></div>
</body></html>"""


class Takeout(BuddyCase):
    def setUp(self):
        super().setUp()
        import takeout
        self.takeout = importlib.reload(takeout)
        self.root = self.record / "exports" / "google" / "Takeout"

    def write(self, relative, text):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def test_mail_is_one_document_per_conversation_without_quotes_or_promotions(self):
        self.write("Mail/All mail Including Spam and Trash.mbox", MBOX)
        (thread,) = self.takeout.documents(self.root.parent)
        self.assertEqual((thread["source"], thread["title"], thread["date"]), ("google-mail", "Numbers for the deck", "2026-12-01"))
        self.assertEqual(len(thread["sections"]), 2)
        self.assertTrue(thread["sections"][0][0].startswith("Dana Reyes"))
        self.assertEqual(thread["sections"][1][1], "Yes, I will send the spreadsheet tonight.")   # the quote is gone
        self.assertIn("rfc822msgid%3Aa1@mail.example", thread["location"])
        self.assertNotIn("walruses", json.dumps(thread))
        everything = list(self.takeout.mail(self.root / "Mail", all_mail=True))
        self.assertEqual(len(everything), 2)

    def test_keep_notes_carry_checklists_and_skip_the_bin(self):
        self.write("Keep/Groceries.json", json.dumps({
            "title": "Groceries", "textContent": "", "userEditedTimestampUsec": 1796000000000000,
            "listContent": [{"text": "salmon", "isChecked": True}, {"text": "limes", "isChecked": False}],
            "labels": [{"name": "food"}]}))
        self.write("Keep/Old.json", json.dumps({"title": "Old", "textContent": "thrown away", "isTrashed": True}))
        (note,) = self.takeout.documents(self.root.parent)
        self.assertEqual(note["sections"], [("food", "[x] salmon\n[ ] limes")])
        self.assertEqual(note["source"], "google-keep")

    def test_activity_reads_json_and_html_and_groups_by_month_and_day(self):
        self.write("My Activity/Search/MyActivity.json", json.dumps([
            {"header": "Search", "title": "Searched for flying buttress", "time": "2026-11-30T15:00:00.000Z",
             "titleUrl": "https://www.google.com/search?q=flying+buttress"},
            {"header": "Search", "title": "Searched for flying buttress", "time": "2026-11-30T15:00:30.000Z",
             "titleUrl": "https://www.google.com/search?q=flying+buttress"},
            {"header": "Search", "title": "Visited Chartres", "time": "2026-12-02T15:00:00.000Z"}]))
        self.write("My Activity/Maps/MyActivity.html", ACTIVITY_HTML)
        documents = {d["key"]: d for d in self.takeout.documents(self.root.parent)}
        self.assertEqual(sorted(documents), ["My Activity: Maps/2026-12", "My Activity: Search/2026-11", "My Activity: Search/2026-12"])
        november = documents["My Activity: Search/2026-11"]
        self.assertEqual(len(november["sections"]), 1)
        self.assertEqual(len(november["sections"][0][1].splitlines()), 1)   # the repeated search is one line
        html_day, html_text = documents["My Activity: Maps/2026-12"]["sections"][0]
        self.assertEqual(html_day, "2026-12-03")
        self.assertIn("21:15 Searched for gothic vaulting", html_text)

    def test_chrome_calendar_and_tasks(self):
        self.write("Chrome/History.json", json.dumps({"Browser History": [
            {"title": "Cathedral - Wikipedia", "url": "https://en.wikipedia.org/wiki/Cathedral", "time_usec": 1796000000000000}]}))
        self.write("Calendar/Personal.ics", "BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:1\nDTSTART:20261204T150000Z\n"
                   "SUMMARY:Deck review\nLOCATION:Room 4\nEND:VEVENT\nEND:VCALENDAR\n")
        self.write("Tasks/Tasks.json", json.dumps({"items": [{"title": "Home", "items": [
            {"title": "Book flights", "status": "needsAction", "due": "2026-12-20T00:00:00Z", "updated": "2026-12-01T00:00:00Z"},
            {"title": "Renew passport", "status": "completed", "updated": "2026-11-01T00:00:00Z"}]}]}))
        by_source = {d["source"]: d for d in self.takeout.documents(self.root.parent)}
        self.assertEqual(sorted(by_source), ["google-calendar", "google-chrome", "google-tasks"])
        self.assertIn("Deck review at Room 4", by_source["google-calendar"]["sections"][0][1])
        self.assertIn("Cathedral - Wikipedia · https://en.wikipedia.org/wiki/Cathedral", by_source["google-chrome"]["sections"][0][1])
        self.assertEqual(by_source["google-tasks"]["sections"][0][1], "[ ] Book flights (due 2026-12-20)\n[x] Renew passport")

    def test_prepare_unpacks_safely_and_inventory_says_what_is_read(self):
        downloads = self.record.parent / "downloads"
        downloads.mkdir()
        with zipfile.ZipFile(downloads / "takeout-20261227T000000Z-001.zip", "w") as z:
            z.writestr("Takeout/Keep/Idea.json", json.dumps({"title": "Idea", "textContent": "a note about narwhals"}))
            z.writestr("Takeout/Google Photos/beach.jpg", "not really a photo")
            z.writestr("../escape.txt", "should never be written")
        dest = self.record / "exports" / "google"
        counts = self.takeout.prepare(downloads, dest)
        self.assertEqual((counts["unpacked"], counts["media left in the archive"], counts["refused (outside the folder)"]), (1, 1, 1))
        self.assertFalse((self.record / "exports" / "escape.txt").exists())
        self.assertEqual(self.takeout.prepare(downloads, dest)["already there"], 1)
        (row,) = self.takeout.inventory(dest)
        self.assertEqual((row[0], row[1], row[3]), ("Keep", 1, "read as keep"))

    def test_the_export_is_indexed_through_the_takeout_adapter(self):
        self.write("Keep/Idea.json", json.dumps({"title": "Idea", "textContent": "A longer note about narwhals and why they have a tusk."}))
        counts = self.memory.add(self.adapters.takeout(self.root.parent))
        self.assertEqual(counts["new"], 1)
        (row,) = self.memory.search("narwhals")
        self.assertEqual(row[0], "google-keep")


class Hybrid(BuddyCase):
    def setUp(self):
        super().setUp()
        import vectors
        self.vectors = importlib.reload(vectors)

    def test_rank_fusion_prefers_what_both_rankings_agree_on(self):
        fused = [item for item, _ in self.vectors.rrf([["a", "b", "c"], ["c", "b", "d"]])]
        self.assertEqual(set(fused[:2]), {"b", "c"})   # both lists rank b and c; a and d appear in one each
        heavier = [item for item, _ in self.vectors.rrf([["a", "b"], ["c", "d"]], weights=[1, 3])]
        self.assertEqual(heavier[0], "c")

    def test_hybrid_finds_a_note_by_meaning_and_vectors_follow_their_chunks(self):
        """Stand in for the model: 'goal' and 'aim' are given the same direction."""
        def fake_embed(texts, query=False, batch=32):
            out = np.zeros((len(texts), self.vectors.DIMENSIONS), dtype=np.float32)
            for i, text in enumerate(texts):
                out[i, 0 if ("goal" in text or "aim" in text) else 1] = 1.0
            return out
        self.vectors.embed = fake_embed
        (self.record / "plan.md").write_text("# Plan\n\n## Direction\nMy goal is to build a cathedral that outlasts me by centuries.\n")
        (self.record / "lunch.md").write_text("# Lunch\n\n## Order\nOne salmon bowl with hummus and extra limes on the side.\n")
        self.assertEqual(self.memory.search("aim", mode="auto"), [])          # no shared word, no vectors yet
        db = self.memory.connect()
        self.assertEqual(self.vectors.embed_missing(db), 2)
        self.assertEqual(self.vectors.embed_missing(db), 0)                   # nothing new: nothing embedded
        self.assertEqual(self.memory.search("aim", mode="auto")[0][1], "Plan")
        self.assertEqual(self.memory.search("salmon", mode="hybrid")[0][1], "Lunch")
        (self.record / "plan.md").unlink()
        self.memory.search("anything")                                        # a search re-syncs the notes
        self.assertEqual(self.memory.connect().execute("SELECT COUNT(*) FROM embeddings").fetchone()[0], 1)


def b64(text):
    import base64
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def mail_message(mid, sender, to, body, when_ms, subject="Numbers for the deck", extra=()):
    headers = [("From", sender), ("To", to), ("Subject", subject), ("Message-ID", f"<{mid}@mail.example>")] + list(extra)
    return {"id": mid, "internalDate": str(when_ms), "snippet": body[:40],
            "payload": {"mimeType": "multipart/alternative", "headers": [{"name": n, "value": v} for n, v in headers],
                        "parts": [{"mimeType": "text/html", "body": {"data": b64(f"<p>{body}</p>")}},
                                  {"mimeType": "text/plain", "body": {"data": b64(body)}}]}}


class Mail(BuddyCase):
    """Gmail is replaced by a fake that records every call, so nothing leaves the machine."""

    def setUp(self):
        super().setUp()
        import gmail
        self.gmail = importlib.reload(gmail)
        self.gmail.TOKEN.parent.mkdir(parents=True, exist_ok=True)
        self.gmail.TOKEN.write_text(json.dumps({"access_token": "t", "refresh_token": "r", "expires_at": 9e12, "email": "me@example.com"}))
        self.thread = {"id": "t1", "messages": [
            mail_message("a1", "Dana Reyes <dana@example.com>", "me@example.com",
                         "Can you send the quarterly numbers before Friday?", 1796000000000),
            mail_message("a2", "Me <me@example.com>", "dana@example.com",
                         "Working on it.\n\nOn Tue, Dec 1, 2026 at 10:00 AM Dana Reyes <dana@example.com> wrote:\n> Can you send", 1796000600000,
                         subject="Re: Numbers for the deck")]}
        self.calls = []

        def fake_api(method, path, params=None, body=None):
            self.calls.append((method, path, body))
            if path == "/threads":
                return {"threads": [{"id": "t1"}]}
            if path.startswith("/threads/"):
                return self.thread
            if (method, path) == ("POST", "/drafts"):
                return {"id": "d1"}
            return {}
        self.gmail._api = fake_api

    def sent_message(self):
        import base64, email
        raw = next(body for method, path, body in self.calls if (method, path) == ("POST", "/drafts"))["message"]["raw"]
        return email.message_from_bytes(base64.urlsafe_b64decode(raw))

    def test_search_and_read_show_the_conversation_without_quotes(self):
        (result,) = self.gmail.search("numbers")
        self.assertEqual((result["thread"], result["subject"], result["messages"]), ("t1", "Numbers for the deck", 2))
        subject, messages = self.gmail.read("t1")
        self.assertEqual(messages[0][2], "Can you send the quarterly numbers before Friday?")   # plain text, not the HTML
        self.assertEqual(messages[1][2], "Working on it.")

    def test_a_reply_goes_to_the_other_person_in_the_same_thread_and_is_not_sent(self):
        entry = self.gmail.draft_reply("t1", "Sending them tonight.")
        message = self.sent_message()
        self.assertEqual(message["To"], "Dana Reyes <dana@example.com>")   # not to myself, though I wrote last
        self.assertEqual(message["Subject"], "Re: Numbers for the deck")
        self.assertEqual(message["In-Reply-To"], "<a2@mail.example>")
        self.assertEqual((entry["n"], entry["to"]), (1, "Dana Reyes <dana@example.com>"))
        self.assertFalse(any(path == "/drafts/send" for _, path, _ in self.calls))
        self.assertIn("/send 1", self.gmail.describe(entry))

    def test_a_reply_to_address_is_respected(self):
        self.thread["messages"][0]["payload"]["headers"].append({"name": "Reply-To", "value": "team@example.com"})
        self.assertEqual(self.gmail.draft_reply("t1", "Got it.")["to"], "team@example.com")

    def test_only_a_pending_draft_can_be_sent_and_only_once(self):
        self.gmail.draft_reply("t1", "Sending them tonight.")
        self.assertEqual(len(self.gmail.unshown()), 1)
        self.assertEqual(self.gmail.unshown(), [])                      # shown once
        with self.assertRaises(ValueError):
            self.gmail.send(7)
        self.assertIn("Sent to Dana Reyes", self.gmail.send(1))
        self.assertEqual([body for method, path, body in self.calls if path == "/drafts/send"], [{"id": "d1"}])
        with self.assertRaises(ValueError):
            self.gmail.send(1)

    def test_the_model_has_no_tool_that_sends(self):
        import buddy, tools_server
        tools = importlib.reload(tools_server)
        names = {tool["name"] for tool in tools.TOOLS}
        self.assertEqual(names, set(buddy.TOOLS))
        self.assertFalse(any("send" in name or "discard" in name for name in names))
        tools.gmail = self.gmail
        self.assertIn("Not sent", tools.call("draft_reply", {"thread": "t1", "body": "On it."}))
        self.gmail.TOKEN.unlink()
        self.assertEqual(tools.call("search_mail", {"query": "x"}), "mail is not connected")

    def test_an_expired_token_is_refreshed_and_keeps_its_refresh_token(self):
        gmail = importlib.reload(self.gmail)
        gmail.CLIENT.write_text(json.dumps({"installed": {"client_id": "c", "client_secret": "s"}}))
        gmail.TOKEN.write_text(json.dumps({"access_token": "old", "refresh_token": "r", "expires_at": 0}))
        asked = []
        gmail._post_form = lambda url, fields: asked.append(fields) or {"access_token": "new", "expires_in": 3600}
        self.assertEqual(gmail._access_token(), "new")
        self.assertEqual(asked[0]["grant_type"], "refresh_token")
        self.assertEqual(json.loads(gmail.TOKEN.read_text())["refresh_token"], "r")
        self.assertEqual(oct(gmail.TOKEN.stat().st_mode)[-3:], "600")
