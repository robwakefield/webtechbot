"""Focused tests for the standalone matcher."""

import asyncio
import json
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import patch

import agent_app
from analysis_workflow import (
    BrowserbaseSessionConfig,
    TechnologyAnalysisReport,
    URLTechnologyAnalysisInput,
    WORKFLOW_ID,
    collect_technology_detections,
    detections_to_payload,
    preserve_detection_contract,
    report_technology_detections,
    stream_technology_detections,
)
from agno.workflow.types import StepInput, StepOutput
from matcher import (
    CACHE_TTL_SECONDS,
    Detection,
    EnthecRuleCache,
    Evidence,
    match_rules,
    observe_html,
    observe_page,
    parse_rule_corpus,
)


class RuleCacheTests(unittest.TestCase):
    """Exercise fetching, expiry, and offline stale-cache behavior."""

    def test_fresh_cache_expiry_and_stale_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            now = 10_000_000
            calls: list[str] = []

            def first_fetch(url: str) -> str:
                calls.append(url)
                return json.dumps({"Cached": {"html": "cached"}} if url.endswith("_.json") else {})

            cache = EnthecRuleCache(directory, first_fetch, base_url="https://rules", clock=lambda: now)
            self.assertIn("Cached", cache.load())
            self.assertEqual(27, len(calls))

            fresh = EnthecRuleCache(
                directory,
                lambda _: self.fail("fresh data should not fetch"),
                base_url="https://rules",
                clock=lambda: now + CACHE_TTL_SECONDS - 1,
            )
            self.assertIn("Cached", fresh.load())

            refetched_calls: list[str] = []

            def refetch(url: str) -> str:
                refetched_calls.append(url)
                return json.dumps({"Refetched": {"html": "new"}} if url.endswith("_.json") else {})

            expired = EnthecRuleCache(
                directory,
                refetch,
                base_url="https://rules",
                clock=lambda: now + CACHE_TTL_SECONDS + 1,
            )
            self.assertIn("Refetched", expired.load())
            self.assertEqual(27, len(refetched_calls))

            stale = EnthecRuleCache(
                directory,
                lambda _: (_ for _ in ()).throw(OSError("offline")),
                base_url="https://rules",
                clock=lambda: now + 2 * CACHE_TTL_SECONDS + 2,
            )
            self.assertIn("Refetched", stale.load())


class ParsingAndSourceTests(unittest.TestCase):
    """Check corpus normalization and source-only observations."""

    def test_scalar_list_tag_patterns_and_source_observations(self) -> None:
        rules = parse_rule_corpus(
            {
                "Demo": {
                    "html": r"Demo ([0-9.]+)\;confidence:40\;version:\1",
                    "meta": {"generator": ["DemoGen", "Other"]},
                    "dom": {"#app": {"exists": "", "text": "Hello"}},
                }
            }
        )
        pattern = rules["Demo"].patterns["html"][""][0]
        self.assertEqual(40, pattern.confidence)
        self.assertEqual(r"\1", pattern.version)
        self.assertEqual("exists", rules["Demo"].patterns["dom"]["#app"][0].property)

        observation = observe_html(
            '<meta name="generator" content="DemoGen"><div id="app">Hello world</div>'
            '<style>hidden</style><script src="bundle.js">secret()</script>'
        )
        self.assertEqual("DemoGen", observation.meta["generator"])
        self.assertIn("Hello world", observation.visible_text)
        self.assertNotIn("secret", observation.visible_text)
        self.assertEqual(["bundle.js"], observation.script_src)
        self.assertEqual(["secret()"], observation.scripts)
        self.assertIn("Demo", match_rules(rules, observation))


