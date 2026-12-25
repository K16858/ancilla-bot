<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="assets/ancilla_icon_dark.svg" /><img src="assets/ancilla_icon.svg" alt="" height="80" align="absmiddle" /></picture><picture><source media="(prefers-color-scheme: dark)" srcset="assets/ancilla_logo_dark.svg" /><img src="assets/ancilla_logo.svg" alt="Ancilla" height="88" align="absmiddle" /></picture></p>

# Ancilla

A personal AI agent that lives on your own machine. It runs in the background, remembers what matters to you, does jobs on a schedule, and asks before it does anything risky. It works with local LLMs ([Ollama](https://ollama.com/), `llama.cpp`, ...) or any OpenAI-compatible API.

## What it can do

- **Talk anywhere**: CLI, Discord, Slack, and a voice companion for a tablet
- **Work in the background**: jobs, reminders, timers, and routines such as a morning brief
- **Use your things**: notes, calendar, mail, Home Assistant, a browser, and MCP connectors
- **Look after your servers**: watch hosts and services, diagnose incidents, restart what you allow
- **Work with other agents**: a shared board where agents talk and hand each other tasks
- **Ask first**: risky actions wait for your approval, and passwords stay in an encrypted vault the model never sees

## Install

You need Python 3.11+, `git`, and an LLM that supports tool calling ([which model?](docs/models.md)).

```bash
# Linux / macOS
curl -fsSL https://raw.githubusercontent.com/K16858/ancilla-bot/main/scripts/install.sh | bash
```

```powershell
# Windows (PowerShell)
irm https://raw.githubusercontent.com/K16858/ancilla-bot/main/scripts/install.ps1 | iex
```

```bash
ancilla install core   # create the config and workspace
ancilla setup          # choose the LLM, Discord / Slack, ...
ancilla start          # run in the background
ancilla                # chat
```

The default prompts make Ancilla answer in Japanese. Edit `data/prompts/CHARACTER.md` and `AGENT.native.md` in the workspace (`data/home/workspace/`) to change that.

### WebUI

The WebUI shows your inbox, approvals, the board, and settings. It has no chat screen. Build it once (Node.js 22+), then create a token and sign in at `http://127.0.0.1:8765/ui/`:

```bash
cd webui && npm ci && npm run build
ancilla api token create webui --role operate
```

The 「はじめに」 page walks you through the first setup. The voice companion is at `/companion/`; build it the same way in `companion/`. To use either from a phone or tablet, see [HTTPS](docs/https.md).

### Docker

```bash
cp .env.docker.example .env   # set OLLAMA_MODEL, or LLM_PROVIDER=openai with LLM_BASE_URL / LLM_MODEL
docker compose up -d --build
```

The image includes the WebUI and the companion, and uses Ollama on the host by default. Values set in this `.env` cannot be changed from the WebUI; leave them empty if you want to change them there. For the browser tools, see [browser](docs/browser.md).

## Guides

The guides are in Japanese.

| I want to... | Guide |
|---|---|
| change settings by talking to Ancilla | [settings](docs/settings.md) |
| connect notes, a calendar, Home Assistant or MCP servers | [connect](docs/connect.md) |
| let Ancilla read mail, write drafts, or have its own address | [mail](docs/mail.md) |
| get a morning brief or run jobs on a schedule | [routines](docs/routines.md) |
| let Ancilla use web pages for me | [browser](docs/browser.md) |
| store passwords and API keys | [vault](docs/vault.md) |
| let other AI agents work with Ancilla | [board](docs/board.md) |
| monitor and repair my servers | [homelab](docs/homelab.md) |
| use it from a phone or tablet | [https](docs/https.md) |
| choose or measure a model | [models](docs/models.md) |
| build a client, or add a feature | [client API](docs/client_api.md), [packs](docs/packs.md) |

## Everyday commands

```bash
ancilla status                # what is running
ancilla logs core --follow    # logs (core / discord / slack)
ancilla restart               # restart (stop: ancilla stop)
ancilla doctor                # find problems
ancilla update                # update (run ancilla stop first)
ancilla start all             # also start Discord / Slack

ancilla task list             # to-dos and background jobs
ancilla routine list          # routines
ancilla timer set 180 --label "Tea"
ancilla approve <run_id>      # or: ancilla reject <run_id>
ancilla drafts list           # skills, routines and scripts waiting for approval
ancilla trace <run_id>        # what a run did, step by step
```

`ancilla --help` lists the rest.

## Settings and ports

Change settings in the WebUI, with `ancilla setup`, or in `.env` ([all settings](.env.example)). `.env` is read at startup, and real environment variables win over it.

| Port | Used for |
|---|---|
| `8765` | API, WebUI, companion |
| `8767` | MCP (`/mcp`), for other agents |
| `8768` | HomeLab nodes |

All ports listen on this machine only by default. Every API request needs a token, except `/health` and the static pages. `ANCILLA_LAN=1` opens `8765` to your home network, over plain HTTP. Opening `8767`, or `8768` without TLS, beyond this machine also needs `ANCILLA_INSECURE_BIND=1`.

## Development

```bash
git clone https://github.com/K16858/ancilla-bot.git
cd ancilla-bot
pip install -e ".[dev]"
pytest
```
