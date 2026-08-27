"""Observation-to-rule matching, evidence, versions, and relationships."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Iterable, Mapping

from matcher_observation import ObservationContext
from matcher_rules import Pattern, TechnologyRule, coerce_rules


@dataclass
class Evidence:
    """One observation that contributed to a technology detection."""

    target: str
    key: str
    pattern: str
    value: str
    confidence: int


@dataclass
class Detection:
    """A matched technology, its capped confidence, and supporting evidence."""

    name: str
    confidence: int = 0
    version: str | None = None
    evidence: list[Evidence] = field(default_factory=list)
    implied: bool = False

    def add(self, evidence: Evidence, version: str | None = None) -> None:
        """Add evidence while keeping confidence at or below 100."""
        self.evidence.append(evidence)
        self.confidence = min(100, self.confidence + evidence.confidence)
        if self.version is None and version:
            self.version = version


def match_rules(
    rules: Mapping[str, TechnologyRule] | Iterable[TechnologyRule] | Mapping[str, Any],
    observation: ObservationContext,
) -> dict[str, Detection]:
    """Match observations against rules and apply implications, requirements, and excludes."""
    normalized = coerce_rules(rules)
    detections = {
        rule.name: detection
        for rule in normalized.values()
        if (detection := _match_rule(rule, observation)) is not None
    }
    _apply_implications(detections, normalized)
    _apply_constraints(detections, normalized)
    return detections


def _match_rule(rule: TechnologyRule, observation: ObservationContext) -> Detection | None:
    """Evaluate every target pattern in one rule against the available observations."""
    detection = Detection(rule.name)
    for target, keyed_patterns in rule.patterns.items():
        for key, patterns in keyed_patterns.items():
            for pattern in patterns:
                if (match := _match_target(target, key, pattern, observation)) is not None:
                    value, version = match
                    detection.add(Evidence(target, key, pattern.expression, value, pattern.confidence), version)
    return detection if detection.evidence else None


def _match_target(
    target: str, key: str, pattern: Pattern, observation: ObservationContext
) -> tuple[str, str | None] | None:
    """Match one normalized target pattern and return observed value plus interpolated version."""
    if target == "dom":
        return _match_dom(key, pattern, observation)
    if target == "css":
        return _match_css(key, pattern, observation)
    present, values = _target_values(target, key, observation)
    return _match_values(present, values, pattern)


def _target_values(target: str, key: str, observation: ObservationContext) -> tuple[bool, list[str]]:
    """Retrieve target values with presence separate from an empty string value."""
    scalar_targets = {
        "html": observation.html, "text": observation.visible_text or observation.text,
        "url": observation.url, "robots": observation.robots, "certIssuer": observation.cert_issuer,
    }
    if target in scalar_targets:
        value = scalar_targets[target]
        return bool(value), [str(value)] if value else []
    list_targets = {"scriptSrc": observation.script_src, "scripts": observation.scripts, "xhr": observation.xhr}
    if target in list_targets:
        values = [str(value) for value in list_targets[target]]
        return bool(values), values
    maps: dict[str, Mapping[str, Any]] = {
        "headers": observation.headers, "cookies": observation.cookies, "dns": observation.dns,
        "js": observation.js, "meta": observation.meta, "probe": observation.probe,
    }
    mapping = maps.get(target, {})
    if not key:
        values = [str(value) for value in mapping.values()]
        return bool(mapping), values
    found, value = _mapping_value(mapping, key)
    if not found and target == "js":
        found, value = _nested_value(mapping, key)
    return found, [str(value)] if found else []


def _mapping_value(mapping: Mapping[str, Any], key: str) -> tuple[bool, Any]:
    """Look up map keys case-insensitively without losing empty values."""
    for candidate, value in mapping.items():
        if str(candidate).lower() == key.lower():
            return True, value
    return False, None


def _nested_value(mapping: Mapping[str, Any], key: str) -> tuple[bool, Any]:
    """Resolve dot-separated JavaScript property names from nested observation maps."""
    current: Any = mapping
    for part in key.split("."):
        if not isinstance(current, Mapping):
            return False, None
        found, current = _mapping_value(current, part)
        if not found:
            return False, None
    return True, current


def _match_values(
    present: bool, values: Iterable[str], pattern: Pattern
) -> tuple[str, str | None] | None:
    """Match a case-insensitive regex, treating an empty expression as an existence test."""
    if pattern.expression == "":
        return ("", _interpolate(pattern.version, None)) if present else None
    try:
        expression = re.compile(pattern.expression, re.IGNORECASE)
    except re.error:
        return None
    for value in values:
        if found := expression.search(value):
            return value, _interpolate(pattern.version, found)
    return None


def _interpolate(template: str | None, match: re.Match[str] | None) -> str | None:
    """Expand ``\\1`` and ``${1}`` version references from a regex match."""
    if template is None:
        return None

    conditional = re.fullmatch(r"\\(\d+)\?([^:]*)(?::(.*))?", template)
    if conditional:
        group, when_true, when_false = conditional.groups()
        captured = _capture(match, group)
        template = when_true if captured and when_true else (captured if captured else when_false or "")

    def replace(reference: re.Match[str]) -> str:
        return _capture(match, reference.group(1) or reference.group(2))

    return re.sub(r"\\(\d+)|\$\{(\d+)\}", replace, template or "")


def _capture(match: re.Match[str] | None, group: str | None) -> str:
    """Return one optional regex capture without leaking interpolation errors."""
    if match is None or group is None:
        return ""
    try:
        return match.group(int(group)) or ""
    except (IndexError, ValueError):
        return ""


def _match_dom(key: str, pattern: Pattern, observation: ObservationContext) -> tuple[str, str | None] | None:
    """Match a DOM selector's existence, text, HTML, or attribute value."""
    elements = _dom_elements(key, observation)
    if not elements:
        return None
    property = pattern.property or "exists"
    if property == "exists":
        return _match_values(True, [""], pattern)
    values = [value for element in elements for value in _element_values(element, property)]
    return _match_values(bool(values), values, pattern)


