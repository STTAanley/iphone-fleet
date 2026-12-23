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
- **Logins.** Save them per phone. The program types them when the AI asks for one by name. On Windows, a
  password that lands in a field that shows it is deleted again before the AI looks.
- **Location.** Set a simulated GPS position on the selected phones, and return to the real one.
- **Any model.** Different tasks can use different providers. The *Test* button checks whether a model can really see a
  screen and hit a button, which many small models cannot.
- **Your own programs.** Save tasks to reuse, or drive the phones from a script: [examples/own_script.py](examples/own_script.py).
  Everything is listed in [docs/api.md](docs/api.md).
- **What does somebody standing there see?** *Who is first* puts the phones at places you name, searches in Apple Maps and
  saves the order of the results as a table, with screenshots as proof. Without AI, about 15 seconds per place. Google Maps
  is not supported.
- **Also for Claude Code and other MCP clients**, which can use the phones directly.

> **Status: early.** Confirmed on a real iPhone 11 with iOS 17.6.1: the live picture, touch, typing, opening apps,
> simulated location, and an AI carrying out tasks in Settings and Safari. Two real phones were connected
> and controlled at once, 20 only as simulated phones. On an iPhone 8 with iOS 16.7.11 the picture and opening apps are confirmed, touch through WebDriverAgent is
> not. The automatic installation of Apple's driver, of Ollama and of the helper app has not been tried on a computer without them. **iOS 18 and newer have not been tried on a real device yet.** Reports are welcome.

## Start on Windows

1. Download [**iPhone-Fleet.bat**](https://github.com/STTAanley/iphone-fleet/releases/latest/download/iPhone-Fleet.bat) and
   double-click it. If Windows warns about an unknown file, choose *More info > Run anyway*. The first time it installs
   what is missing, including Apple's USB driver, which takes a few minutes. After that it starts in seconds.
2. The panel opens in your browser. Click *Add a model*. The first choice is a free one that runs on your own computer;
   it needs a graphics card with at least 6 GB of memory. Or use a Claude or ChatGPT plan you already have.
3. Plug in an iPhone, unlock it and tap *Trust*. When the panel asks for Developer Mode, let it turn that on.
4. In *Settings > Phones* click *Prepare the phones for work*. That keeps them awake and makes the picture smoother.
5. Write what they should do, for example *Open the App Store and tell me the rating of Glovo*.

No iPhone at hand? Open a command line where the file is and run `iPhone-Fleet.bat --demo 5` to practise with five drawn
phones. They have Notes, Settings, Messages and a Shop to try logins in. Real phones are left alone then. For AI tasks you still need a model.

`iPhone-Fleet.bat update` gets the newest version. To stop, use *Settings > Close the program*. To remove it,
run `uv tool uninstall iphone-fleet`.

**macOS and Linux:** install [uv](https://docs.astral.sh/uv/), on Linux also `usbmuxd`, then run
`uv tool install git+https://github.com/STTAanley/iphone-fleet` and `iphone-fleet`. Less has been tried there.

Useful options: `--demo N`, `--port 9000`, `--no-browser`. The variable `IPHONE_FLEET_HOME` moves the folder with the
settings, so that two copies do not share them.

## Which iPhone can do what

| iOS | How it is controlled | Installed on the phone |
| --- | --- | --- |
| 27 and newer | Apple's own screen mirroring channel | nothing |
| 17.4 to 26 | Apple's developer services | nothing |
| 15 and 16 | WebDriverAgent | [a helper app](docs/webdriveragent.md), installed by itself once you enter the key of a paid Apple Developer account |

**A slow picture?** Up to iOS 26 the phone sends screenshots, and packing a colourful one takes it long. On an iPhone 11 a
plain black wallpaper raised the home screen from 6 to 18 pictures per second. *Prepare the phones for work* sets one. The
helper app sends video instead, and so does iOS 27.

On iOS 15 and 16 the picture, opening apps and location work without the helper app. Touch and typing need it.

For many phones use powered USB hubs. If phones stop appearing after a dozen or so, connect the next hub to another USB
controller. Each phone takes about 100 MB of memory on the computer.

## AI providers

| Provider | What you need |
| --- | --- |
| ChatGPT plan | [Codex CLI](https://github.com/openai/codex), signed in with `codex login` |
| Claude plan | [Claude Code](https://claude.com/claude-code), signed in |
| OpenAI, Anthropic, Gemini, OpenRouter | an API key |
| Ollama | nothing, one click sets it up. Best with a graphics card with 8 GB of memory |
| LM Studio | a model that can see images |

Tried for real so far: the Claude plan, which did every task it was given on a real phone, and Ollama, which did not. The OpenAI-compatible interface also passes tests
against a stand-in server. The ChatGPT plan and the Anthropic API have not been tried yet.

The one-click model is [Qwen3.5 4B without refusals](https://ollama.com/huihui_ai/qwen3.5-abliterated), 3.3 GB. **Do not leave
it alone with a phone.** Of eight short tasks on a real iPhone 11 it finished four, and once it made up a telephone number;
the Claude plan got all eight right, in 7 to 23 seconds each. Numbers in an answer that were on no screen are marked. If you want
a model that refuses harmful requests, use `qwen3.5:4b` in *Settings > Ollama*. To help small models, the program reads the
texts on each screenshot itself, on Windows only.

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
- *Asks about risk* relies on the model to say which steps are risky. When it matters, choose *Asks every step*, above all
  with a model without refusals.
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
