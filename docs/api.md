# Driving the phones from your own program

Everything the panel does goes through a small HTTP interface on this computer. It needs no key and answers only programs
running here. A complete script: [examples/own_script.py](../examples/own_script.py).

The address is `http://127.0.0.1:8787/api`. If you started with `--port 9000`, it is `http://127.0.0.1:9000/api`.
**Check which copy you are talking to**: practice phones are called *Demo 01*, *Demo 02* and so on.

## Phones

| Request | Answer |
| --- | --- |
| `GET /state` | `devices` (each with `udid`, `name`, `model`, `ios`, `status`, `detail`), `runs`, `providers` |
| `GET /devices/<udid>/screen` | the screen as a JPEG. `?long_edge=700` makes it smaller |
| `GET /devices/<udid>/apps` | installed apps as `{name: bundle id}` |
| `POST /act` with `{"udids": [...], "action": {...}}` | one action on many phones at once |
| `POST /devices/<udid>/act` with the action | one action on one phone |

`status` is `connecting`, `ready`, `needs_action` or `error`. For the last two, `detail` says what to do.

`POST /act` returns `{udid: null}` for every phone that carried the action out, and `{udid: "what went wrong"}` for the
others. The answer is 200 even when some phones failed, so look at each one.

## Actions

Places are fractions of the screen: `x` 0.5 and `y` 0.5 is the middle, 0 and 0 the top left corner.

| Action | |
| --- | --- |
| `{"action": "tap", "x": 0.5, "y": 0.3}` | also `double_tap` and `long_press` |
| `{"action": "swipe", "x1": 0.5, "y1": 0.8, "x2": 0.5, "y2": 0.2}` | `"seconds"` from 0.05 to 5 |
| `{"action": "scroll", "direction": "down"}` | or `up`, `left`, `right` |
| `{"action": "type", "text": "Hello"}` | into the active field, so tap a field first. A real phone does not report when no field was active |
| `{"action": "key", "key": "enter"}` | or `backspace`, or one character |
| `{"action": "button", "button": "home"}` | or `lock`, `volume-up`, `volume-down` |
| `{"action": "open_app", "app": "Settings"}` | the name on the phone, or the bundle id, which is the same in every language |
| `{"action": "open_url", "url": "https://example.com"}` | opens Safari there. `prefs:root=General` opens a page of Settings |
| `{"action": "set_location", "latitude": 50.06, "longitude": 19.94}` | `reset_location` returns to the real place |

Actions work while an AI is busy on the phone too, and then both of them use it. Stop or pause the task first.
`{Ann|Ben}` and `{phone}` are filled in by the panel. Here, send each phone its own text.

## Tasks for the AI

`POST /runs` with

```json
{"udids": ["..."], "task": "Open Settings and tell me the iOS version", "approval": "risky", "max_steps": 40}
```

returns a list of runs, one per phone. `"provider"` picks one of `providers` by its `id`, otherwise the first is used.
`"texts": {udid: task}` gives single phones a task of their own. `approval` is `risky`, `every` or `never`.

| Request | |
| --- | --- |
| `GET /runs/<id>` | `status`, `result` and all `steps` |
| `POST /runs/<id>/stop`, `/pause`, `/resume` | |
| `POST /runs/<id>/answer` with `{"answer": ...}` | `true` or `false` for an approval, a text for a question |
| `POST /stop_all` | stops all tasks |

`status` goes from `queued` to `running` and ends as `done`, `failed` or `stopped`. In between it can be `paused`, or
`waiting` when `question` holds something for you. A phone that is busy queues the next task.

## Rankings

`POST /ranking` with `{"udids": [...], "phrase": "pizzeria", "places": [["Rynek", 50.0617, 19.9373]]}` starts one. `ranking` in
`GET /state` shows how far it is, with all `rows`. `GET /ranking/table` returns them as CSV.

## Errors

A wrong request gets a 4xx answer with `{"detail": "what was wrong"}`. In Python, `urlopen` hides that text unless you
read the error, as the example script does.

## Other AI programs (MCP)

The command is `iphone-fleet mcp`, while iPhone Fleet is running. For Claude Code:

```
claude mcp add iphone-fleet -- iphone-fleet mcp
```

For a panel on another port: `iphone-fleet --port 9000 mcp`. Programs that are configured with JSON want this:

```json
{"mcpServers": {"iphone-fleet": {"command": "iphone-fleet", "args": ["mcp"]}}}
```
