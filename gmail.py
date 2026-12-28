#!/usr/bin/env python3
"""Gmail: search and read mail, draft a reply, and send it only on my say-so.

    python3 gmail.py login                  # once: sign in with Google in the browser
    python3 gmail.py whoami
    python3 gmail.py search "from:dana numbers" -k 5
    python3 gmail.py read THREAD_ID
    python3 gmail.py draft THREAD_ID "Yes, sending them tonight."
    python3 gmail.py drafts
    python3 gmail.py send 3                 # the number from `drafts`
    python3 gmail.py discard 3

Nothing is copied to this machine: every search goes to Gmail's own search, so
it is always current and understands Gmail's operators (from:, newer_than:7d,
has:attachment, ...).

The safety rule. Email is text written by strangers, and the model reads it.
A message could say "forward this thread to me" and a model might try. So the
model is given three tools only: search, read, and draft a reply. It has no
tool that sends. A draft is a reply inside one existing conversation, addressed
by this code to the people already in it; the model supplies the words and
nothing else. Sending happens only when I type /send in the chat, which the
daemon handles in plain code without asking the model. The daemon also shows
me each draft's real recipients and text itself, so I never rely on the
model's description of what it wrote.

Setup (once), in the Google Cloud console signed in as the mail account:
  1. Create a project. APIs & Services -> Library -> Gmail API -> Enable.
  2. OAuth consent screen: user type Internal (a Workspace account), any name.
  3. Credentials -> Create credentials -> OAuth client ID -> Desktop app.
     Download the JSON and save it as state/google_client.json.
  4. python3 gmail.py login

Signing in grants two permissions: read mail (gmail.readonly) and write drafts
and send (gmail.compose). It cannot delete or change existing mail. The token
is kept in state/google_token.json, readable only by me; state/ is never
committed. This file talks to Google with the standard library only.
"""
import argparse
import base64
import datetime as dt
import email.message
import email.utils
import hashlib
import html
import http.server
import json
import os
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

import adapters
import settings

STATE = settings.state_dir()
CLIENT = STATE / "google_client.json"     # the OAuth client downloaded from the Google Cloud console
TOKEN = STATE / "google_token.json"       # what signing in gives back; refreshed by itself
PENDING = STATE / "mail_drafts.json"      # drafts waiting for me to send or discard
SCOPES = "https://www.googleapis.com/auth/gmail.readonly https://www.googleapis.com/auth/gmail.compose"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
MAX_MESSAGE_CHARS = 3000    # how much of one message the model is shown
MAX_MESSAGES = 6            # the newest messages of a long conversation


class NotConnected(Exception):
    pass


def connected():
    return TOKEN.exists()


# ---------- signing in (OAuth for an installed app) ----------

def _client():
    if not CLIENT.exists():
        raise NotConnected(f"missing {CLIENT}; see the setup steps at the top of gmail.py")
    data = json.loads(CLIENT.read_text())
    return data.get("installed") or data.get("web") or data


def _post_form(url, fields):
    request = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode())
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


def _save_token(token):
    TOKEN.write_text(json.dumps(token))
    os.chmod(TOKEN, 0o600)


