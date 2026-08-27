"""Standalone Agno workflow for technology analysis of one public URL.

This module owns the workflow contract, Browserbase session lifecycle, matcher
payload conversion, and reporting agent so the chat agent remains independent.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, AsyncContextManager, AsyncIterator, Callable, Protocol
from urllib.parse import urlsplit

from agno.agent import Agent
from agno.db.base import BaseDb
from agno.run.workflow import StepCompletedEvent, StepStartedEvent
from agno.workflow import Step, Workflow
from agno.workflow.types import StepInput, StepOutput
from pydantic import BaseModel, ConfigDict, Field, field_validator

from matcher import Detection, EnthecRuleCache, match_rules, observe_page

WORKFLOW_ID = "url-technology-analysis"
PAGE_TIMEOUT_SECONDS = 60
PAGE_TIMEOUT_MILLISECONDS = PAGE_TIMEOUT_SECONDS * 1000


class URLTechnologyAnalysisInput(BaseModel):
    """The single public URL accepted by the technology-analysis workflow."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str = Field(description="Absolute http or https URL to analyze.")

    @field_validator("url")
    @classmethod
    def validate_public_url(cls, value: str) -> str:
        """Reject non-public absolute HTTP URLs and URLs containing credentials."""
        parsed = urlsplit(value)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
            raise ValueError("url must be an absolute http or https URL")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("url must not contain credentials")
        hostname = parsed.hostname.rstrip(".").casefold()
        if hostname == "localhost" or hostname.endswith(".localhost"):
            raise ValueError("url must use a public hostname")
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            address = None
        if address is not None and not address.is_global:
            raise ValueError("url must use a public IP address")
        try:
            _ = parsed.port
        except ValueError as error:
            raise ValueError("url must contain a valid port") from error
        return value


class TechnologyFinding(BaseModel):
    """One technology detected by the matcher and described by the reporting agent."""

    model_config = ConfigDict(extra="forbid")

    technology: str
    reasoning: str
    confidence: int = Field(ge=0, le=100)
    evidence: list[str]


class TechnologyAnalysisReport(BaseModel):
    """Structured workflow result returned in ``WorkflowCompleted.content``."""

    model_config = ConfigDict(extra="forbid")

    summary: str
    findings: list[TechnologyFinding]


class TechnologyNarrativeFinding(BaseModel):
    """One compact model-authored explanation keyed to a matcher detection."""

    model_config = ConfigDict(extra="forbid")

    technology: str
    reasoning: str = Field(max_length=240)


class TechnologyAnalysisNarrative(BaseModel):
    """Compact model output enriched with deterministic confidence and evidence later."""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(max_length=500)
    findings: list[TechnologyNarrativeFinding]


class DetectionPayload(BaseModel):
    """Compact matcher facts supplied to the reporting agent."""

    model_config = ConfigDict(extra="forbid")

    url: str
    detections: list[TechnologyFinding]


@dataclass(frozen=True)
class BrowserbaseSessionConfig:
    """Credentials and endpoint needed to create one short-lived Browserbase session."""

    api_key: str
    project_id: str
    base_url: str | None = None


class RuleLoader(Protocol):
    """The cache interface used by the collection stage."""

    def load_rules(self) -> dict[str, Any]:
        """Return normalized Enthec technology rules."""
        ...


class ReportingAgent(Protocol):
    """The narrow reporting-agent interface used by the reporting stage."""

    def run(self, input: str, **kwargs: Any) -> Any:
        """Produce a structured report from compact detector facts."""
        ...


BrowserPageFactory = Callable[[BrowserbaseSessionConfig], AsyncContextManager[Any]]


