"""AgentOS configuration and construction."""

import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from agno.agent import Agent
from agno.db.sqlite import SqliteDb
from agno.models.openrouter import OpenRouter
from agno.os import AgentOS
from agno.os.interfaces.agui import AGUI
from agno.tools.browserbase import BrowserbaseTools

from analysis_workflow import BrowserbaseSessionConfig, create_url_technology_analysis_workflow

DEFAULT_CORS_ORIGIN = "http://localhost:5173"
DEFAULT_MODEL = "openai/gpt-5.4-mini"
DATA_DIR = Path(__file__).resolve().parent / "data"
SCREENSHOT_DIR = DATA_DIR / "screenshots"
SCREENSHOT_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\.png")


class SafeBrowserbaseTools(BrowserbaseTools):
    """Browserbase tools that write screenshots only to the managed directory."""

    def __init__(self, screenshot_dir: Path, **kwargs: object) -> None:
        self.screenshot_dir = screenshot_dir.resolve()
        super().__init__(**kwargs)

    def _screenshot_path(self, path: str) -> str:
        """Validate a new PNG path within the managed screenshot directory."""
        candidate = Path(path)
        destination = candidate.resolve() if candidate.is_absolute() else (self.screenshot_dir / candidate).resolve()
        if (
            destination.parent != self.screenshot_dir
            or not SCREENSHOT_FILENAME.fullmatch(destination.name)
            or destination.exists()
            or destination.is_symlink()
        ):
            raise ValueError("Screenshot paths must be new safe .png files in the managed screenshot directory.")
        return str(destination)

    def navigate_to(self, url: str) -> str:
        """Navigate after the page DOM is available using the managed session."""
        try:
            self._initialize_browser()
            if self._page:
                self._page.goto(url, wait_until="domcontentloaded")
            return json.dumps({"status": "complete", "title": self._page.title() if self._page else "", "url": url})
        except Exception:
            self._cleanup()
            raise

    async def anavigate_to(self, url: str) -> str:
        """Navigate asynchronously after the page DOM is available."""
        try:
            await self._ainitialize_browser()
            if self._async_page:
                await self._async_page.goto(url, wait_until="domcontentloaded")
            title = await self._async_page.title() if self._async_page else ""
            return json.dumps({"status": "complete", "title": title, "url": url})
        except Exception:
            await self._acleanup()
            raise

    def screenshot(self, path: str) -> str:
        """Capture the current desktop viewport at a validated managed path."""
        return super().screenshot(self._screenshot_path(path), full_page=False)

    async def ascreenshot(self, path: str) -> str:
        """Capture the current desktop viewport asynchronously."""
        return await super().ascreenshot(self._screenshot_path(path), full_page=False)

    def get_page_content(self) -> str:
        """Get content from the managed Browserbase session."""
        return super().get_page_content()

    async def aget_page_content(self) -> str:
        """Get content asynchronously from the managed Browserbase session."""
        return await super().aget_page_content()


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
    browserbase_api_key = require_environment("BROWSERBASE_API_KEY")
    browserbase_project_id = require_environment("BROWSERBASE_PROJECT_ID")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
    db = SqliteDb(db_file=str(DATA_DIR / "agent.db"))
    model_id = os.getenv("AGENT_MODEL", DEFAULT_MODEL)

    agent = Agent(
        name="webtechbot",
        model=OpenRouter(id=model_id, api_key=api_key),
        db=db,
        tools=[
            SafeBrowserbaseTools(
                screenshot_dir=SCREENSHOT_DIR,
                api_key=browserbase_api_key,
                project_id=browserbase_project_id,
                base_url=os.getenv("BROWSERBASE_BASE_URL", "").strip() or None,
            )
        ],
        enable_agentic_memory=True,
        add_memories_to_context=True,
        update_memory_on_run=True,
        add_history_to_context=True,
        num_history_runs=6,
        add_datetime_to_context=True,
        markdown=True,
        instructions=[
            "For screenshots, use a unique safe PNG path in "
            f"{SCREENSHOT_DIR} with a filename containing only letters, numbers, hyphens, or underscores.",
            "After a successful screenshot, include exactly one Markdown image using "
            "/screenshots/<filename> in the final response. Never expose the local path.",
        ],
    )
    technology_workflow = create_url_technology_analysis_workflow(
        db=db,
        model=OpenRouter(id=model_id, api_key=api_key),
        browserbase=BrowserbaseSessionConfig(
            api_key=browserbase_api_key,
            project_id=browserbase_project_id,
            base_url=os.getenv("BROWSERBASE_BASE_URL", "").strip() or None,
        ),
        cache_dir=str(DATA_DIR / "enthec-rules"),
    )

    return AgentOS(
        id="webtechbot",
        db=db,
        agents=[agent],
        workflows=[technology_workflow],
        interfaces=[AGUI(agent=agent)],
        cors_allowed_origins=cors_origins(os.getenv("CORS_ORIGINS", DEFAULT_CORS_ORIGIN)),
    )