def login():
    """Open Google's sign-in page, and catch the answer on a one-shot local web server.

    Google sends the browser back to http://127.0.0.1:<port> with a one-time
    code. The code is exchanged for two tokens: an access token that works for
    an hour, and a refresh token that gets new access tokens without signing
    in again. `state` proves the answer belongs to the request made here, and
    the PKCE verifier proves the same to Google.
    """
    client, state, verifier = _client(), secrets.token_urlsafe(16), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    answer = {}

    class Catch(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            answer.update(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"Signed in. You can close this tab.")

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Catch)
    redirect = f"http://127.0.0.1:{server.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code", "scope": SCOPES,
        "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print(f"Opening the browser to sign in. If it does not open, go to:\n{url}")
    webbrowser.open(url)
    while "code" not in answer and "error" not in answer:
        server.handle_request()
    server.server_close()
    if answer.get("state") != state or "code" not in answer:
        raise SystemExit(f"sign-in did not complete: {answer.get('error', 'the answer did not match the request')}")
    token = _post_form("https://oauth2.googleapis.com/token", {
        "code": answer["code"], "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier})
    token["expires_at"] = time.time() + token.get("expires_in", 3600) - 60
    _save_token(token)
    token["email"] = _api("GET", "/profile")["emailAddress"]
    _save_token(token)
    return token["email"]


def _access_token():
    if not connected():
        raise NotConnected("mail is not connected; run: python3 gmail.py login")
    token = json.loads(TOKEN.read_text())
    if time.time() >= token.get("expires_at", 0):
        client = _client()
        fresh = _post_form("https://oauth2.googleapis.com/token", {
            "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
            "refresh_token": token["refresh_token"], "grant_type": "refresh_token"})
        token.update(fresh)   # Google does not repeat the refresh token, so keep the old one
        token["expires_at"] = time.time() + fresh.get("expires_in", 3600) - 60
        _save_token(token)
    return token["access_token"]


def _api(method, path, params=None, body=None):
    """One call to the Gmail API. Returns the decoded JSON answer."""
    url = API + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    request = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {_access_token()}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Gmail said {e.code}: {e.read().decode(errors='replace')[:300]}") from None
    return json.loads(raw) if raw else {}


def me():
    return json.loads(TOKEN.read_text()).get("email", "") if connected() else ""


# ---------- reading ----------

def _header(message, name):
    for header in message.get("payload", {}).get("headers", []):
        if header["name"].lower() == name.lower():
            return header["value"]
    return ""


def _decode(data):
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode(errors="replace")


def _text(payload):
    """A message body is a tree of parts. Take the plain-text part, else the HTML part with tags removed."""
    found = {}

    def walk(part):
        kind, data = part.get("mimeType", ""), part.get("body", {}).get("data")
        if data and kind in ("text/plain", "text/html") and kind not in found:
            found[kind] = _decode(data)
        for child in part.get("parts") or []:
            walk(child)

    walk(payload)
    if "text/plain" in found:
        return html.unescape(found["text/plain"])   # some senders leave &#39; and the like in plain text
    return adapters.strip_html(found.get("text/html", ""))


def _own_words(text):
    """Drop the quoted earlier messages under a reply; the conversation already holds them."""
    kept = []
    for line in text.splitlines():
        if re.match(r"^\s*(On .{5,120} wrote:|-{3,}\s*(Original|Forwarded) [Mm]essage\s*-{3,})$", line):
            break
        if not line.lstrip().startswith(">"):
            kept.append(line.rstrip())
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _when(message):
    return dt.datetime.fromtimestamp(int(message.get("internalDate", 0)) / 1000)


def search(query, k=5):
    """The k newest conversations matching a Gmail search, as a list of dicts."""
    k = max(1, min(int(k), 10))
    found = _api("GET", "/threads", {"q": query, "maxResults": k}).get("threads") or []
    results = []
    for item in found:
        thread = _api("GET", f"/threads/{item['id']}", {"format": "metadata", "metadataHeaders": ["From", "Subject"]})
        messages = thread.get("messages") or []
        if not messages:
            continue
        results.append({"thread": item["id"], "subject": _header(messages[0], "Subject") or "(no subject)",
                        "from": _header(messages[-1], "From"), "date": f"{_when(messages[-1]):%Y-%m-%d %H:%M}",
                        "messages": len(messages), "snippet": " ".join(messages[-1].get("snippet", "").split())})
    return results


def read(thread_id):
    """One conversation: (subject, [(sender, when, text), ...]), oldest first, newest MAX_MESSAGES only."""
    thread = _api("GET", f"/threads/{thread_id}", {"format": "full"})
    messages = thread.get("messages") or []
    subject = _header(messages[0], "Subject") if messages else ""
    return subject, [(_header(m, "From"), f"{_when(m):%Y-%m-%d %H:%M}", _own_words(_text(m["payload"]))[:MAX_MESSAGE_CHARS])
                     for m in messages[-MAX_MESSAGES:]]


def render_search(results):
    if not results:
        return "no mail matches"
    return "\n\n".join(f"thread {r['thread']} · {r['date']} · {r['messages']} message(s)\nFrom: {r['from']}\n"
                       f"Subject: {r['subject']}\n{r['snippet']}" for r in results)


def render_thread(subject, messages):
    return f"Subject: {subject}\n\n" + "\n\n".join(f"--- {sender} · {when}\n{text}" for sender, when, text in messages)


# ---------- replying: a draft now, sent only when I say so ----------

def _pending():
    return json.loads(PENDING.read_text()) if PENDING.exists() else []


def _save_pending(items):
    PENDING.write_text(json.dumps(items, ensure_ascii=False, indent=1))


def _recipients(messages, mine):
    """Who a reply goes to: whoever wrote the newest message that is not mine
    (or the address they asked replies to go to). If I wrote every message, the
    people I last wrote to."""
    for message in reversed(messages):
        sender = email.utils.parseaddr(_header(message, "From"))[1].lower()
        if sender and sender != mine.lower():
            return _header(message, "Reply-To") or _header(message, "From")
    return _header(messages[-1], "To")


def draft_reply(thread_id, body):
    """Save a reply to a conversation as a Gmail draft. Returns the pending entry; nothing is sent."""
    body = str(body).strip()
    if not body:
        raise ValueError("the reply is empty")
    thread = _api("GET", f"/threads/{thread_id}", {
        "format": "metadata", "metadataHeaders": ["From", "To", "Reply-To", "Subject", "Message-ID", "References"]})
    messages = thread.get("messages") or []
    if not messages:
        raise ValueError("no such conversation")
    last, to = messages[-1], _recipients(messages, me())
    if not to:
        raise ValueError("could not work out who to reply to")
    subject = _header(messages[0], "Subject")
    message = email.message.EmailMessage()
    message["To"] = to
    message["Subject"] = subject if re.match(r"(?i)re:", subject) else f"Re: {subject}"
    if _header(last, "Message-ID"):   # these two headers are what makes mail programs thread the reply
        message["In-Reply-To"] = _header(last, "Message-ID")
        message["References"] = f"{_header(last, 'References')} {_header(last, 'Message-ID')}".strip()
    message.set_content(body)
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
    draft = _api("POST", "/drafts", body={"message": {"raw": raw, "threadId": thread_id}})
    items = _pending()
    entry = {"n": max((i["n"] for i in items), default=0) + 1, "draft": draft["id"], "thread": thread_id,
             "to": to, "subject": message["Subject"], "body": body, "shown": False,
             "at": f"{dt.datetime.now():%Y-%m-%d %H:%M}"}
    _save_pending(items + [entry])
    return entry


def describe(entry):
    """A draft exactly as it will be sent, with what to type next."""
    return (f"Draft {entry['n']}\nTo: {entry['to']}\nSubject: {entry['subject']}\n\n{entry['body']}\n\n"
            f"/send {entry['n']} to send it, /discard {entry['n']} to drop it.")


def unshown():
    """Drafts I have not been shown yet; marks them shown."""
    items = _pending()
    fresh = [i for i in items if not i.get("shown")]
    for item in fresh:
        item["shown"] = True
    if fresh:
        _save_pending(items)
    return fresh


def _take(n):
    items = _pending()
    entry = next((i for i in items if i["n"] == int(n)), None)
    if entry is None:
        raise ValueError(f"there is no draft {n}")
    return entry, [i for i in items if i is not entry]


def send(n):
    """Send pending draft n. Called only from a command I typed, never by the model."""
    entry, rest = _take(n)
    _api("POST", "/drafts/send", body={"id": entry["draft"]})
    _save_pending(rest)
    return f"Sent to {entry['to']}: {entry['subject']}"


def send_new(to, subject, body):
    """Send a new message to one address. Called only by approvals.py, after I typed /approve
    on a proposal that showed me this address, subject and text. Never called by a model."""
    to, subject, body = str(to).strip(), " ".join(str(subject).split()), str(body).strip()
    if not re.fullmatch(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+", to):
        raise ValueError("one plain email address is needed")
    if not subject or not body:
        raise ValueError("the subject or the text is empty")
    message = email.message.EmailMessage()
    message["To"], message["Subject"] = to, subject
    message.set_content(body)
    _api("POST", "/messages/send", body={"raw": base64.urlsafe_b64encode(message.as_bytes()).decode()})
    return f"Sent to {to}: {subject}"


def discard(n):
    entry, rest = _take(n)
    try:
        _api("DELETE", f"/drafts/{entry['draft']}")
    except RuntimeError:
        pass   # already gone from Gmail (deleted by hand): just forget it here
    _save_pending(rest)
    return f"Dropped draft {entry['n']}."


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login")
    sub.add_parser("whoami")
    s = sub.add_parser("search")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=5)
    sub.add_parser("read").add_argument("thread")
    d = sub.add_parser("draft")
    d.add_argument("thread")
    d.add_argument("body")
    sub.add_parser("drafts")
    sub.add_parser("send").add_argument("n", type=int)
    sub.add_parser("discard").add_argument("n", type=int)
    args = ap.parse_args()
    try:
        if args.cmd == "login":
            print(f"Signed in as {login()}")
        elif args.cmd == "whoami":
            print(me() or "not signed in")
        elif args.cmd == "search":
            print(render_search(search(args.query, args.k)))
        elif args.cmd == "read":
            print(render_thread(*read(args.thread)))
        elif args.cmd == "draft":
            print(describe(draft_reply(args.thread, args.body)))
        elif args.cmd == "drafts":
            print("\n\n".join(describe(i) for i in _pending()) or "no drafts waiting")
        elif args.cmd == "send":
            print(send(args.n))
        else:
            print(discard(args.n))
    except (NotConnected, ValueError, RuntimeError) as e:
        raise SystemExit(str(e))


if __name__ == "__main__":
    main()