def create_url_technology_analysis_workflow(
    *,
    db: BaseDb,
    model: Any,
    browserbase: BrowserbaseSessionConfig,
    cache_dir: str,
) -> Workflow:
    """Build the registered workflow with deterministic collection then reporting stages."""
    rule_cache = EnthecRuleCache(cache_dir)
    reporter = Agent(
        name="technology-analysis-reporter",
        model=model,
        output_schema=TechnologyAnalysisNarrative,
        parse_response=True,
        structured_outputs=True,
        instructions=[
            "Report only the supplied matcher detections.",
            "Create one finding for each supplied detection, preserving its exact technology name.",
            "Write at most one short sentence of reasoning per finding.",
            "Do not infer technologies, versions, or evidence beyond the supplied detector facts.",
            "Keep the summary and reasoning concise.",
        ],
    )

    async def collect(step_input: StepInput) -> AsyncIterator[StepStartedEvent | StepCompletedEvent | StepOutput]:
        """Stream deterministic browser lifecycle events and the matcher result."""
        async for event in stream_technology_detections(
            step_input, browserbase=browserbase, rule_cache=rule_cache
        ):
            yield event

    async def report(step_input: StepInput) -> StepOutput:
        """Turn detector facts into the final normalized structured report."""
        return await report_technology_detections(step_input, reporter=reporter)

    return Workflow(
        id=WORKFLOW_ID,
        name="URL Technology Analysis",
        db=db,
        input_schema=URLTechnologyAnalysisInput,
        stream_events=True,
        steps=[
            Step(name="Collect technology detections", executor=collect, max_retries=0),
            Step(name="Report technology detections", executor=report, max_retries=0),
        ],
    )


async def collect_technology_detections(
    step_input: StepInput,
    *,
    browserbase: BrowserbaseSessionConfig,
    rule_cache: RuleLoader,
    open_page: BrowserPageFactory | None = None,
) -> StepOutput:
    """Collect browser facts, release the session, then match Enthec rules in process."""
    output: StepOutput | None = None
    async for event in stream_technology_detections(
        step_input,
        browserbase=browserbase,
        rule_cache=rule_cache,
        open_page=open_page,
    ):
        if isinstance(event, StepOutput):
            output = event
    if output is None:
        raise RuntimeError("technology collection completed without a result")
    return output


async def stream_technology_detections(
    step_input: StepInput,
    *,
    browserbase: BrowserbaseSessionConfig,
    rule_cache: RuleLoader,
    open_page: BrowserPageFactory | None = None,
) -> AsyncIterator[StepStartedEvent | StepCompletedEvent | StepOutput]:
    """Stream safe lifecycle events while collecting and matching browser observations."""
    request = _analysis_input(step_input.input)
    factory = open_page or _open_browserbase_page
    yield StepStartedEvent(step_name="Open the page")
    async with factory(browserbase) as page:
        response = await page.goto(request.url, wait_until="load", timeout=PAGE_TIMEOUT_MILLISECONDS)
        yield StepCompletedEvent(step_name="Open the page")
        yield StepStartedEvent(step_name="Extract page signals")
        rules = await asyncio.to_thread(rule_cache.load_rules)
        observation = await observe_page(page, rules, response=response)
        yield StepCompletedEvent(step_name="Extract page signals")
        yield StepStartedEvent(step_name="Close Browserbase session")

    yield StepCompletedEvent(step_name="Close Browserbase session")
    yield StepStartedEvent(step_name="Match technologies")
    detections = await asyncio.to_thread(match_rules, rules, observation)
    yield StepCompletedEvent(step_name="Match technologies")
    yield StepOutput(content=detections_to_payload(request.url, detections).model_dump())


async def report_technology_detections(step_input: StepInput, *, reporter: ReportingAgent) -> StepOutput:
    """Run the reporting agent and enforce the matcher-owned finding contract."""
    payload = DetectionPayload.model_validate(step_input.previous_step_content)
    response = await asyncio.to_thread(reporter.run, _reporting_prompt(payload))
    try:
        report = _coerce_narrative(getattr(response, "content", response))
    except (ValueError, TypeError, json.JSONDecodeError):
        report = TechnologyAnalysisNarrative(summary="", findings=[])
    return StepOutput(content=preserve_detection_contract(payload, report).model_dump(mode="json"))


def detections_to_payload(url: str, detections: dict[str, Detection]) -> DetectionPayload:
    """Convert matcher detections into a stable, compact, LLM-safe reporting payload."""
    findings = [
        TechnologyFinding(
            technology=name,
            reasoning="",
            confidence=detection.confidence,
            evidence=_detection_evidence(detection),
        )
        for name, detection in sorted(detections.items(), key=lambda item: (item[0].casefold(), item[0]))
    ]
    return DetectionPayload(url=url, detections=findings)


