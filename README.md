# WebTechBot

Agno AgentOS backend using OpenRouter, served through AG-UI at `POST /agui`.
Agent sessions and memory are persisted in `data/agent.db`.

## Setup

```sh
cp .env.example .env
# Set OPENROUTER_API_KEY, BROWSERBASE_API_KEY, and BROWSERBASE_PROJECT_ID in .env.
# Get Browserbase credentials from https://www.browserbase.com/dashboard
uv sync
# If Playwright needs browser binaries on this host:
uv run playwright install chromium
```

`BROWSERBASE_BASE_URL` is optional and only needed for a custom Browserbase API
endpoint. Browser screenshots are saved under the server-owned `data/screenshots`
directory, outside `web/dist`, and are exposed only at
`/screenshots/<filename>.png`. After a successful screenshot, the agent responds
with one Markdown image using that same-origin public URL.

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

## URL technology-analysis API

The backend also exposes the standalone workflow at
`POST /workflows/url-technology-analysis/runs`. Submit form fields with
`message` set to JSON containing one credential-free public absolute HTTP(S) URL and
`stream=true`, for example `message={"url":"https://example.com"}`. The SSE
stream includes standard Agno workflow and step events for opening, extraction,
Browserbase teardown, matching, and reporting; its `WorkflowCompleted` content is
`{"summary": "...", "findings": [{"technology", "reasoning", "confidence", "evidence"}]}`.
Each run uses a new Browserbase session with a 60-second page-load timeout and
caches Enthec rules in the backend-owned `data/enthec-rules/` directory.

## Production

Build the frontend first, then run the backend without reload. When `web/dist`
exists, the backend serves the UI at `/` and AgentOS/AG-UI routes from the same process.

```sh
cd web && npm ci && npm run build
cd .. && uv sync --frozen
uv run uvicorn main:app --host 0.0.0.0 --port "${PORT:-7777}"
```

Set `OPENROUTER_API_KEY`, `BROWSERBASE_API_KEY`, and `BROWSERBASE_PROJECT_ID`
before starting the service. Get the Browserbase API key and project ID from
https://www.browserbase.com/dashboard. `BROWSERBASE_BASE_URL` is optional for custom
Browserbase API endpoints. `AGENT_MODEL` defaults to `openai/gpt-5.4-mini` and
may be set to another OpenRouter model ID.

For a separately deployed frontend and backend, set `VITE_AGUI_URL` at frontend
build time and set backend `CORS_ORIGINS` to the frontend's exact origin (or
comma-separated origins). These settings are not needed for same-origin deployment.