class MatchingTests(unittest.TestCase):
    """Check all practical target families and relationship behavior."""

    def test_practical_targets_version_and_confidence_cap(self) -> None:
        rules = parse_rule_corpus(
            {
                "Everything": {
                    "headers": {"server": "nginx"},
                    "cookies": {"session": "yes"},
                    "dom": {"#app": {"exists": ""}},
                    "dns": {"provider": "cloudflare"},
                    "js": {"React.version": "18"},
                    "html": r"Product ([0-9.]+)\;confidence:40\;version:\1",
                    "text": r"visible\;confidence:70",
                    "css": {".ready": ""},
                    "robots": "User-agent",
                    "probe": {"/health": "ok"},
                    "url": "example",
                    "xhr": "/api/",
                    "meta": {"generator": "Demo"},
                    "scriptSrc": "bundle",
                    "scripts": "inlineToken",
                    "certIssuer": "Lets Encrypt",
                }
            }
        )
        observation = observe_html(
            '<meta name="generator" content="Demo"><div id="app" class="ready">visible</div>'
            '<script src="bundle.js">inlineToken</script> Product 2.4',
            url="https://example.test",
        )
        observation.headers = {"Server": "nginx"}
        observation.cookies = {"session": "yes"}
        observation.dns = {"provider": "Cloudflare"}
        observation.js = {"React": {"version": "18"}}
        observation.robots = "User-agent: *"
        observation.probe = {"/health": "ok"}
        observation.xhr = ["https://example.test/api/items"]
        observation.cert_issuer = "Lets Encrypt"
        detection = match_rules(rules, observation)["Everything"]
        self.assertEqual(100, detection.confidence)
        self.assertEqual("2.4", detection.version)
        self.assertEqual(16, len(detection.evidence))

    def test_wappalyzer_version_templates_support_captures_and_conditionals(self) -> None:
        def version(template: str, value: str) -> str | None:
            rules = parse_rule_corpus(
                {"Product": {"html": rf"Product ([0-9.]+)(?: (beta))?\;version:{template}"}}
            )
            return match_rules(rules, observe_html(value))["Product"].version

        self.assertEqual("v2.0", version(r"v\1", "Product 2.0"))
        self.assertEqual("preview-2.0", version(r"\2?preview-\1:stable-\1", "Product 2.0 beta"))
        self.assertEqual("stable-2.0", version(r"\2?preview-\1:stable-\1", "Product 2.0"))
        self.assertEqual("preview-2.0", version(r"\2?preview-\1", "Product 2.0 beta"))
        self.assertEqual("beta", version(r"\2?:stable-\1", "Product 2.0 beta"))
        self.assertEqual("stable-2.0", version(r"\2?:stable-\1", "Product 2.0"))
        self.assertEqual("beta", version(r"\2?", "Product 2.0 beta"))

    def test_implies_requirements_categories_and_excludes(self) -> None:
        rules = parse_rule_corpus(
            {
                "Core": {"html": "core", "cats": ["cms"], "implies": r"Plugin\;confidence:30", "excludes": "Other"},
                "Plugin": {},
                "NeedsCore": {"html": "needs", "requires": "Core", "requiresCategory": "cms"},
                "Blocked": {"html": "blocked", "requires": "Missing"},
                "Other": {"html": "other"},
            }
        )
        detections = match_rules(rules, observe_html("core needs blocked other"))
        self.assertEqual(30, detections["Plugin"].confidence)
        self.assertTrue(detections["Plugin"].implied)
        self.assertIn("NeedsCore", detections)
        self.assertNotIn("Blocked", detections)
        self.assertNotIn("Other", detections)

    def test_implied_versions_and_orphans_follow_valid_sources(self) -> None:
        rules = parse_rule_corpus(
            {
                "Versioned": {
                    "html": r"Versioned ([0-9.]+)",
                    "implies": r"Plugin\;confidence:30\;version:\1",
                },
                "RequiresMissing": {
                    "html": "requires-missing",
                    "requires": "Missing",
                    "implies": "RequiresOrphan",
                },
                "Excluded": {"html": "excluded", "implies": "ExcludedOrphan"},
                "Blocker": {"html": "blocker", "excludes": "Excluded"},
            }
        )
        detections = match_rules(
            rules,
            observe_html("Versioned 2.4 requires-missing excluded blocker"),
        )
        self.assertEqual(r"\1", rules["Versioned"].implies[0].version)
        self.assertEqual(30, detections["Plugin"].confidence)
        self.assertEqual("2.4", detections["Plugin"].version)
        self.assertNotIn("RequiresMissing", detections)
        self.assertNotIn("RequiresOrphan", detections)
        self.assertNotIn("Excluded", detections)
        self.assertNotIn("ExcludedOrphan", detections)


