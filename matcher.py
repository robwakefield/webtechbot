"""Public facade for the standalone matcher."""

from typing import Any, Iterable, Mapping

from matcher_matching import Detection, Evidence, match_rules
from matcher_observation import (
    ObservationContext,
    observe_html,
    observe_page,
    observe_playwright_page,
)
from matcher_rules import (
    CACHE_TTL_SECONDS,
    ENTHEC_RULES_BASE_URL,
    EnthecRuleCache,
    Pattern,
    Relation,
    RuleFetchError,
    TechnologyRule,
    load_enthec_rules,
    parse_pattern,
    parse_rule_corpus,
)


def analyze_html(
    source: str,
    rules: Mapping[str, TechnologyRule] | Iterable[TechnologyRule] | Mapping[str, Any],
    *,
    url: str = "",
) -> dict[str, Detection]:
    """Observe static HTML and return technology detections for the supplied rules."""
    return match_rules(rules, observe_html(source, url=url))


__all__ = [
    "CACHE_TTL_SECONDS",
    "ENTHEC_RULES_BASE_URL",
    "Detection",
    "EnthecRuleCache",
    "Evidence",
    "ObservationContext",
    "Pattern",
    "Relation",
    "RuleFetchError",
    "TechnologyRule",
    "analyze_html",
    "load_enthec_rules",
    "match_rules",
    "observe_html",
    "observe_page",
    "observe_playwright_page",
    "parse_pattern",
    "parse_rule_corpus",
]
