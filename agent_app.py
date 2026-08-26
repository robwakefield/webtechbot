"""AgentOS configuration and construction."""

import os
from pathlib import Path
from urllib.parse import urlparse

from agno.agent import Agent
from agno.db.sqlite import SqliteDb
from agno.models.openrouter import OpenRouter
from agno.os import AgentOS
from agno.os.interfaces.agui import AGUI

DEFAULT_CORS_ORIGIN = "http://localhost:5173"
DEFAULT_MODEL = "openai/gpt-5.4-mini"
DATA_DIR = Path("data")


def require_environment(name: str) -> str:
    """Return a required environment variable or raise a clear startup error."""
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is required; set it in .env or the process environment.")
    return value


def cors_origins(value: str) -> list[str]:
    """Parse and validate a comma-separated allowlist of browser origins."""
    origins = [origin.strip().rstrip("/") for origin in value.split(",") if origin.strip()]
    if not origins:
        raise RuntimeError("CORS_ORIGINS must contain at least one origin.")
    for origin in origins:
        parsed = urlparse(origin)
        if origin == "*" or parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise RuntimeError("CORS_ORIGINS must be comma-separated http(s) origins, not '*'.")
        if parsed.path or parsed.params or parsed.query or parsed.fragment:
            raise RuntimeError("CORS_ORIGINS entries must be origins without paths or query strings.")
    return origins


def create_agent_os() -> AgentOS:
    """Create the configured AgentOS application services."""
    api_key = require_environment("OPENROUTER_API_KEY")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = SqliteDb(db_file=str(DATA_DIR / "agent.db"))

    agent = Agent(
        name="webtechbot",
        model=OpenRouter(id=os.getenv("AGENT_MODEL", DEFAULT_MODEL), api_key=api_key),
        db=db,
        enable_agentic_memory=True,
        add_memories_to_context=True,
        update_memory_on_run=True,
        add_history_to_context=True,
        num_history_runs=6,
        add_datetime_to_context=True,
        markdown=True,
    )

    return AgentOS(
        id="webtechbot",
        db=db,
        agents=[agent],
        interfaces=[AGUI(agent=agent)],
        cors_allowed_origins=cors_origins(os.getenv("CORS_ORIGINS", DEFAULT_CORS_ORIGIN)),
    )