class PageObservationTests(unittest.IsolatedAsyncioTestCase):
    """Verify the optional duck-typed browser adapter without Playwright installed."""

    async def test_fake_page_adapter(self) -> None:
        class Response:
            async def all_headers(self):
                return {"server": "fake"}

            async def security_details(self):
                return {"issuer": "Fake CA"}

        class Context:
            async def cookies(self):
                return [{"name": "session", "value": "cookie"}]

        class Page:
            url = "https://fake.test"
            context = Context()

            async def content(self):
                return "<html><body>source</body></html>"

            async def response(self):
                return Response()

            async def evaluate(self, script):
                if "matcher:dom" in script:
                    return {"#live": {"exists": True, "text": "live", "attributes": {}}}
                if "matcher:js" in script:
                    return {"App.version": "9"}
                if "matcher:css" in script:
                    return {".live": {"exists": True, "style": "display:block"}}
                if "matcher:resources" in script:
                    return ["https://fake.test/api"]
                if "matcher:auxiliary" in script:
                    return {"robots": "User-agent: *", "probe": {"/health": "ok"}}
                return []

        rules = parse_rule_corpus(
            {
                "Live": {
                    "dom": {"#live": {"text": "live"}},
                    "js": {"App.version": "9"},
                    "css": {".live": ""},
                    "robots": "User-agent",
                    "probe": {"/health": "ok"},
                }
            }
        )
        observation = await observe_page(Page(), rules)
        self.assertEqual("fake", observation.headers["server"])
        self.assertEqual("cookie", observation.cookies["session"])
        self.assertEqual("Fake CA", observation.cert_issuer)
        self.assertEqual("User-agent: *", observation.robots)
        self.assertEqual("ok", observation.probe["/health"])
        self.assertIn("https://fake.test/api", observation.xhr)
        self.assertIn("Live", match_rules(rules, observation))


