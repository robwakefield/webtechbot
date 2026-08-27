"""Focused tests for the standalone matcher."""

import asyncio
import json
import tempfile
import unittest

from matcher import CACHE_TTL_SECONDS, EnthecRuleCache, match_rules, observe_html, observe_page, parse_rule_corpus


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
                return []

        rules = parse_rule_corpus(
            {"Live": {"dom": {"#live": {"text": "live"}}, "js": {"App.version": "9"}, "css": {".live": ""}}}
        )
        observation = await observe_page(Page(), rules)
        self.assertEqual("fake", observation.headers["server"])
        self.assertEqual("cookie", observation.cookies["session"])
        self.assertEqual("Fake CA", observation.cert_issuer)
        self.assertIn("https://fake.test/api", observation.xhr)
        self.assertIn("Live", match_rules(rules, observation))


if __name__ == "__main__":
    unittest.main()
