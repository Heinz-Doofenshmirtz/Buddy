"""Settings: read config.json (copy config.example.json to start)."""
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
DEFAULTS = {
    "name": "you",            # who the buddy talks to
    "record": "~/Me",         # folder of markdown notes to search
    "channel": "print",       # print | notify | imessage
    "imessage_handle": None,  # phone number or Apple ID, for the imessage channel
    "model": None,            # model alias for the claude CLI; None uses its default
}


def load():
    path = HERE / "config.json"
    config = dict(DEFAULTS)
    if path.exists():
        config.update(json.loads(path.read_text()))
    config["record"] = pathlib.Path(config["record"]).expanduser()
    return config
