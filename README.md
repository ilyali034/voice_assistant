# Voice Assistant

A local voice assistant with a desktop UI. It is split into two independent
processes that talk only over HTTP:

```
┌──────────────────────┐   HTTP + SSE    ┌───────────────────────────────┐
│  UI  (python -m app) │ ◄─────────────► │  Backend (python -m core.api  │
│  PyQt5 client        │  Bearer API key │  .server)                     │
│  no engine, no audio │                 │  AssistantController          │
└──────────────────────┘                 │   ├─ AssistentEngine          │
                                         │   │   ├─ Vosk + wake word     │
                                         │   │   ├─ TTS                  │
                                         │   │   ├─ ActionEngine         │
                                         │   │   └─ Ollama (LLM)         │
                                         │   └─ SQLite chat history      │
                                         └───────────────────────────────┘
```

* **Backend** owns everything stateful: the engine, microphone, speech output,
  Ollama, the database and the settings. It exposes an authenticated HTTP API.
* **UI** is a thin client. It sends commands as requests and renders state
  from a Server-Sent Events stream. It never imports the engine.

The microphone and speakers used for voice are those of the **machine running
the backend**. Audio is not streamed over the network.

## Quick start (Windows)

Install the dependencies once, from the project root:

```powershell
.\voice_venv\Scripts\python.exe -m pip install -r requirements.txt
```

Start Ollama with the `llama3.2` model available, then run both processes.

Backend (first terminal):

```powershell
$env:ASSISTANT_API_KEY = "choose-a-long-random-key"
.\voice_venv\Scripts\python.exe -m core.api.server
```

UI (second terminal, same key):

```powershell
$env:ASSISTANT_API_KEY = "choose-a-long-random-key"
.\voice_venv\Scripts\python.exe -m app
```

For local work you can let the UI start the backend itself with a random key
and stop it on exit:

```powershell
.\voice_venv\Scripts\python.exe -m app --spawn-backend
```

The backend answers immediately and loads the models in the background. The UI
badge shows **Loading** until the engine is ready, then **Online**. If the
backend is unreachable it shows **Offline**, disables input and reconnects
automatically (1 s → 5 s backoff).

If the UI crashes, run it from a terminal and check `gui.log` in the project
root: unhandled exceptions are written there instead of aborting the process.

## Backend

### Configuration

All settings come from environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `ASSISTANT_API_KEY` | – (required) | Bearer key for every `/v1/*` endpoint |
| `ASSISTANT_HOST` | `127.0.0.1` | Listen address |
| `ASSISTANT_PORT` | `8765` | Listen port |
| `ASSISTANT_VOICE` | `1` | `1` full engine with microphone and TTS; `0` text only |
| `ASSISTANT_MODE` | `hybrid` (`llm` without voice) | `hybrid`, `llm` or `actions` |
| `ASSISTANT_MODEL` | `llama3.2` | Ollama model |
| `ASSISTANT_LANGUAGE` | `ru` | `ru` or `en`: speech, prompts, default wake word |
| `ASSISTANT_WAKE` | per language | Wake word |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama address |
| `OLLAMA_TIMEOUT_S` | `120` | Ollama request timeout |

`ASSISTANT_MODE`, `ASSISTANT_MODEL`, `ASSISTANT_LANGUAGE` and `ASSISTANT_WAKE`
are only initial values. They can be changed at runtime through
`PUT /v1/settings`; the backend is the single source of truth, and the UI
adopts its settings on every connect.

Modes:

* `hybrid` – known desktop commands go to the local `ActionEngine`, everything
  else to Ollama.
* `llm` – Ollama only.
* `actions` – offline actions only.

### Text-only backend

With `ASSISTANT_VOICE=0` the backend does not load Vosk, TTS, the
`ActionEngine` or the database, only the LLM. Install just the server
dependencies from `requirements-server.txt`. Voice endpoints then answer
`409`. This is the setup for a headless server.

### HTTP API

Every endpoint except `/health` requires `Authorization: Bearer <key>`.
Interactive docs are served at `/docs`.

| Method | Path | Description |
|---|---|---|
| GET | `/health` | `{"status": "ok", "ready": bool}`. No auth |
| GET | `/v1/status` | State snapshot: `ready`, `state`, `detail`, `listening`, `voice`, `settings`, `uptime_s`, `requests` |
| GET | `/v1/events` | Server-Sent Events stream (see below) |
| GET | `/v1/stats` | Backend host: `cpu_percent`, `ram_percent`, `ram_used_gb`, `disk_used_gb`, `disk_total_gb`, `uptime_s`, `requests` |
| PUT | `/v1/settings` | Partial update: `mode`, `model`, `lang`, `wake`, `tts` |
| POST | `/v1/voice/listen` | `{"enabled": true}` starts or stops wake-word listening |
| POST | `/v1/requests` | `{"request": "text"}` → `{"response": "text"}`, max 1800 characters |
| GET | `/v1/history?limit=50` | Last chat messages from the database |

Status codes: `401` bad key, `422` invalid settings, `503` engine still
loading, `409` voice unavailable, `502` engine failure.

Changing `lang` rebuilds the engine (TTS voice and LLM prompt depend on it),
so the backend reports not-ready for a few seconds. Changing `mode` may start
Ollama and can also take a moment.

`POST /v1/requests` returns the answer immediately; if `tts` is enabled it is
spoken in the background.

### Events

`GET /v1/events` sends a `status` snapshot first and then incremental events.
A comment ping is sent every 15 s.

