# Voice Assistant — Target Architecture

## Design goals

- Keep the desktop assistant useful on low-resource computers.
- Treat Actions-only as a first-class runtime, not a degraded LLM mode.
- Load only capabilities selected by the user.
- Keep hardware inspection local; do not upload telemetry.
- Recommend a runtime, but never silently change the user's choice.
- Preserve the existing API, desktop client, action engine, task engine, and provider integrations during migration.

## Runtime modes

| Mode | Actions | Inference | Voice | Docker |
|---|---:|---|---|---|
| Actions | Yes | None | Optional | No |
| Cloud | Yes | Cloud API | Optional | No |
| Local | Yes | Local runtime (e.g. Ollama) | Optional | No |
| Hybrid | Yes | Local + cloud fallback | Optional | No |
| Server | Optional | Configurable | Optional | Optional |

Docker is a server deployment option. It is not a desktop prerequisite.
Voice is an independent capability: Actions-only can be text-driven, and voice
packages should be installed and initialized only when voice is explicitly enabled.

## Layer boundaries

```text
Desktop UI / CLI
       |
Application API (FastAPI, controller)
       |
Application Services
  |       |        |
Actions  Task     Conversation
         Engine   Service
       |
Runtime Orchestration
  |          |           |
Action      LLM         Voice
Adapter     Providers   Adapter
             |
       Ollama / Cloud APIs
       |
Infrastructure
  |          |          |
SQLite    OS tools   Configuration
```

## Runtime startup lifecycle

1. Detect hardware using lightweight system APIs.
2. Assess capabilities conservatively.
3. Present a recommended mode and alternatives.
4. Let the user choose or keep a saved mode.
5. Build a declarative runtime plan.
6. Ask for confirmation before installing optional packages, Ollama, or models.
7. Initialize only the components declared by the plan.
8. Monitor resource use and allow safe shutdown/unload.

## Current implementation status

The `core.runtime` package currently provides:
- hardware snapshot collection;
- conservative capability assessment;
- runtime mode and plan definitions;
- user-choice-preserving mode recommendations.

The existing engine is still being migrated to consume these plans. Until that
integration is complete, the new planner must not be presented as an active
automatic startup feature.
