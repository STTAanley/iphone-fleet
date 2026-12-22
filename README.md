# iPhone Fleet

Give a task to an AI and watch it carry it out on one iPhone or on twenty, over USB, live. Works with ChatGPT, Claude,
Gemini, any OpenAI-compatible service, and local models through Ollama or LM Studio.

[Po polsku](README.pl.md)

![The panel with simulated phones](docs/panel.jpg)

- **Control many at once.** Select phones and one click, swipe, key, app or location goes to all of them. Or write one task
  and every phone gets its own AI, with the results collected in one list.
- **See everything.** Every iPhone from 7 to 18 Pro Max drawn from its real dimensions, side by side, as large as fits, with a mark where the AI touches and a log of
  each step with its reason.
- **Stay in charge.** Pause, stop one phone or stop them all. Touch the live picture to take over. By default the AI
  asks you before steps it considers risky, such as sending, buying or deleting.
- **Logins.** Save them per phone. The program types them when the AI asks for one by name, so the AI never sees a password.
- **Location.** Set a simulated GPS position on the selected phones, and return to the real one.
- **Any model.** Different tasks can use different providers. The *Test* button checks whether a model can really see a
  screen and hit a button, which many small models cannot.
- **Your own programs.** Save tasks to reuse, or drive the phones from a script: [examples/own_script.py](examples/own_script.py).
  The panel's *Guide* tab explains it all.
- **Also for Claude Code and other MCP clients**, which can use the phones directly.

> **Status: early.** Confirmed on a real iPhone 11 with iOS 17.6.1: the live picture, touch, typing, opening apps,
> simulated location, and an AI carrying out tasks in Settings and Safari. Two real phones were connected
> and controlled at once, 20 only as simulated phones. On an iPhone 8 with iOS 16.7.11 the picture and opening apps are confirmed, touch through WebDriverAgent is
> not. **iOS 18 and newer have not been tried on a real device yet.** Reports are welcome.

## Start

You need [uv](https://docs.astral.sh/uv/). On Windows also iTunes **from
[apple.com](https://www.apple.com/itunes/download/win64)**, not from the Microsoft Store, because it brings the USB driver. On
Linux you need `usbmuxd`.

```
uv tool install git+https://github.com/STTAanley/iphone-fleet
iphone-fleet
```

The panel opens at http://127.0.0.1:8787. To look around without a phone, run `iphone-fleet --demo 20`.
From a copy of this repository on Windows, double-click `start-windows.bat`.

1. Plug in an iPhone, unlock it and tap *Trust*.
2. When the panel asks for Developer Mode, click the phone and let the panel turn it on, or allow it once for all phones
   in Settings. A phone with a passcode has to
   be set by hand: Settings > Privacy & Security > Developer Mode.
3. Set Auto-Lock to *Never*, because a locked phone cannot be operated.
4. Add an AI provider, select phones, write a task.

| iOS | How it is controlled | Installed on the phone |
| --- | --- | --- |
| 27 and newer | Apple's own screen mirroring channel | nothing |
| 17.4 to 26 | Apple's developer services | nothing |
| 15 and 16 | WebDriverAgent | [a helper app, once](docs/webdriveragent.md) |

On iOS 17.4 to 26 the picture reaches about 9 frames per second on the phone you touch, less while many move at once,
because a USB 2 controller carries only about 35 MB/s. iOS 27 streams video.

On iOS 15 and 16 the picture, opening apps and location work without the helper app. Touch and typing need it.

For many phones use powered USB hubs. If phones stop appearing after a dozen or so, connect the next hub to another USB
controller. Each phone takes about 100 MB of memory on the computer.

## AI providers

| Provider | What you need |
| --- | --- |
| ChatGPT plan | [Codex CLI](https://github.com/openai/codex), signed in with `codex login` |
| Claude plan | [Claude Code](https://claude.com/claude-code), signed in |
| OpenAI, Anthropic, Gemini, OpenRouter | an API key |
| Ollama, LM Studio | a model that can see images |

Tried for real so far: the Claude plan, and Ollama's connection. The OpenAI-compatible interface also passes tests
against a stand-in server. The ChatGPT plan and the Anthropic API have not been tried yet.

Every step sends one screenshot. Local models keep it on your computer, all the others get to see what is on the phone.

Keys and passwords are saved in `~/.iphone-fleet/config.json`. On Windows they are encrypted for your Windows account, on
macOS and Linux they are plain text that only you can read. To keep a key out of that file, write `env:NAME` in the key field
and it is read from that environment variable. The same folder has `history.jsonl` with every finished run, including
the text it typed.

## Claude Code and other MCP clients

With `iphone-fleet` running:

```
claude mcp add iphone-fleet -- iphone-fleet mcp
```

Tools: `list_phones`, `screenshot`, `act`, `list_apps`, `start_task`, `get_run`, `stop_run`. With `act` the client itself
decides what to touch, so the panel's approvals do not apply to it.

## Safety

- The panel listens on this computer only and refuses requests that come from other web sites. It has no password, so do
  not put it behind a public address.
- *Ask me first: before risky steps* relies on the model to say which steps are risky. When it matters, choose *before
  every step*.
- Text on a phone's screen can try to mislead an AI. It is told to ignore such instructions, but that is not a guarantee.
- Use it on phones you own or may operate, and within the rules of the apps you automate.

## How it works

`hub.py` runs the panel and the agents, and starts one `worker.py` process per phone, so a phone that fails does not
affect the others. `phones.py` has the three ways of reaching a phone, `agent.py` the loop of look, decide and act, and
`llm.py` the providers.

```
uv run --group dev pytest
```

Built on [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) and
[WebDriverAgent](https://github.com/appium/WebDriverAgent). Not affiliated with Apple. License: [GPL-3.0](LICENSE), as
pymobiledevice3 requires.
