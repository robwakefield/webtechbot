# WebTechBot

Agno AgentOS backend using OpenRouter, served through AG-UI at `POST /agui`.
Agent sessions and memory are persisted in `data/agent.db`.

## Setup

```sh
cp .env.example .env
# Set OPENROUTER_API_KEY in .env
uv sync
```

## Development

Run the backend with reload:

```sh
uv run uvicorn main:app --reload --host 127.0.0.1 --port 7777
```

Run the Vite frontend from `web/`:

```sh
npm install
npm run dev
```

Vite proxies same-origin `/agui` requests to the backend at `http://localhost:7777`,
including streamed responses.

## Production

Build the frontend first, then run the backend without reload. When `web/dist`
exists, the backend serves the UI at `/` and AgentOS/AG-UI routes from the same process.

```sh
cd web && npm ci && npm run build
cd .. && uv sync --frozen
uv run uvicorn main:app --host 0.0.0.0 --port "${PORT:-7777}"
```

Set `OPENROUTER_API_KEY` before starting the service. `AGENT_MODEL` defaults to
`openai/gpt-5.4-mini` and may be set to another OpenRouter model ID.

For a separately deployed frontend and backend, set `VITE_AGUI_URL` at frontend
build time and set backend `CORS_ORIGINS` to the frontend's exact origin (or
comma-separated origins). These settings are not needed for same-origin deployment.
