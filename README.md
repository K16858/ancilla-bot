<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="assets/ancilla_icon_dark.svg" /><img src="assets/ancilla_icon.svg" alt="" height="80" align="absmiddle" /></picture><picture><source media="(prefers-color-scheme: dark)" srcset="assets/ancilla_logo_dark.svg" /><img src="assets/ancilla_logo.svg" alt="Ancilla" height="88" align="absmiddle" /></picture></p>

# Ancilla

A resident personal AI agent runtime and homelab operations assistant powered by local or OpenAI-compatible LLMs ([Ollama](https://ollama.com/), `llama.cpp`, etc.).

Ancilla runs as a persistent background Core daemon with CLI, Discord, Slack, WebUI, HTTP, and MCP interfaces—combining scoped persistent memory, autonomous heartbeats, policy-gated tool execution, and homelab monitoring & self-healing.

## Features

- **Flexible LLM Backends**: Supports [Ollama](https://ollama.com/) (default) and OpenAI-compatible APIs (`LLM_PROVIDER=openai`), with native tool calling (the server and model must support tool calling).
- **Multi-Channel Interfaces**:
  - Interactive CLI (`ancilla`) attached to the background Core daemon
  - Owner-restricted Discord and Slack (Socket Mode) bots; a Discord thread or a Slack thread maps to an Ancilla topic thread (DMs and top-level messages go to the main thread)
  - Built-in React/Vite WebUI (`/ui/`), PWA Companion Mode (`/companion/`), and REST/SSE Client API (`/api/v1`)
  - Companion Voice APIs (`/api/v1/voice/stt`, `/api/v1/voice/tts`) using any OpenAI-compatible transcription server (STT) and a TTS server of your choice (`TTS_PROVIDER`: `coeiroink`, `irodori`, or `openai` for OpenAI-compatible `/v1/audio/speech`)
  - Second-precision timers (`ancilla timer` / `/api/v1/timers`) with real-time SSE alerts and notification event broadcast
  - Routines: background jobs on a schedule (daily / weekly / interval) or triggered by events (timers, HomeLab incidents, Home Assistant state changes), created from chat or `ancilla routine`, delivered as notifications, with a bundled morning-brief template; fixed-step routines run without the LLM, and host scripts need approval (`ancilla drafts`)
  - MCP support as both client (`mcp.json`, including bundled `prometheus` and `wazuh` plugins) and server (`ancilla mcp` stdio & `/mcp` Streamable HTTP)
- **Persistent Memory & Customization**: SQLite-backed tasks, reminders, scoped memories, procedures, and artifacts; rolling history compression; customizable prompts (`CHARACTER.md`, `AGENT.native.md`, `USER.md`), runtime personas (`general`, `researcher`, `developer`, `operator`), and `skills/`.
- **Browser Operation**: Opens pages in a dedicated headless Chrome / Chromium / Edge, then clicks and types after you approve the site; fills passwords from the encrypted vault without showing them to the model; you can watch and take over from the WebUI for one-time codes and final buttons ([`docs/browser.md`](docs/browser.md)).
- **Autonomous Loops & Policy Gate**: Scheduled task/reminder execution (Fast Heartbeat), Idle Reflection, fail-closed capability policies, approval workflows (via CLI, WebUI, Discord, or Slack), and an isolated `sandbox_run` tool (needs Docker; `bash` always runs on the host and asks for approval).
- **HomeLab Monitoring & Self-Healing**: Inventory-driven (`data/homelab.yaml`) monitoring via `ancilla node` agents (Linux `systemd` / Windows Task Scheduler) and Core health checks, confirmed state-change events, incident deduplication with automated LLM diagnosis, and conditional self-healing with a global `autoheal` kill switch.

## Requirements

- Python 3.11+
- `git`
- LLM backend: [Ollama](https://ollama.com/) or an OpenAI-compatible API
- Optional: Node.js 22+ and `npm` (to build the WebUI and Companion UI), Docker (for containerized Core or the `sandbox_run` code sandbox), Chrome / Chromium / Edge (for the browser tools)

## Installation

### Quick Install

```bash
# Linux / macOS
curl -fsSL https://raw.githubusercontent.com/K16858/ancilla-bot/main/scripts/install.sh | bash
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/K16858/ancilla-bot/main/scripts/install.ps1 | iex
```

Initialize and start Ancilla:

```bash
ancilla install core
ancilla setup
ancilla start
ancilla
```

### From Source (Development)

```bash
git clone https://github.com/K16858/ancilla-bot.git
cd ancilla-bot
pip install -e ".[dev]"

ancilla install core
ancilla setup
ancilla start
ancilla
```

## Usage

### Core & Chat Lifecycle

```bash
ancilla start                 # Start Core daemon in the background
ancilla                       # Open the interactive CLI client (exit / quit / :q to quit)
ancilla start --cli           # Ensure Core is running and open CLI (Core keeps running on exit)
ancilla start all             # Start Core plus configured adapters (Discord / Slack)
ancilla start --foreground    # Run Core in the foreground (Docker / debugging)
ancilla status                # Check status of Core and adapters
ancilla logs core --follow    # Tail logs (core / discord / slack)
ancilla restart               # Restart managed processes
ancilla stop                  # Stop managed processes
ancilla setup                 # Interactive configuration wizard (provider, keys, notify, api, etc.)
ancilla doctor                # Run environment and connectivity diagnostics
ancilla update --check        # Check for updates
ancilla update                # Pull updates and reinstall (run `ancilla stop` first)
```

### WebUI, Companion & Client API

Build the WebUI and Companion PWA bundles, and issue API tokens:

```bash
cd webui && npm ci && npm run build
cd companion && npm ci && npm run build
ancilla api token create webui --role read         # WebUI monitoring (use --role operate for approvals)
ancilla api token create companion --role operate  # Voice Companion Mode & timer control
```

First-run setup (LLM connection test, your name, approval mode) can be done in the WebUI's 「はじめに」 page (`#/welcome`).

Open `http://127.0.0.1:8765/ui/` (WebUI) or `http://127.0.0.1:8765/companion/` (Companion Mode) in your browser and sign in with the generated token. To sign in on another device (e.g. a tablet) without typing a long token, run `ancilla api code --role operate` and enter the 8-character one-time code (valid for 10 minutes, once). For tablet microphone access (`getUserMedia`) over LAN, serve behind an HTTPS reverse proxy (Caddy / Nginx examples in [`docs/https.md`](docs/https.md)). Legacy endpoints (`/chat` etc.) always need a token (an `operate` API token, or the local token Core creates in the data directory for the CLI and chat bots). Core treats a request from the same machine as local for "Core machine only" actions such as connector credentials, so the proxy should still add `X-Forwarded-For` (Caddy does by default; for Nginx add `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`).

### HomeLab Monitoring & Self-Healing

Copy `homelab.yaml.example` to `data/homelab.yaml`, edit your hosts/services, and verify with `ancilla homelab check`. Host agents can be registered on Linux (`systemd`) or Windows (Task Scheduler) via `ancilla install node`.

See [`docs/homelab.md`](docs/homelab.md) for the full setup, node installation, approval, and self-healing guide.

### Notes (Obsidian vault)

Set `ANCILLA_NOTES_DIR` to your vault folder (WebUI settings, or `ancilla setup set ANCILLA_NOTES_DIR=<path>`) and Ancilla can search, read, and append to your `*.md` notes (`notes_search` / `notes_read` / `notes_append`). Only appending is supported: existing note content is never edited or deleted, and tasks stay in Ancilla's own task store (note checkboxes are not tasks). Leave it empty to turn the feature off.

### Calendar (read-only)

Set `ANCILLA_CALENDAR_URLS` to your calendar's secret iCalendar address (WebUI settings, or `ancilla setup set ANCILLA_CALENDAR_URLS=<url>`) and today's events show up in the morning brief (`calendar_events`). Most calendars (Google, iCloud, Outlook, Nextcloud, ...) offer a "secret address in iCal format" / ICS subscription link; separate several with spaces, `webcal://` is accepted. The URL contains a secret token, so Ancilla stores it as a secret and never prints it. Events are only read, never changed. Leave it empty to turn the feature off.

### Mail (read-only, drafts only; Ancilla's own address)

Set `ANCILLA_MAIL_HOST` and `ANCILLA_MAIL_USER` (WebUI settings, or `ancilla setup set ANCILLA_MAIL_HOST=imap.example.com`) and put the password in the vault with `ancilla vault set mail-imap --for imap://imap.example.com:993`. Ancilla can then list and read your inbox (`mail_list` / `mail_read`; mail is not marked as read), and with `ANCILLA_MAIL_DRAFTS` on it can save reply drafts in your Drafts folder (`mail_draft`). It never sends mail, and messages with one-time codes or password-reset links are never shown to the model (you only get a notification). TLS only. See [`docs/mail.md`](docs/mail.md).

Ancilla can also have its own mailbox (`ANCILLA_AGENT_MAIL_*`, password in the vault as `agent-mail`; `ancilla mail preset gmail|outlook|icloud --address <addr>` fills the servers). You verify your own address with a one-time code (`ancilla mail owner <addr>`, then `ancilla mail owner-confirm <code>`); Ancilla then reads its inbox (`agent_mail_list` / `agent_mail_read`) and can send mail to you from its own address (`agent_mail_send`). Mail to anyone else is refused unless you turn on `ANCILLA_AGENT_MAIL_SEND_OTHERS`, and then needs approval. Ancilla never sends from your own mailbox. See [`docs/mail.md`](docs/mail.md).

### Home Assistant (smart home)

In Home Assistant, open your profile and create a long-lived access token. Set `HA_URL` (e.g. `http://homeassistant.local:8123`) and `HA_TOKEN` in the WebUI settings (or `ancilla setup set HA_URL=<url>`, `ancilla setup set HA_TOKEN=<token>`). Ancilla can then read device states (`ha_states`) and control devices (`ha_call_service`, e.g. `light.turn_on`). Reading is free; control follows your approval mode (in the default `standard` mode it asks first in conversations). The token is stored as a secret and never printed.

To use state changes as routine triggers, list the entities in `HA_EVENT_ENTITIES` (entity IDs or globs such as `binary_sensor.*_door`, separated by spaces or commas). Ancilla listens to Home Assistant's WebSocket API and emits `homeassistant.state_changed` (subject = entity ID, payload `from` / `to`) only when the state itself changes, which an event routine can use (for example "when the front door opens, notify me"). Setting `HA_EVENT_ENTITIES` for the first time needs an Ancilla restart; leave it empty for no events. Home Assistant's own MCP server can also be attached as a connector, but this pack is the supported path (approval, routine events and the bundled skill work with it).

### MCP Integration

- **As an MCP Client**: Add connectors from the WebUI's 接続 page (read-only or read-write; credentials and stdio connectors only from the Core machine; credentials are kept encrypted in the credential vault, see [`docs/vault.md`](docs/vault.md)), or ask in chat (`connector_propose`, approval required). They load live without a restart. You can also copy `.mcp.json.example` to `mcp.json` (or set `ANCILLA_MCP_CONFIG`) to attach external stdio or Streamable HTTP MCP servers, or the bundled read-only plugins:
  - `ancilla plugin prometheus`
  - `ancilla plugin wazuh`
- **As an MCP Server (board)**: other agents on the same machine (Claude Code, Claude Desktop, ...) can ask Ancilla for work, hand tasks to each other and talk in threads. You see and control everything on the WebUI's Board page, and can ask Ancilla in chat to hand work to them (always behind an approval card with the full text). See [docs/board.md](docs/board.md). Create a token for each agent, then register `ancilla mcp` in the MCP client:

  ```bash
  ancilla api token create claude-code --role agent   # shown once; the token name is the agent's name
  ```

  ```json
  {
    "mcpServers": {
      "ancilla": { "command": "ancilla", "args": ["mcp"], "env": { "ANCILLA_TOKEN": "<the token>" } }
    }
  }
  ```

  Tools: `job_create` (to Ancilla, to another agent, or to `*` = whoever claims it first), `job_list`, `job_get`, `job_claim`, `job_update`, `job_cancel`, and `thread_list`, `thread_read`, `thread_post`. Core must be running. Streamable HTTP (`http://127.0.0.1:8767/mcp`) works too: send the token as `Authorization: Bearer <token>`.
  Nothing is pushed to an agent: it sees new tasks and messages when it next looks. Claim a task before doing it; the claim lapses after an hour without `job_update`. Ancilla runs tasks addressed to her in the background (a post to `ancilla` also becomes such a task; she posts the answer to the thread, and the task holds it too).
  **Breaking change:** `thread_post` no longer waits for a reply (read later with `thread_read`), `thread_read` now takes a thread id, and `GET`/`POST /api/v1/agent/thread` is gone. `ask_ancilla` is also gone (it ran the agent loop inside the MCP process with no authentication).
  An agent token works only for `/api/v1/agent/`. It sees the tasks it created, those addressed to it or to `*`, and those it claimed; and the threads it created or was addressed in. A new thread posted without `to` is open to every agent, including ones added later, as is any thread with a `*` post; naming a recipient on a new thread keeps it private to them. Others answer 404. The user and Ancilla see everything. The names `ancilla`, `user`, `agent`, `mail`, `board` and `*` cannot be used for agent tokens. Its requests run as a separate principal: Ancilla does not give them your main conversation, USER.md or memory recall, and lets them use only the job tools, workspace files (subfolders only, not the top-level files), web search and page fetching, and skills; every other tool (memory, notes, calendar, notifications, routines, connectors, host commands, external writes, and any tool added later) is denied. They are treated as having read external content. Anything the agent can read in the workspace subdirectories (not the top-level files) is available to it. Approvals cannot be granted by an agent token.

### Additional CLI Commands

```bash
ancilla persona list                  # List personas (* marks active)
ancilla persona use <name>            # Switch active persona (general / researcher / developer / operator)
ancilla runs                          # List recent agent runs
ancilla trace <run_id>                # Inspect step-by-step execution trace
ancilla approve <run_id>              # Approve a pending tool call
ancilla reject <run_id>               # Reject a pending tool call
ancilla timer list                    # List active/firing second-precision timers
ancilla timer set 180 --label "Tea"   # Start a 3-minute countdown timer
ancilla timer stop [timer_id]         # Stop firing timer alarm(s)
ancilla timer cancel <timer_id>       # Cancel a running timer
ancilla routine list                  # List routines (recurring background jobs)
ancilla routine add-template morning-brief --time 07:30  # Daily morning brief
ancilla routine add "Weekly" --prompt "..." --weekly 18:00 --days fri
ancilla routine stop <id>             # Stop a routine (start / delete also available)
ancilla task list [--all]             # Open to-dos and background jobs (show <id> for details)
ancilla drafts list                   # Drafts waiting for approval (skills, routines, host scripts; approve / reject)
```

## Docker Compose (Optional)

```bash
cp .env.docker.example .env
# Edit .env: set OLLAMA_MODEL, or LLM_PROVIDER=openai with LLM_BASE_URL / LLM_MODEL
docker compose up -d --build
```

The container builds both the WebUI and Companion bundles into the image, runs Core via `ancilla start --foreground`, mounts `./workspace` and `./data`, and connects to Ollama on the host via `http://host.docker.internal:11434`. Ports `8765` and `8767` are bound to `127.0.0.1` by default.

Values set in this `.env` are passed by Compose and cannot be changed through the settings API (`PATCH /api/v1/settings` answers 409). Values left empty can be changed through the API; they are saved in `data/.env` inside the volume, so they survive recreating the container.

To use the browser tools in the container, add `compose.browser.yaml` (installs Chromium and runs Core as a non-root user; read the Docker section of [`docs/browser.md`](docs/browser.md) first):

```bash
docker compose -f compose.yaml -f compose.browser.yaml up -d --build
```

## Configuration & Ports

- Full environment reference: [`.env.example`](.env.example) (or run `ancilla setup show --all`).
- `.env` is read once at startup from `ANCILLA_ROOT` (the current folder if unset); variables already set in the real environment take priority.
- Prompts & workspace files: `ancilla install core` initializes `.env`, `data/prompts/CHARACTER.md` (from `data/prompts/CHARACTER.md.example`), and the runtime workspace (`data/home/workspace/`, seeded from `workspace/` with `AGENT.native.md`, `USER.md`, and `NOTE.md`). Note that the default prompt templates instruct Ancilla to respond in Japanese—edit `CHARACTER.md` and `AGENT.native.md` to change the language or style.
- Default ports (all bound to `127.0.0.1` unless overridden):
  - `8765` — HTTP API (`/health`, `/chat`, `/cancel`, `/api/v1/...`), WebUI (`/ui/`), and Companion (`/companion/`)
  - `8767` — MCP Streamable HTTP server (`/mcp`)
  - `8768` — HomeLab Node WebSocket server (supports `wss://` via `ANCILLA_NODE_TLS_CERT` / `ANCILLA_NODE_TLS_KEY`)
- Using Ancilla from a tablet or phone on your home network: run `ancilla setup set ANCILLA_LAN=1` and restart Core (`ancilla restart core`). Core then accepts connections to port `8765` from private addresses only (MCP and Node stay on loopback). `ancilla api code --role operate` prints a one-time code and the address to open on the device. This is plain HTTP: the code and tokens cross your LAN unencrypted, and browsers allow the microphone only over HTTPS ([`docs/https.md`](docs/https.md)).
- Binding unauthenticated or plaintext endpoints (`MCP HTTP` or non-TLS `NODE`) to non-loopback interfaces requires `ANCILLA_INSECURE_BIND=1`. (Every HTTP API request except `/health` and the static WebUI / Companion files needs a token from `ancilla api token`; the CLI and chat bots on the Core machine use the local token Core creates in the data folder.).

## Development & Tests

```bash
# Run Python test suite
pip install -e ".[dev]"
pytest

# Build WebUI & Companion
cd webui && npm ci && npm run build
cd ../companion && npm ci && npm run build
```

## Documentation

- [`.env.example`](.env.example) — Environment variable reference
- [`homelab.yaml.example`](homelab.yaml.example) — Sample HomeLab inventory
- [`.mcp.json.example`](.mcp.json.example) — Sample MCP server & plugin configuration
- [`docs/homelab.md`](docs/homelab.md) — HomeLab monitoring, nodes, and self-healing guide _(Japanese)_
- [`docs/routines.md`](docs/routines.md) — Routines and the morning brief _(Japanese)_
- [`docs/models.md`](docs/models.md) — Reference model, tool-calling requirement, and measuring a model on your machine _(Japanese)_
- [`docs/client_api.md`](docs/client_api.md) — Client HTTP/SSE API (`/api/v1`) and WebUI reference _(Japanese)_
- [`docs/packs.md`](docs/packs.md) — Packs (HomeLab, notes, calendar, mail, Home Assistant) and how to add one _(Japanese)_