def _match_css(key: str, pattern: Pattern, observation: ObservationContext) -> tuple[str, str | None] | None:
    """Match observed computed CSS data or static selector existence."""
    found, value = _mapping_value(observation.css, key)
    if found:
        if isinstance(value, Mapping):
            property = pattern.property or "style"
            if property == "exists":
                return _match_values(bool(value.get("exists", True)), [""], pattern)
            present, property_value = _mapping_value(value, property)
            if not present and property == "style":
                property_value = ";".join(f"{name}:{item}" for name, item in value.items())
                present = bool(property_value)
            return _match_values(present, [str(property_value)] if present else [], pattern)
        return _match_values(True, [str(value)], pattern)
    elements = _dom_elements(key, observation)
    if pattern.property == "exists" or pattern.expression == "":
        return _match_values(bool(elements), [""], pattern)
    return None


def _dom_elements(selector: str, observation: ObservationContext) -> list[dict[str, Any]]:
    """Use browser selector facts when present, otherwise evaluate simple source selectors."""
    found, value = _mapping_value(observation.dom, selector)
    if found:
        if isinstance(value, Mapping):
            return [dict(value)] if value.get("exists", True) else []
        return [{"exists": value}] if value else []
    return [element for element in observation._elements if _simple_selector_matches(selector, element)]


def _element_values(element: Mapping[str, Any], property: str) -> list[str]:
    """Extract a requested DOM property from a source or browser element fact."""
    if property.startswith("attribute:"):
        attributes = element.get("attributes", {})
        found, value = _mapping_value(attributes, property.split(":", 1)[1]) if isinstance(attributes, Mapping) else (False, None)
        return [str(value)] if found else []
    if property == "attributes":
        attributes = element.get("attributes", {})
        return [" ".join(f"{name}={value}" for name, value in attributes.items())] if attributes else []
    found, value = _mapping_value(element, property)
    return [str(value)] if found else []


def _simple_selector_matches(selector: str, element: Mapping[str, Any]) -> bool:
    """Implement a conservative static subset of tag, id, class, and attribute selectors."""
    return any(_one_simple_selector_matches(part.strip(), element) for part in selector.split(","))


