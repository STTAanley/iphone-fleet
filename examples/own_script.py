"""Drive the phones from your own program. iphone-fleet has to be running.

python examples/own_script.py            opens Settings on every phone, without any AI
python examples/own_script.py "a task"   hands the task to the first AI model on every phone that can be touched
"""

import json
import sys
import time
from urllib.request import Request, urlopen

PANEL = "http://127.0.0.1:8787"


def call(path, body=None):
    data = json.dumps(body).encode() if body else None
    with urlopen(Request(PANEL + "/api" + path, data)) as answer:
        return json.load(answer)


state = call("/state")
phones = [d for d in state["devices"] if d["status"] == "ready"]

if len(sys.argv) == 1:
    everyone = [phone["udid"] for phone in phones]
    call("/act", {"udids": everyone, "action": {"action": "button", "button": "home"}})
    # The app's name as it is written on the phone, or its bundle id, which is the same in every language
    problems = call("/act", {"udids": everyone, "action": {"action": "open_app", "app": "com.apple.Preferences"}})
    for phone in phones:
        print(phone["model"] or phone["name"], problems[phone["udid"]] or "shows Settings")
else:
    udids = [d["udid"] for d in phones if "only shows" not in d["detail"]]
    task = {
        "udids": udids,
        "task": sys.argv[1],
        "provider": state["providers"][0]["id"],
        "approval": "risky",
        "max_steps": 30,
    }
    for run in call("/runs", task):
        while run["status"] not in ("done", "failed", "stopped"):
            time.sleep(2)
            run = call(f"/runs/{run['id']}")
        print(run["device"], run["status"], run["result"])
