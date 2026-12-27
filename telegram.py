#!/usr/bin/env python3
"""Telegram: how the buddy and you talk. Standard library only.

It uses long polling: the daemon asks Telegram "anything new?" and the request
waits until a message arrives. No server, open port or public address needed.

    python3 telegram.py who      # list who has messaged the bot (to find your chat id)
    python3 telegram.py test     # send a test message to your chat
"""
import json
import sys
import urllib.parse
import urllib.request

import settings


def api(method, config, timeout=20, **params):
    url = f"https://api.telegram.org/bot{config['telegram_token']}/{method}"
    data = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None}).encode()
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=timeout) as r:
        body = json.load(r)
    if not body.get("ok"):
        raise RuntimeError(f"telegram {method}: {body}")
    return body["result"]


def send(text, config):
    for start in range(0, len(text), 4000):   # Telegram's limit is 4096 characters a message
        api("sendMessage", config, chat_id=config["telegram_chat_id"], text=text[start:start + 4000],
            disable_web_page_preview="true")


def typing(config):
    try:
        api("sendChatAction", config, chat_id=config["telegram_chat_id"], action="typing")
    except Exception:
        pass   # cosmetic only


def download(file_id, config):
    """The bytes of a file sent to the bot (a voice message). Telegram's limit is 20 MB."""
    path = api("getFile", config, file_id=file_id)["file_path"]
    url = f"https://api.telegram.org/file/bot{config['telegram_token']}/{urllib.parse.quote(path)}"
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def poll(offset, config, wait=25):
    """New updates after `offset`. Returns (messages from your chat, next offset).
    A message is its text, or {"voice": file_id} for something spoken: a voice
    message, a round video message or an audio file."""
    url = f"https://api.telegram.org/bot{config['telegram_token']}/getUpdates"
    query = {"timeout": wait, "allowed_updates": json.dumps(["message"])}
    if offset is not None:
        query["offset"] = offset
    request = urllib.request.Request(url, data=urllib.parse.urlencode(query).encode())
    with urllib.request.urlopen(request, timeout=wait + 10) as r:
        updates = json.load(r)["result"]
    mine = []
    for u in updates:
        offset = u["update_id"] + 1
        msg = u.get("message") or {}
        if str(msg.get("chat", {}).get("id")) != str(config["telegram_chat_id"]):
            continue   # not you: ignored, never answered
        text = msg.get("text") or msg.get("caption") or ""
        spoken = msg.get("voice") or msg.get("video_note") or msg.get("audio")
        if spoken:
            mine.append({"voice": spoken["file_id"]})
        elif text:
            mine.append(text)
    return mine, offset


def main():
    config = settings.load()
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "who":
        for u in api("getUpdates", config):
            chat = (u.get("message") or {}).get("chat", {})
            print(chat.get("id"), chat.get("first_name"), chat.get("username"), "·", (u.get("message") or {}).get("text"))
    elif cmd == "test":
        send("Buddy here. If you can read this, Telegram works.", config)
        print("sent")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