| Event | Payload |
|---|---|
| `status` | Same as `GET /v1/status` |
| `state` | `state`: `idle`, `listening`, `thinking`, `speaking`; `detail`: `idle`, `wake`, `command`, `think`, `speak`, `loading` |
| `ready` | `ready`: bool |
| `message` | `role`: `user` or `assistant`, `text` |
| `latency` | `seconds` of the last answer |
| `listening` | `enabled`: bool |
| `settings` | Current settings |
| `error` | `code`: `answer`, `voice`, `tts`, `stopped`, `generic`; `message` |

Example:

```bash
curl -N -H "Authorization: Bearer $ASSISTANT_API_KEY" http://127.0.0.1:8765/v1/events
```

Any client can use this API; the PyQt UI is just one of them.

### Security

* The server listens on `127.0.0.1` by default.
* The key travels in a header, so for remote access set `ASSISTANT_HOST=0.0.0.0`
  and put the API behind an HTTPS reverse proxy. Never expose plain HTTP to the
  internet.
* The backend is single-user: all clients share one engine and receive the same
  events.

## UI

```powershell
.\voice_venv\Scripts\python.exe -m app [--url URL] [--spawn-backend]
```

| Setting | Meaning |
|---|---|
| `ASSISTANT_API_URL` / `--url` | Backend address, default `http://127.0.0.1:8765` |
| `ASSISTANT_API_KEY` | Backend key (must match) |
| `--spawn-backend` | Start `core.api.server` as a subprocess with a random key |

The window shows backend system stats, weather (Open-Meteo, city set in the
settings), the camera preview (local, not sent anywhere), an animated state
orb, microphone and speech toggles, and the chat with clear and export. The
interface language is Russian or English and follows the backend language.

Layout of the UI package:

| File | Role |
|---|---|
| `app/__main__.py` | Entry point, crash logging, optional backend spawn |
| `app/window.py` | Main window and widgets |
| `app/worker.py` | Network thread: HTTP commands, SSE reader, stats polling |
| `app/i18n.py` | Russian and English strings |

## Running without the backend

The console runner still works as before and needs no API or UI:

```powershell
.\voice_venv\Scripts\python.exe -m core
```

The bundled Vosk Russian model is used for microphone input. Speech output uses
an installed Windows voice matching `--lang` (for Russian, Microsoft Irina is
used when available). Connect a microphone and speakers/headphones before
launching. Use `--mode llm` for LLM-only mode or `--mode actions` for offline
actions only. Press Esc during spoken output to interrupt the answer; press
Ctrl+C to exit. Use `-m core --help` for all options.

## Programmatic use

`AssistantService` in `core/main_engine/assistant_service.py` handles only
text and selects the configured response engine. It never touches the
microphone, TTS or the database.

`AssistantController` in `core/api/controller.py` wraps an engine and adds
state, the event bus, the voice loop and runtime settings. It has no HTTP or Qt
dependency. `create_app(service, api_key, controller=None)` in
`core/api/app.py` builds the API:

* with a `controller` you get the full API above;
* with only a `service` you get the minimal text backend: `GET /health` and
  `POST /v1/requests`.

`RemoteResponseEngine` in `core/main_engine/remote_client.py` implements the
LLM interface over `POST /v1/requests`. Pass it to `AssistentEngine` through
`llm_engine` to keep the microphone, TTS and `ActionEngine` on a laptop while
the LLM runs on another machine. The client allows plain HTTP only for
localhost.

## Project layout

```
app/                 PyQt5 UI client
core/
  __main__.py        local console runner
  api/
    app.py           HTTP API (FastAPI)
    controller.py    state, events, voice loop, settings
    server.py        backend entry point
  main_engine/       engine, LLM, actions, voice, database
  cfgs/              configuration files
```

## ActionEngine Configuration

The ActionEngine configuration is split into focused YAML modules under
[core/cfgs/assistant](core/cfgs/assistant): `web.yaml` configures search and
site aliases, `shell.yaml` holds shell-command safety and behavior, and
`apps.yaml` / `processes.yaml` contain the application and process allowlists.
This keeps per-machine aliases separate from general behavior settings.

Users can add overrides without editing the built-in modules: create any
`.yaml` or `.yml` file in [core/cfgs/assistant.d](core/cfgs/assistant.d).
Overrides are loaded alphabetically by filename and recursively merged, so a
file can add or replace just a few entries. For example, an override may define
`shell.apps.my_editor: "app:My Editor"` or add a site alias under `web.sites`.
Only explicitly configured applications and exact safe commands are allowed;
arbitrary shell commands remain disabled.

The former `assistant.yaml` format is still supported as a compatibility
overlay between built-in modules and `assistant.d` overrides. Explicit
`ActionEngine(config_path=...)` continues to load the specified single file.
Closing an allowlisted process is immediate by default; set
`shell.confirm_process_close: true` to require one of `shell.confirm_words`.
To use actions through the main controller, run the backend with
`ASSISTANT_MODE=actions` (or `hybrid`), or create an `AssistentEngine` with
`assistant_mode="actions"`; a standalone `ActionEngine()` loads the modular
configuration automatically.

## Configuration files

Project configuration files live under `core/cfgs`. `ConfigStore` in
`core/cfg.py` resolves paths relative to the project rather than the current
working directory, supports JSON and YAML, and writes changes atomically. A
missing file can be initialized with defaults:

```python
from core.cfg import ConfigStore

store = ConfigStore()
settings = store.load("my_settings.json", {"language": "ru"})
settings["language"] = "en"
store.save("my_settings.json", settings)
```

`main_cfg.json` stores startup preferences; the ActionEngine configuration is
composed by `AssistantConfigLoader` in [core/config_manager.py](core/config_manager.py).
Invalid or non-mapping config files raise a clear `ValueError` rather than
silently being ignored.
