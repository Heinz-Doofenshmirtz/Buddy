#!/usr/bin/env python3
"""Tools: the five things the buddy's model can do, and nothing else.

This is a small MCP server (JSON-RPC over stdin/stdout, standard library only).
buddy.py starts the model with every built-in tool switched off and this server
as its only source of tools. So the model has no shell and no file access: it
can call `search`, and it can make the four day-file writes. Arguments arrive
as JSON and go straight to Python functions, so there is no command line for
anything to be injected into.
"""
import json
import sys

import day as dayfile
import memory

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
]


def call(name, args):
    if name == "search":
        k = max(1, min(int(args.get("k") or 5), 10))
        rows = memory.search(str(args["query"]), k, args.get("since") or None, args.get("source") or None)
        return memory.render(rows)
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