def preserve_detection_contract(
    payload: DetectionPayload,
    report: TechnologyAnalysisReport | TechnologyAnalysisNarrative,
) -> TechnologyAnalysisReport:
    """Discard invented findings while retaining matcher confidence and evidence exactly."""
    reported = {finding.technology: finding for finding in report.findings}
    findings = [
        TechnologyFinding(
            technology=detection.technology,
            reasoning=_reasoning(reported.get(detection.technology)),
            confidence=detection.confidence,
            evidence=detection.evidence,
        )
        for detection in payload.detections
    ]
    return TechnologyAnalysisReport(summary=_summary(report.summary, payload), findings=findings)


@asynccontextmanager
async def _open_browserbase_page(config: BrowserbaseSessionConfig):
    """Create a fresh CDP page and always release its Browserbase session."""
    from browserbase import AsyncBrowserbase
    from playwright.async_api import async_playwright

    client_args = {"api_key": config.api_key}
    if config.base_url:
        client_args["base_url"] = config.base_url
    client = AsyncBrowserbase(**client_args)
    session: Any = None
    playwright: Any = None
    browser: Any = None
    try:
        session = await client.sessions.create(
            project_id=config.project_id,
            api_timeout=PAGE_TIMEOUT_SECONDS,
        )
        playwright = await async_playwright().start()
        browser = await playwright.chromium.connect_over_cdp(session.connect_url)
        context = browser.contexts[0]
        page = context.pages[0] if context.pages else await context.new_page()
        yield page
    finally:
        await _close_browserbase_resources(client, session, browser, playwright, config.project_id)


async def _close_browserbase_resources(
    client: Any,
    session: Any,
    browser: Any,
    playwright: Any,
    project_id: str,
) -> None:
    """Close local CDP resources and request remote session release without masking failures."""
    with contextlib.suppress(Exception):
        if browser is not None:
            await browser.close()
    with contextlib.suppress(Exception):
        if playwright is not None:
            await playwright.stop()
    with contextlib.suppress(Exception):
        if session is not None:
            await client.sessions.update(session.id, status="REQUEST_RELEASE", project_id=project_id)
    with contextlib.suppress(Exception):
        await client.close()


def _analysis_input(value: Any) -> URLTechnologyAnalysisInput:
    """Normalize a workflow step input to the public request schema."""
    if isinstance(value, URLTechnologyAnalysisInput):
        return value
    return URLTechnologyAnalysisInput.model_validate(value)


def _detection_evidence(detection: Detection) -> list[str]:
    """Produce concise rule-match evidence without passing raw page source to the LLM."""
    evidence = []
    if detection.version:
        evidence.append(f"Detected version: {_compact(detection.version, 80)}.")
    for item in sorted(
        detection.evidence,
        key=lambda item: (item.target, item.key, item.pattern, item.confidence),
    ):
        location = f"{item.target} '{_compact(item.key, 80)}'" if item.key else item.target
        rule = _compact(item.pattern, 120) or "existence"
        evidence.append(f"{location} matched rule '{rule}' ({item.confidence}% signal).")
    return evidence


def _compact(value: str, limit: int) -> str:
    """Normalize untrusted matcher strings to a bounded single-line description."""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _reporting_prompt(payload: DetectionPayload) -> str:
    """Serialize only compact matcher facts for the reporting model."""
    return json.dumps(payload.model_dump(), ensure_ascii=True, separators=(",", ":"))


def _coerce_narrative(value: Any) -> TechnologyAnalysisNarrative:
    """Accept Agno's parsed model, mapping, or JSON-string narrative content."""
    if isinstance(value, str):
        value = json.loads(value)
    return TechnologyAnalysisNarrative.model_validate(value)


def _reasoning(finding: TechnologyFinding | None) -> str:
    """Keep a matching agent rationale or use a deterministic empty-detection fallback."""
    if finding and (reasoning := _compact(finding.reasoning, 500)):
        return reasoning
    return "Detected by the supplied Enthec matcher evidence."


def _summary(summary: str, payload: DetectionPayload) -> str:
    """Keep a concise model summary or provide a deterministic report fallback."""
    if normalized := _compact(summary, 500):
        return normalized
    noun = "technology" if len(payload.detections) == 1 else "technologies"
    return f"The matcher detected {len(payload.detections)} {noun} on {payload.url}."
