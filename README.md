<div align="center">

# Voice Assistant

**A local-first voice assistant powered by Ollama, with a Python desktop client and FastAPI backend.**

[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Ollama](https://img.shields.io/badge/LLM-Ollama-black?logo=ollama&logoColor=white)](https://ollama.com/)
[![Docker](https://img.shields.io/badge/Deploy-Docker%20Compose-2496ED?logo=docker&logoColor=white)](https://docs.docker.com/compose/)

</div>

---

## Overview

Voice Assistant is a self-hostable assistant built around a local language model. The project separates the user interface from the backend so that the API and model runtime can run independently from the desktop client.

### What works today

| Capability | Implementation | Notes |
|---|---|---|
| Local LLM conversations | Ollama | Model is configurable |
| HTTP API | FastAPI | Bearer-token authentication |
| Live backend events | Server-Sent Events | Status, messages, state and errors |
| Desktop interface | PyQt client | Connects to the backend over HTTP |
| Speech recognition | Vosk | Full voice mode on the host |
| Speech synthesis | pyttsx3 | Uses voices installed on the host OS |
| Application launching | ActionEngine | Explicit application allowlist |
| Website and web search | ActionEngine | Opens results in the host browser |
| Process management | psutil | Only configured processes; confirmation can be enabled |
| Safe shell commands | ActionEngine | Exact allowlist; no arbitrary shell execution |
| Conversation history | SQLite | Used by the full local engine |
| Agent memory mode | SQLite + Qdrant | Stores exchanges as documents and recalls relevant ones by vector similarity |

> **Execution boundary:** the Docker deployment described below is a headless, text-only backend. It can chat through Ollama and expose the API, but a container cannot directly control Windows applications, the host microphone or the host speakers. For desktop actions and voice on Windows, run the full backend natively and keep Ollama in Docker (instructions below). This separation is intentional; it avoids pretending that a Linux container can operate the Windows desktop.

## Architecture

### Docker deployment

```text
                  Docker Compose
┌──────────────────────────────────────────────────────────┐
│                                                          │
│   ┌─────────────────────┐       ┌─────────────────────┐  │
│   │   assistant-api     │ HTTP  │       ollama        │  │
│   │   FastAPI           │──────▶│   Local LLM runtime │  │
│   │   Text-only mode    │       │   Persistent models │  │
│   └──────────┬──────────┘       └─────────────────────┘  │
│              │                                           │
│              ▼                                           │
│        Authenticated API                                 │
└──────────────┬───────────────────────────────────────────┘
               │ HTTP + SSE
               ▼
       Desktop client / API client
       (runs on the host)
```

### Full desktop mode

```text
┌───────────────────────────── Host OS ────────────────────────────┐
│                                                                  │
│  PyQt desktop UI ──HTTP/SSE──▶ FastAPI + AssistantController     │
│                                      │                           │
│                                      ├── Vosk microphone input   │
│                                      ├── pyttsx3 speech output   │
│                                      ├── ActionEngine            │
│                                      │    ├── allowlisted apps   │
│                                      │    ├── allowlisted tasks  │
│                                      │    └── browser actions    │
│                                      └── Ollama client ──────────┼──┐
└──────────────────────────────────────────────────────────────────┘  │
                                                                       ▼
                                                        Ollama container
```

## Quick start — Docker

### Requirements

- Docker Engine or Docker Desktop with the Compose plugin.
- 8 GB RAM minimum for a small quantized model; more is recommended.
- Disk space for the selected Ollama model.
- Internet access for the initial image and model download.

### 1. Get the project

```bash
git clone https://github.com/ilyali034/voice_assistant.git
cd voice_assistant
```

### 2. Configure environment

```bash
cp .env.example .env
```

Generate a strong API key:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Put the generated value into `.env` as `ASSISTANT_API_KEY`. Never commit the real `.env` file.

Choose a model by changing `ASSISTANT_MODEL` in `.env`. The default is `llama3.2`.

### 3. Build and start

```bash
docker compose up -d --build
```

Compose starts Ollama and waits for it to become healthy. It downloads the configured model only when `ASSISTANT_LLM_PROVIDER=ollama`; cloud-provider deployments skip the model download.

Check service status and logs:

```bash
docker compose ps
docker compose logs -f assistant-api
```

### 4. Verify the API

Health endpoint (no authentication):

```bash
curl http://127.0.0.1:8765/health
```

Send a chat request:

```bash
curl http://127.0.0.1:8765/v1/requests \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"request":"Привет! Представься и расскажи, что ты умеешь."}'
```

Interactive API documentation:

- [http://127.0.0.1:8765/docs](http://127.0.0.1:8765/docs)
- [http://127.0.0.1:8765/health](http://127.0.0.1:8765/health)

### 5. Stop or update

```bash
docker compose down
```

To stop containers and preserve downloaded models and application data, do **not** add `-v`. To remove persistent volumes as well:

```bash
docker compose down -v
```

Update after pulling changes:

```bash
git pull
docker compose up -d --build
```

## Connect the desktop UI

The desktop UI is a native PyQt application. It can connect to the Docker API from the host machine.

Install the UI dependencies in a virtual environment:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r app/requirements.txt
```

Set the same API key that is stored in `.env`:

```powershell
$env:ASSISTANT_API_KEY = "YOUR_API_KEY"
$env:ASSISTANT_API_URL = "http://127.0.0.1:8765"
python -m app
```

In this Docker configuration, the UI can use text chat and backend status. Voice controls are unavailable because the container runs with `ASSISTANT_VOICE=0`.

For a lightweight native desktop install, the UI and base backend dependencies are enough. Optional capabilities can be installed separately:

- Windows microphone and speech output: `python -m pip install -r requirements-voice.txt`
- Local semantic reranking for web search: `python -m pip install -r requirements-search.txt`

## Full voice and desktop-action mode on Windows

If the assistant must open Windows applications, listen to the Windows microphone or speak through Windows audio devices, run the full backend on Windows. Ollama can remain containerized.

1. Start Docker services so that the Ollama container is running:

   ```powershell
   docker compose up -d ollama
   ```

   If the model has not been downloaded yet, run:

   ```powershell
   docker compose run --rm ollama-init
   ```

2. Stop the Docker API to free the default API port:

   ```powershell
   docker compose stop assistant-api
   ```

3. In a Windows virtual environment, install the full project dependencies:

   ```powershell
   python -m pip install -r requirements.txt
   ```

4. Start the native backend:

   ```powershell
   $env:ASSISTANT_API_KEY = "YOUR_API_KEY"
   $env:ASSISTANT_HOST = "127.0.0.1"
   $env:ASSISTANT_PORT = "8765"
   $env:ASSISTANT_VOICE = "1"
   $env:ASSISTANT_MODE = "hybrid"
   $env:ASSISTANT_MODEL = "llama3.2"
   $env:OLLAMA_BASE_URL = "http://127.0.0.1:11434"
   python -m core.api.server
   ```

5. In another terminal, launch the desktop client with the same API key:

   ```powershell
   $env:ASSISTANT_API_KEY = "YOUR_API_KEY"
   $env:ASSISTANT_API_URL = "http://127.0.0.1:8765"
   python -m app
   ```

The native backend owns the microphone, speaker, Windows process table and application launcher. The Ollama model stays in its Docker volume.

## Agent memory mode

Select `agent_memory` as `ASSISTANT_MODE` (or use `--mode agent_memory` for the native CLI). It wraps the selected LLM: before each turn it retrieves up to five semantically similar memory documents, then stores the completed user/assistant exchange.

- **Document store:** SQLite at `core/data/agent_memory.sqlite3` by default.
- **Vector store:** embedded Qdrant at `core/data/qdrant` by default. Set `AGENT_MEMORY_QDRANT_URL` (and optionally `AGENT_MEMORY_QDRANT_API_KEY`) to use a Qdrant server instead.
- **Embeddings:** Ollama's embedding API. Install the default model with `ollama pull nomic-embed-text`; change it with `AGENT_MEMORY_EMBEDDING_MODEL`. Set `AGENT_MEMORY_EMBEDDING_URL` if the Ollama embedding endpoint is not at `OLLAMA_BASE_URL`.
- `AGENT_MEMORY_DOCUMENT_DB` and `AGENT_MEMORY_QDRANT_PATH` can override local storage locations. Memory is scoped to `AGENT_MEMORY_USER_ID` (defaults to `default`).

For Docker, set `ASSISTANT_MODE=agent_memory` in `.env`, then run `docker compose up -d --build`. The Compose deployment downloads the configured embedding model and persists memory documents and the local vector index in the `assistant_data` volume.

## Available desktop actions

The current ActionEngine uses explicit command patterns and configuration allowlists. It is not an unrestricted computer-use agent.

Examples of supported requests (depending on the configured aliases and host OS):

- "Открой браузер."
- "Открой приложение Telegram."
- "Открой сайт github.com."
- "Найди в интернете документацию FastAPI."
- "Закрой процесс Telegram."
- "Выполни команду python --version."

### Safety model

- Applications must be present in `core/cfgs/assistant/apps.yaml`.
- Processes must be present in `core/cfgs/assistant/processes.yaml`.
- Shell commands must exactly match an entry in `shell.safe_prefixes`.
- Shell command chaining, redirection and configured dangerous patterns are rejected.
- Process-close confirmation can be enabled with `shell.confirm_process_close: true`.
- Do not expose the API directly to the public internet. Use HTTPS and a properly configured reverse proxy for remote access.

To add a trusted application or process, edit the corresponding YAML file or add an override under `core/cfgs/assistant.d/`.

## LLM provider integrations

The assistant can use the built-in local Ollama runtime, OpenAI-compatible cloud/local endpoints, or Anthropic's native Messages API.

### Supported providers

| Provider | API endpoint | Notes |
|---|---|---|
| Ollama | Native Ollama API | Local-first default; no API key |
| OpenAI | OpenAI API | Enter the model ID enabled for your account |
| Anthropic | Native Messages API | Claude models; supports tool use |
| OpenRouter | OpenRouter API | Access models from multiple vendors |
| DeepSeek | DeepSeek API | Enter a supported chat/reasoner model ID |
| Groq | Groq OpenAI-compatible API | Model availability depends on your account |
| Together AI | Together API | Hosted open-weight models |
| Mistral | Mistral API | Mistral models |
| Google Gemini | Gemini OpenAI-compatible endpoint | Uses the OpenAI-compatible API surface |
| Custom | Any OpenAI-compatible endpoint | LM Studio, vLLM and compatible gateways |

Anthropic uses its native Messages API adapter; its tool-use blocks are normalized into the same Task Orchestrator interface.

### Configure in the desktop app

1. Open **Settings**.
2. Select the provider.
3. Enter the exact model ID from that provider's dashboard.
4. For a custom endpoint, enter its base URL (for example, `http://127.0.0.1:1234/v1`). Local custom endpoints may be used without an API key.
5. Enter a credential profile ID (for example, `default`, `work` or `personal`). The ID separates keys for the same provider.
6. Paste the API key for that profile. The key field is write-only; leave it empty to keep the previously stored key.
7. Save the settings. The assistant rebuilds the active LLM engine using the selected provider.

On Windows, API keys are stored in the operating system credential store through Python Keyring. They are not written to `QSettings`, the YAML configuration, chat history or the repository. The API never returns the key. Protect the local API with `ASSISTANT_API_KEY` and do not expose it directly to the public internet.

### Configure through the API

List providers and their configured status:

```bash
curl http://127.0.0.1:8765/v1/llm/providers \
  -H "Authorization: Bearer YOUR_API_KEY"
```

Save a provider, model and API key:

```bash
curl -X PUT http://127.0.0.1:8765/v1/llm/provider \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "provider": "openai",
    "model": "gpt-4.1-mini",
    "api_key": "YOUR_PROVIDER_API_KEY"
  }'
```

Test the configured provider:

```bash
curl -X POST http://127.0.0.1:8765/v1/llm/test \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"provider":"openai","model":"gpt-4.1-mini"}'
```

Remove a saved provider key:

```bash
curl -X DELETE http://127.0.0.1:8765/v1/llm/provider/openai/key \
  -H "Authorization: Bearer YOUR_API_KEY"
```

The provider key is sent only to the local assistant API over the configured connection and stored in the host credential store. Use HTTPS if the API is accessed remotely.

### Docker / headless deployment

For a container deployment, provide the selected provider and key through the deployment environment instead of the desktop OS keyring:

```dotenv
ASSISTANT_LLM_PROVIDER=openai
ASSISTANT_MODEL=gpt-4.1-mini
ASSISTANT_LLM_API_KEY=your-provider-key
ASSISTANT_LLM_BASE_URL=
ASSISTANT_LLM_TIMEOUT_S=120
```

For OpenAI-compatible custom endpoints, set `ASSISTANT_LLM_PROVIDER=custom` and provide `ASSISTANT_LLM_BASE_URL`. Compose skips the Ollama model download when a cloud provider is selected. Keep `.env` out of version control and restrict access to the host.

### Tool calling

The Task Orchestrator uses the same provider-neutral `handle_with_tools` interface for Ollama, Anthropic and OpenAI-compatible providers. The model receives only tools registered by the Host Agent. The Host Agent validates the plan again, and sensitive operations still pause for explicit approval. Tool calling availability depends on the selected model and provider.

## Configuration

| Variable | Default | Description |
|---|---|---|
| `ASSISTANT_API_KEY` | Required | Bearer token for protected API routes |
| `ASSISTANT_HOST` | `127.0.0.1` | Backend bind address |
| `ASSISTANT_PORT` | `8765` | Backend port |
| `ASSISTANT_VOICE` | `1` | `1` full host voice engine; `0` headless text mode |
| `ASSISTANT_MODE` | `hybrid` | `hybrid`, `llm` or `actions` (full engine) |
| `ASSISTANT_MODEL` | `llama3.2` | Selected provider's model ID |
| `ASSISTANT_LLM_PROVIDER` | `ollama` | `ollama`, `openai`, `anthropic`, `openrouter`, `deepseek`, `groq`, `together`, `mistral`, `gemini` or `custom` |
| `ASSISTANT_LLM_BASE_URL` | Provider default | Optional OpenAI-compatible API base URL |
| `ASSISTANT_LLM_API_KEY` | Empty | API key fallback for container/headless deployments |
| `ASSISTANT_LLM_TIMEOUT_S` | `120` | LLM request timeout |
| `ASSISTANT_LANGUAGE` | `ru` | Assistant language: `ru` or `en` |
| `ASSISTANT_WAKE` | Language default | Wake word |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama API URL |
| `OLLAMA_TIMEOUT_S` | `120` | Model request timeout |
| `OLLAMA_NUM_CTX` | `4096` | Local Ollama context window; lower values reduce memory use |
| `ASSISTANT_API_URL` | `http://127.0.0.1:8765` | Desktop client's backend URL |

Docker Compose reads deployment variables from `.env`. The Compose API service is intentionally configured with `ASSISTANT_VOICE=0` and `ASSISTANT_MODE=llm`.

## HTTP API

All `/v1/*` routes require `Authorization: Bearer <key>`. `/health` is public.

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Liveness and readiness |
| `GET` | `/v1/status` | Assistant state and settings |
| `GET` | `/v1/events` | Server-Sent Events stream |
| `GET` | `/v1/stats` | Backend host resource statistics |
| `PUT` | `/v1/settings` | Update runtime settings |
| `POST` | `/v1/requests` | Send a text request |
| `POST` | `/v1/tasks` | Ask Ollama to plan and submit a host task (requires Host Agent configuration) |
| `GET` | `/v1/tasks/{task_id}` | Retrieve host task status |
| `POST` | `/v1/tasks/{task_id}/approve` | Approve a pending step |
| `GET` | `/v1/history` | Recent conversation history |
| `POST` | `/v1/voice/listen` | Start or stop wake-word listening (full mode only) |

The API returns `401` for invalid credentials, `422` for invalid input, `503` while the engine is loading, and `409` when voice functionality is unavailable.

## Development

### Run tests

```bash
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
```

The tests currently cover selected Ollama lifecycle and search-language behavior. They do not yet constitute full end-to-end coverage of audio devices, desktop actions or Docker deployment.

### Project structure

```text
app/                         PyQt desktop client
  __main__.py                UI entry point
  window.py                  Main window
  worker.py                  HTTP/SSE background worker
  i18n.py                    UI translations

core/
  api/                       FastAPI application and controller
  main_engine/
    assistant_service.py     Text request orchestration
    engine.py                Full voice/action engine
    response_engine.py       ActionEngine and action routing
    llm/                     Ollama integration and web search
    voice_engine/            Vosk and TTS
    database/                 SQLite persistence
  cfgs/                      Runtime and action configuration
  config_manager.py          Modular YAML configuration loader
  host_agent/                Local authenticated host executor
  main_engine/task_engine.py Structured task execution and approvals

tests/                       Unit tests
Dockerfile                   Headless backend image
compose.yaml                 Ollama + API deployment
.env.example                 Deployment environment template
```

## Experimental task execution and Windows Host Agent

The first structured task-execution layer is available as an experimental component. It accepts a bounded JSON plan, validates every tool name and argument, executes steps in order, pauses before approved-only operations, and writes an audit trail.

### Current host tools

| Tool | Capability | Policy |
|---|---|---|
| `workspace.list_files` | List up to 200 entries in a directory | Allowed |
| `workspace.read_file` | Read UTF-8 text files up to 1 MB | Allowed |
| `workspace.create_directory` | Create a directory | Allowed |
| `workspace.write_file` | Create or replace a UTF-8 text file | Requires explicit approval |
| `windows.launch_app` | Launch an app configured in `apps.yaml` | Allowlist only; Windows only |
| `windows.open_url` | Open an HTTP(S) URL in the default browser | URL validation |
| `windows.search_web` | Search with the configured search engine | Query length limited |
| `windows.list_processes` | List up to 100 allowlisted process names | Read-only |
| `windows.terminate_process` | Request termination by configured process alias | Requires explicit approval |

All paths are resolved beneath `ASSISTANT_WORKSPACE`. Absolute paths and path traversal are rejected. File writes are limited to 500,000 characters. Windows application aliases and process names are loaded from the existing `core/cfgs/assistant/apps.yaml` and `processes.yaml` allowlists. URL opening accepts only HTTP(S) addresses; it does not fetch the URL from the Host Agent. Process listing is filtered to configured executable names. Process termination always pauses for explicit approval. The agent does not expose an arbitrary shell or PowerShell tool.

### Start the Windows Host Agent

Run this in a separate PowerShell terminal on the host. Use the full project dependencies and a dedicated token:

```powershell
python -m pip install -r requirements.txt
$env:ASSISTANT_HOST_AGENT_TOKEN = (python -c "import secrets; print(secrets.token_urlsafe(32))")
$env:ASSISTANT_WORKSPACE = "$HOME\VoiceAssistantWorkspace"
$env:ASSISTANT_HOST_AGENT_HOST = "127.0.0.1"
$env:ASSISTANT_HOST_AGENT_PORT = "8766"
python -m core.host_agent.server
```

Keep the generated token in the same terminal session or a secure local secret store. Do not commit it. The agent binds to loopback by default and exposes a separate token-protected API.

### API example

List available tools:

```powershell
$headers = @{ Authorization = "Bearer $env:ASSISTANT_HOST_AGENT_TOKEN" }
Invoke-RestMethod http://127.0.0.1:8766/v1/tools -Headers $headers
```

Submit a structured task (the file write will pause for approval):

```powershell
$body = @{
  objective = "Create a small project README"
  steps = @(
    @{ id = "folder"; tool = "workspace.create_directory"; arguments = @{ path = "demo" } }
    @{ id = "readme"; tool = "workspace.write_file"; arguments = @{ path = "demo/README.md"; content = "# Demo" } }
  )
} | ConvertTo-Json -Depth 8

$task = Invoke-RestMethod http://127.0.0.1:8766/v1/tasks -Method Post -Headers $headers -ContentType "application/json" -Body $body
$task
```

Approve the pending write only after reviewing the task and target path:

```powershell
$approval = @{ step_id = "readme" } | ConvertTo-Json
Invoke-RestMethod "http://127.0.0.1:8766/v1/tasks/$($task.id)/approve" -Method Post -Headers $headers -ContentType "application/json" -Body $approval
```

Task state is currently held in process memory; the JSONL audit log is stored under the workspace's `.assistant` directory by default. Restarting the host agent clears in-memory task state.

**Docker bridge:** the API container can now connect to the native Windows Host Agent through `host.docker.internal:8766`. The bridge uses a dedicated Bearer token (`ASSISTANT_HOST_AGENT_TOKEN`) separate from the public-facing API key. Start the Docker Compose stack first so its network exists, then configure the Windows Host Agent to listen on `0.0.0.0` and restrict inbound TCP/8766 in Windows Firewall to the Compose network subnet. Never expose this port to the public internet or an untrusted LAN.

Find the Compose subnet after starting Docker:

```powershell
$dockerSubnet = docker network inspect voice-assistant_default --format '{{(index .IPAM.Config 0).Subnet}}'
$dockerSubnet
New-NetFirewallRule -DisplayName "Voice Assistant Host Agent (Docker)" -Direction Inbound -Protocol TCP -LocalPort 8766 -Action Allow -RemoteAddress $dockerSubnet
```

If you previously created a broader firewall allow rule for port 8766, remove it and keep only the Docker-subnet-scoped rule.

### Connect Ollama planning to the Host Agent

1. Generate a dedicated token and put it in the root `.env` file as `ASSISTANT_HOST_AGENT_TOKEN`. Use the same token in the PowerShell session that starts the Host Agent.
2. Keep `ASSISTANT_HOST_AGENT_URL=http://host.docker.internal:8766` in `.env`.
3. Start the Docker stack: `docker compose up -d --build`.
4. Start the Windows Host Agent in PowerShell:

   ```powershell
   $env:ASSISTANT_HOST_AGENT_TOKEN = "THE_SAME_LONG_RANDOM_TOKEN"
   $env:ASSISTANT_WORKSPACE = "$HOME\VoiceAssistantWorkspace"
   $env:ASSISTANT_HOST_AGENT_HOST = "0.0.0.0"
   $env:ASSISTANT_HOST_AGENT_PORT = "8766"
   python -m core.host_agent.server
   ```

5. Send a task request to the Docker API:

   ```powershell
   $headers = @{ Authorization = "Bearer YOUR_API_KEY" }
   $body = @{ request = "Создай в рабочей папке каталог demo и файл README.md с кратким описанием проекта." } | ConvertTo-Json
   $task = Invoke-RestMethod http://127.0.0.1:8765/v1/tasks -Method Post -Headers $headers -ContentType "application/json" -Body $body
   $task
   ```

6. If the task pauses with `awaiting_approval`, inspect its steps and approve the exact pending step:

   ```powershell
   $taskId = $task.task.id
   $stepId = ($task.task.steps | Where-Object status -eq "awaiting_approval" | Select-Object -First 1).id
   $approval = @{ step_id = $stepId } | ConvertTo-Json
   Invoke-RestMethod "http://127.0.0.1:8765/v1/tasks/$taskId/approve" -Method Post -Headers $headers -ContentType "application/json" -Body $approval
   ```

The model can only select tools published by the Host Agent. The Host Agent validates the generated plan again; it does not trust the model's arguments. File writes pause for explicit approval. If the model does not return a tool call, the API returns its ordinary text response with `status=no_action`.

Task state is still held in Host Agent process memory; the JSONL audit log is persisted under the workspace's `.assistant` directory.

## Current limitations and roadmap

The project supports local LLM chat, a desktop voice loop, deterministic desktop actions and an experimental structured task executor. The new Host Agent is a separate native process with a workspace sandbox and approval gates. The following capabilities remain future work:

- Richer Ollama tool-calling plans with dependency-aware scheduling and recovery.
- Browser automation (Playwright) and richer app interaction beyond allowlisted application launch and browser URL opening.
- Persistent task state, cancellation, retries and post-action verification.
- End-to-end tests for Docker-to-host networking, voice and desktop workflows.
- More complete observability, structured logs and configurable retention.

The task executor is exposed through the dedicated authenticated `/v1/tasks` API. It is not yet automatically invoked by ordinary `/v1/requests` chat messages. The Docker-to-host bridge is experimental and must be configured with a dedicated token and a restricted Windows Firewall rule.

Contributions and focused bug reports are welcome.

---

<div align="center">

**Built for local-first AI experimentation.**

</div>


### Multiple credential profiles, task routing and fallback

The backend supports multiple API-key profiles per provider. Profiles are stored in the operating-system credential store; only their IDs and display labels are listed by the API. The default profile remains available for backward compatibility.

Create a named profile (the key is never returned by the API):

```bash
curl -X PUT http://127.0.0.1:8765/v1/llm/profiles/openai/work \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"label":"Work account","api_key":"YOUR_OPENAI_KEY"}'
```

List profile IDs and labels:

```bash
curl http://127.0.0.1:8765/v1/llm/profiles \
  -H "Authorization: Bearer YOUR_API_KEY"
```

Select a profile when configuring the active provider:

```bash
curl -X PUT http://127.0.0.1:8765/v1/llm/provider \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"provider":"openai","model":"gpt-4.1-mini","profile_id":"work"}'
```

Configure separate models for chat, code and task planning. Omitted roles use the default provider/model. The planner route is used for Host Agent tool calls:

```bash
curl -X PUT http://127.0.0.1:8765/v1/llm/routing \
  -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "routes": {
      "chat": {"provider":"ollama","model":"qwen2.5:3b"},
      "code": {"provider":"openai","model":"gpt-4.1-mini","profile_id":"work"},
      "planner": {"provider":"anthropic","model":"claude-sonnet-4-20250514"}
    },
    "fallbacks": [
      {"role":"chat","provider":"openrouter","model":"qwen/qwen-2.5-7b-instruct"},
      {"role":"code","provider":"deepseek","model":"deepseek-chat","profile_id":"default"},
      {"role":"planner","provider":"openai","model":"gpt-4.1-mini","profile_id":"work"}
    ]
  }'
```

Routing settings are persisted as non-secret JSON in the per-user config directory (`%APPDATA%/voice-assistant` on Windows or `$XDG_CONFIG_HOME/voice-assistant` on Linux). Set `ASSISTANT_CONFIG_DIR` to override the directory; for Docker, mount this directory if routing must survive container recreation.

At most three fallback entries are accepted. A fallback is attempted only for transient connection/time-out failures and provider responses such as HTTP 408, 409, 425, 429 or 5xx, plus HTTP 404 responses that explicitly report a missing model. Authentication failures, invalid requests and other non-transient errors are returned immediately. The router retries only the model request; it does not replay Host Agent actions. Tool plans are submitted once and remain subject to the Host Agent's validation and approval gates.

Named profiles can be removed with `DELETE /v1/llm/profiles/{provider}/{profile_id}`. The built-in `default` profile cannot be deleted. The existing `DELETE /v1/llm/provider/{provider}/key` endpoint removes the default profile's key.
