#!/usr/bin/env python3
"""Tools: the ten things the buddy's model can do, and nothing else.

This is a small MCP server (JSON-RPC over stdin/stdout, standard library only).
buddy.py starts the model with every built-in tool switched off and this server
as its only source of tools. So the model has no shell and no file access: it
can call `search`, make the four day-file writes, and use three mail tools:
search mail, read a conversation, and draft a reply. There is no tool that
sends mail; see gmail.py for why. Two more tools make it a manager: it can
queue a task for one of its working agents and see how they are doing. It
cannot approve what an agent proposes; only a command you type does that.
Arguments arrive as JSON and go straight to
Python functions, so there is no command line for anything to be injected into.
"""
import json
import sys

import day as dayfile
import gmail
import memory
import orchestrator

DATE = {"type": "string", "description": "today, tomorrow or YYYY-MM-DD. Default: today."}

TOOLS = [
    {
        "name": "search",
        "description": "Search their notes, saved links, past chats and documents. Returns the most relevant passages, each labelled with its source.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look for, in a few words or a short question."},
                "k": {"type": "integer", "description": "How many passages to return (default 5, at most 10)."},
                "since": {"type": "string", "description": "Only material dated on or after YYYY-MM-DD."},
                "source": {"type": "string", "description": "Only this source: me, saved, chatgpt, google-mail, google-keep, google-calendar, google-activity, google-chrome, google-youtube, google-tasks, google-drive."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "add_todo",
        "description": "Add a task to a day's to-do list.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "date": DATE,
                "time": {"type": "string", "description": "HH:MM, only if they gave a time."},
            },
            "required": ["text"],
        },
    },
    {
        "name": "done",
        "description": "Tick off the one open to-do that contains these words.",
        "inputSchema": {"type": "object", "properties": {"match": {"type": "string"}, "date": DATE}, "required": ["match"]},
    },
    {
        "name": "update",
        "description": "Add a line to the running update: what they did or are doing.",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}, "date": DATE}, "required": ["text"]},
    },
    {
        "name": "reflect",
        "description": "Save their reflection on a day, in their words.",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}, "date": DATE}, "required": ["text"]},
    },
    {
        "name": "search_mail",
        "description": "Search their Gmail. Returns the newest matching conversations with a thread id, sender, subject and a snippet.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "A Gmail search: words, or operators such as from:dana, newer_than:7d, is:unread, has:attachment."},
                "k": {"type": "integer", "description": "How many conversations (default 5, at most 10)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "read_mail",
        "description": "Read one mail conversation, oldest message first, given its thread id from search_mail.",
        "inputSchema": {"type": "object", "properties": {"thread": {"type": "string"}}, "required": ["thread"]},
    },
    {
        "name": "assign_task",
        "description": "Give one of their working agents a task. It is queued and done in the background; they are texted the result. Use it when they ask for work an agent does (finding or preparing job applications, for example), not for questions you can answer yourself.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "agent": {"type": "string", "description": "Which agent. agent_status lists them and what each does."},
                "task": {"type": "string", "description": "What to do, complete enough to act on without this conversation: names, links, limits."},
                "kind": {"type": "string", "description": "The kind of task, from agent_status. Leave out for the agent's usual kind."},
            },
            "required": ["agent", "task"],
        },
    },
    {
        "name": "agent_status",
        "description": "What each working agent does, what it is working on, what is queued, and which proposals are waiting for their approval.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "draft_reply",
        "description": "Save a reply to a mail conversation as a draft. It is NOT sent: they are shown the draft and send it themselves. The recipients are set for you from the conversation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "thread": {"type": "string", "description": "The thread id from search_mail."},
                "body": {"type": "string", "description": "The reply, in their voice, as plain text. No subject line, no quoted text."},
            },
            "required": ["thread", "body"],
        },
    },
]


def call(name, args):
    if name == "search":
        k = max(1, min(int(args.get("k") or 5), 10))
        rows = memory.search(str(args["query"]), k, args.get("since") or None, args.get("source") or None)
        return memory.render(rows)
    if name in ("search_mail", "read_mail", "draft_reply"):
        if not gmail.connected():
            return "mail is not connected"
        if name == "search_mail":
            return gmail.render_search(gmail.search(str(args["query"]), args.get("k") or 5))
        if name == "read_mail":
            return gmail.render_thread(*gmail.read(str(args["thread"])))
        entry = gmail.draft_reply(str(args["thread"]), str(args["body"]))
        return f"Draft {entry['n']} saved, to {entry['to']}. Not sent. They will be shown it and can send it with /send {entry['n']}."
    if name == "assign_task":
        task, why = orchestrator.add_task(str(args.get("agent", "")), str(args.get("task", "")), args.get("kind") or None, by="buddy")
        return f"Queued as task {task['id']} for {task['agent']} ({task['kind']}). They will be texted when it is done." if task else f"Not queued: {why}"
    if name == "agent_status":
        import settings
        about = "\n".join(f"- {a}: {orchestrator.spec(a).get('about', '')} Kinds: " + ", ".join(
            f"{k} ({v.get('about', '')})" for k, v in orchestrator.spec(a)["kinds"].items()) for a in orchestrator.agents())
        return (about or "There are no agents.") + "\n\nNow:\n" + orchestrator.status_text(settings.load())
    day = dayfile.parse_date(args.get("date") or "today")
    if name == "add_todo":
        time = args.get("time") or None
        if time and not dayfile.valid_time(time):
            return "time must be HH:MM; nothing was added"
        return dayfile.add_todo(str(args["text"]), day, time)
    if name == "done":
        return dayfile.mark_done(str(args["match"]), day)
    if name == "update":
        return dayfile.add_update(str(args["text"]), day)
    if name == "reflect":
        return dayfile.add_reflection(str(args["text"]), day)
    raise ValueError(f"unknown tool: {name}")


def respond(request_id, result=None, error=None):
    message = {"jsonrpc": "2.0", "id": request_id}
    message.update({"error": {"code": -32000, "message": error}} if error else {"result": result})
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main():
    for line in sys.stdin:
        if not line.strip():
            continue
        request = json.loads(line)
        method, request_id = request.get("method"), request.get("id")
        if request_id is None:
            continue   # a notification: nothing to answer
        if method == "initialize":
            respond(request_id, {
                "protocolVersion": request.get("params", {}).get("protocolVersion", "2024-11-05"),
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "buddy", "version": "0.1.0"},
            })
        elif method == "tools/list":
            respond(request_id, {"tools": TOOLS})
        elif method == "tools/call":
            params = request.get("params", {})
            try:
                text = call(params.get("name"), params.get("arguments") or {})
                respond(request_id, {"content": [{"type": "text", "text": text}]})
            except Exception as e:   # tell the model what went wrong instead of dying
                respond(request_id, {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True})
        elif method == "ping":
            respond(request_id, {})
        else:
            respond(request_id, error=f"method not found: {method}")


if __name__ == "__main__":
    main()