class AnalysisWorkflowTests(unittest.IsolatedAsyncioTestCase):
    """Verify the standalone workflow's URL, collection, and output contracts."""

    def test_url_schema_rejects_invalid_and_credentialed_urls(self) -> None:
        self.assertEqual("https://example.test/path", URLTechnologyAnalysisInput(url="https://example.test/path").url)
        for url in (
            "example.test",
            "ftp://example.test",
            "https://user@example.test",
            "https://user:pass@example.test",
            "http://localhost",
            "http://service.localhost",
            "http://127.0.0.1",
            "http://10.0.0.1",
            "http://[::1]",
        ):
            with self.assertRaises(ValueError, msg=url):
                URLTechnologyAnalysisInput(url=url)

    def test_payload_conversion_and_report_contract_are_deterministic(self) -> None:
        alpha = Detection("Alpha", confidence=75, version="1.2")
        alpha.add(Evidence("headers", "server", "Alpha", "ignored", 25))
        beta = Detection("beta")
        beta.add(Evidence("meta", "generator", "Beta", "ignored", 50))
        payload = detections_to_payload("https://example.test", {"beta": beta, "Alpha": alpha})

        self.assertEqual(["Alpha", "beta"], [item.technology for item in payload.detections])
        self.assertEqual(100, payload.detections[0].confidence)
        self.assertEqual("Detected version: 1.2.", payload.detections[0].evidence[0])
        report = preserve_detection_contract(
            payload,
            TechnologyAnalysisReport.model_validate(
                {
                    "summary": "Detected technologies.",
                    "findings": [
                        {"technology": "Alpha", "reasoning": "Matched.", "confidence": 1, "evidence": ["invented"]},
                        {"technology": "Invented", "reasoning": "No.", "confidence": 99, "evidence": []},
                    ],
                }
            ),
        )
        self.assertEqual(["Alpha", "beta"], [item.technology for item in report.findings])
        self.assertEqual([100, 50], [item.confidence for item in report.findings])
        self.assertEqual(payload.detections[0].evidence, report.findings[0].evidence)

    async def test_reporting_falls_back_when_model_output_is_truncated(self) -> None:
        class Reporter:
            def run(self, input: str, **kwargs):
                return type("Response", (), {"content": '{"summary":"truncated'})()

        payload = detections_to_payload("https://example.test", {"Alpha": Detection("Alpha", confidence=75)})
        result = await report_technology_detections(
            StepInput(input={}, previous_step_content=payload.model_dump()),
            reporter=Reporter(),
        )

        self.assertEqual("Alpha", result.content["findings"][0]["technology"])
        self.assertEqual(75, result.content["findings"][0]["confidence"])
        self.assertIn("1 technology", result.content["summary"])

    async def test_collection_closes_fake_browser_session_on_success_and_failure(self) -> None:
        class Cache:
            def load_rules(self):
                return parse_rule_corpus({"Fake": {"headers": {"server": "fake"}}})

        class Response:
            async def all_headers(self):
                return {"server": "fake"}

        class Context:
            async def cookies(self):
                return []

        class Page:
            url = "https://fake.test"
            context = Context()

            def __init__(self, fail: bool = False) -> None:
                self.fail = fail
                self.navigation: tuple[str, str, int] | None = None

            async def goto(self, url, *, wait_until, timeout):
                self.navigation = (url, wait_until, timeout)
                if self.fail:
                    raise RuntimeError("navigation failed")
                return Response()

            async def content(self):
                return "<html></html>"

            async def evaluate(self, script):
                return []

        closed: list[Page] = []

        def fake_open(page: Page):
            @asynccontextmanager
            async def session(_):
                try:
                    yield page
                finally:
                    closed.append(page)

            return session

        config = BrowserbaseSessionConfig(api_key="test", project_id="test")
        succeeded = Page()
        result = await collect_technology_detections(
            StepInput(input={"url": "https://fake.test"}),
            browserbase=config,
            rule_cache=Cache(),
            open_page=fake_open(succeeded),
        )
        self.assertEqual(("https://fake.test", "load", 60_000), succeeded.navigation)
        self.assertEqual(["Fake"], [item["technology"] for item in result.content["detections"]])
        self.assertEqual([succeeded], closed)

        failed = Page(fail=True)
        with self.assertRaisesRegex(RuntimeError, "navigation failed"):
            await collect_technology_detections(
                StepInput(input={"url": "https://fake.test"}),
                browserbase=config,
                rule_cache=Cache(),
                open_page=fake_open(failed),
            )
        self.assertEqual([succeeded, failed], closed)

    async def test_collection_streams_lifecycle_events_after_session_cleanup(self) -> None:
        class Cache:
            def load_rules(self):
                return parse_rule_corpus({"Fake": {"html": "fake"}})

        class Page:
            url = "https://fake.test"

            async def goto(self, url, *, wait_until, timeout):
                return None

            async def content(self):
                return "<html>fake</html>"

            async def evaluate(self, script):
                return []

        closed = False

        @asynccontextmanager
        async def fake_open(_):
            nonlocal closed
            try:
                yield Page()
            finally:
                closed = True

        events: list[tuple[str, str | None]] = []
        output: StepOutput | None = None
        original_match = __import__("analysis_workflow").match_rules

        def checked_match(rules, observation):
            self.assertTrue(closed, "matching must start after the browser session closes")
            return original_match(rules, observation)

        with patch("analysis_workflow.match_rules", checked_match):
            async for event in stream_technology_detections(
                StepInput(input={"url": "https://fake.test"}),
                browserbase=BrowserbaseSessionConfig(api_key="test", project_id="test"),
                rule_cache=Cache(),
                open_page=fake_open,
            ):
                if isinstance(event, StepOutput):
                    output = event
                else:
                    events.append((event.event, event.step_name))

        self.assertEqual(
            [
                ("StepStarted", "Open the page"),
                ("StepCompleted", "Open the page"),
                ("StepStarted", "Extract page signals"),
                ("StepCompleted", "Extract page signals"),
                ("StepStarted", "Close Browserbase session"),
                ("StepCompleted", "Close Browserbase session"),
                ("StepStarted", "Match technologies"),
                ("StepCompleted", "Match technologies"),
            ],
            events,
        )
        self.assertIsNotNone(output)
        assert output is not None
        self.assertEqual("Fake", output.content["detections"][0]["technology"])

    def test_agent_os_registers_the_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            data_dir = Path(directory) / "data"
            with (
                patch.dict(
                    "os.environ",
                    {
                        "OPENROUTER_API_KEY": "test-openrouter",
                        "BROWSERBASE_API_KEY": "test-browserbase",
                        "BROWSERBASE_PROJECT_ID": "test-project",
                    },
                    clear=False,
                ),
                patch.object(agent_app, "DATA_DIR", data_dir),
                patch.object(agent_app, "SCREENSHOT_DIR", data_dir / "screenshots"),
            ):
                agent_os = agent_app.create_agent_os()
        self.assertIn(WORKFLOW_ID, [workflow.id for workflow in agent_os.workflows or []])


if __name__ == "__main__":
    unittest.main()
