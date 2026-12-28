#!/usr/bin/env python3
"""Dashboard: one page that shows what every agent is doing.

    python3 dashboard.py            # http://127.0.0.1:8377 (the daemon also serves it)

Who is running what, the queue, what is waiting for your /approve, each
agent's last heartbeat, what it has cost today, and the last runs with their
grades. The page reloads itself every five seconds and reads the same state
files the orchestrator writes, so it is always the real state, not a copy.

It only looks: there is nothing on the page that changes anything. And it
listens on 127.0.0.1 only, so no other device on the network can open it.
"""
import html
import http.server
import json
import threading

import orchestrator
import settings

PORT = 8377
STYLE = """
body{font:15px/1.45 -apple-system,system-ui,sans-serif;margin:32px auto;max-width:1040px;padding:0 20px;color:#111;background:#fff}
h1{font-size:20px;margin:0 0 2px} h2{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:#666;margin:30px 0 8px}
.sub{color:#666;font-size:13px} table{border-collapse:collapse;width:100%} th,td{text-align:left;padding:7px 10px 7px 0;border-bottom:1px solid #eee;vertical-align:top}
th{font-size:12px;color:#666;font-weight:600} .num{font-variant-numeric:tabular-nums;white-space:nowrap}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px;border:1px solid #ccc}
.running{background:#111;color:#fff;border-color:#111} .waiting{border-color:#b45309;color:#b45309} .stale{color:#b91c1c}
.empty{color:#999} .off{padding:10px 12px;border:1px solid #b91c1c;color:#b91c1c;margin:14px 0}
"""


def e(value):
    return html.escape(str(value if value is not None else ""))


def table(headers, rows, empty):
    if not rows:
        return f'<p class="empty">{e(empty)}</p>'
    head = "".join(f"<th>{e(h)}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def page(snap):
    agents = []
    for a in snap["agents"]:
        state = f'<span class="pill {"running" if a["state"] == "running" else "waiting" if a["state"] == "waiting for you" else ""}">{e(a["state"])}</span>'
        beat = orchestrator._ago(a["beat_seconds"])
        agents.append([
            f"<b>{e(a['agent'])}</b>", state, e(a["working_on"][:110]) or '<span class="empty">-</span>',
            f'<span class="num {"stale" if a["beat_stale"] else ""}">{e(beat)}</span>',
            f'<span class="num">{a["queued"]}</span>',
            f'<span class="num">${a["spent_today"]:.2f} / ${a["cap"]:.2f}</span>',
            f'<span class="num">{a["approved"]} of {a["decided"]}</span>' if a["decided"] else '<span class="empty">-</span>',
            f'<span class="num">{a["average_grade"]}/5</span>' if a["average_grade"] else '<span class="empty">-</span>',
        ])
    queue = [[f'<span class="num">{t["id"]}</span>', e(t["agent"]), e(t["kind"]), e(t["task"][:160]), e(t["by"]), e(t["created"])]
             for t in snap["queue"]]
    waiting = [[f'<span class="num">/approve {p["n"]}</span>', e(p["agent"]), e(p["type"]), e(p["title"][:90]), e(p["target"][:60]), e(p["created"])]
               for p in snap["approvals"]]
    recent = [[f'<span class="num">{t["id"]}</span>', e(t["agent"]), e(t["status"]), e((t.get("summary") or t.get("error") or t["task"])[:170]),
               f'<span class="num">{t["grade"]}/5</span>' if t.get("grade") else "", f'<span class="num">${(t.get("cost_usd") or 0):.2f}</span>',
               e(t.get("finished", ""))] for t in snap["recent"]]
    off = "" if snap["enabled"] else '<div class="off">Agents are off: "agents_enabled" is not true in config.json. Nothing will start.</div>'
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="5">
<title>Buddy agents</title><style>{STYLE}</style></head><body>
<h1>Buddy agents</h1>
<div class="sub">As of {e(snap["at"])}. All agents today: ${snap["spent_today"]:.2f} of ${snap["cap"]:.2f}. This page reloads every 5 seconds and changes nothing.</div>
{off}
<h2>Agents</h2>
{table(["Agent", "State", "Working on", "Heartbeat", "Queued", "Spent today", "Approved", "Grade"], agents, "No agents are set up.")}
<h2>Waiting for you ({len(waiting)})</h2>
{table(["Type in Telegram", "Agent", "Type", "What", "To", "Since"], waiting, "Nothing is waiting for your approval.")}
<h2>Queue ({len(queue)})</h2>
{table(["Task", "Agent", "Kind", "What", "Asked by", "Queued"], queue, "The queue is empty.")}
<h2>Recent</h2>
{table(["Task", "Agent", "Result", "Summary", "Grade", "Cost", "Finished"], recent, "Nothing has run yet.")}
</body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        snap = orchestrator.snapshot(settings.load())
        if self.path == "/status.json":
            body, kind = json.dumps(snap, ensure_ascii=False).encode(), "application/json"
        elif self.path == "/":
            body, kind = page(snap).encode(), "text/html; charset=utf-8"
        else:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass   # no request log


def serve(port=PORT):
    """Listen on this computer only. Returns the server; call serve_forever on it."""
    return http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)


def start_in_background(port=PORT):
    server = serve(port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    print(f"http://127.0.0.1:{PORT}")
    serve().serve_forever()