def _one_simple_selector_matches(selector: str, element: Mapping[str, Any]) -> bool:
    """Match one simple selector without claiming support for complex CSS combinators."""
    if not selector or any(token in selector for token in (" ", ">", "+", "~", ":")):
        return False
    tag_match = re.match(r"^[a-zA-Z][\w-]*|^\*", selector)
    position = 0
    if tag_match:
        position = tag_match.end()
        if tag_match.group() != "*" and str(element.get("tag", "")).lower() != tag_match.group().lower():
            return False
    attributes = element.get("attributes", {})
    if not isinstance(attributes, Mapping):
        return False
    token = re.compile(r"#([\w-]+)|\.([\w-]+)|\[([^\]]+)\]")
    for found in token.finditer(selector, position):
        if found.start() != position:
            return False
        position = found.end()
        if found.group(1):
            if attributes.get("id") != found.group(1):
                return False
        elif found.group(2):
            if found.group(2) not in str(attributes.get("class", "")).split():
                return False
        elif not _attribute_selector_matches(found.group(3), attributes):
            return False
    return position == len(selector)


def _attribute_selector_matches(expression: str, attributes: Mapping[str, Any]) -> bool:
    """Match a basic CSS attribute selector against parsed source attributes."""
    match = re.match(r"^\s*([\w:-]+)\s*(?:([~|^$*]?=)\s*[\"']?([^\"']*)[\"']?)?\s*$", expression)
    if not match:
        return False
    name, operator, expected = match.groups()
    found, actual = _mapping_value(attributes, name)
    if not found:
        return False
    actual = str(actual)
    if not operator:
        return True
    if operator == "=":
        return actual == expected
    if operator == "*=":
        return expected in actual
    if operator == "^=":
        return actual.startswith(expected)
    if operator == "$=":
        return actual.endswith(expected)
    if operator == "~=":
        return expected in actual.split()
    return actual == expected or actual.startswith(f"{expected}-")


def _apply_implications(detections: dict[str, Detection], rules: Mapping[str, TechnologyRule]) -> None:
    """Expand implied technologies until no newly implied target remains."""
    processed: set[tuple[str, str, int]] = set()
    pending = list(detections)
    while pending:
        source_name = pending.pop(0)
        source = rules.get(source_name)
        if source is None or source_name not in detections:
            continue
        for relation in source.implies:
            token = (source_name, relation.name, relation.confidence)
            if token in processed:
                continue
            processed.add(token)
            target = detections.get(relation.name)
            if target is None:
                target = Detection(relation.name, implied=True)
                detections[relation.name] = target
                pending.append(relation.name)
            version = _relation_version(relation.version, detections[source_name])
            target.add(
                Evidence("implies", source_name, relation.name, source_name, relation.confidence), version
            )


def _relation_version(template: str | None, source: Detection) -> str | None:
    """Interpolate an implied version from the source evidence that matched its rule."""
    if template is None:
        return None
    for evidence in source.evidence:
        if evidence.target == "implies" or not evidence.pattern:
            continue
        try:
            if match := re.search(evidence.pattern, evidence.value, re.IGNORECASE):
                return _interpolate(template, match)
        except re.error:
            continue
    return _interpolate(template, None)


def _apply_constraints(detections: dict[str, Detection], rules: Mapping[str, TechnologyRule]) -> None:
    """Remove detections whose requirements fail or which active rules explicitly exclude."""
    changed = True
    while changed:
        changed = False
        for name in list(detections):
            rule = rules.get(name)
            if rule and not _requirements_met(rule, detections, rules):
                del detections[name]
                changed = True
        excluded: set[str] = set()
        for name in detections:
            rule = rules.get(name)
            if rule:
                excluded.update(relation.name for relation in rule.excludes if relation.name != name)
        for name in excluded.intersection(detections):
            del detections[name]
            changed = True
        for name, detection in list(detections.items()):
            retained = [
                evidence for evidence in detection.evidence
                if evidence.target != "implies" or evidence.key in detections
            ]
            if len(retained) != len(detection.evidence):
                detection.evidence = retained
                detection.confidence = min(100, sum(evidence.confidence for evidence in retained))
                if not retained:
                    del detections[name]
                changed = True


def _requirements_met(
    rule: TechnologyRule, detections: Mapping[str, Detection], rules: Mapping[str, TechnologyRule]
) -> bool:
    """Check named requirements and whether any active detection has a required category."""
    if any(relation.name not in detections for relation in rule.requires):
        return False
    if not rule.requires_category:
        return True
    active_categories: set[str] = set()
    for name in detections:
        active = rules.get(name)
        if active:
            active_categories.update(active.categories)
    return any(relation.name in active_categories for relation in rule.requires_category)
