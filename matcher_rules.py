"""Rule-domain models, Enthec cache loading, and corpus normalization."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.request import urlopen


ENTHEC_RULES_BASE_URL = (
    "https://raw.githubusercontent.com/enthec/webappanalyzer/main/src/technologies"
)
CACHE_TTL_SECONDS = 30 * 24 * 60 * 60
_SHARDS = ("_", *"abcdefghijklmnopqrstuvwxyz")
_TARGETS = {
    "headers", "cookies", "dom", "dns", "js", "html", "text", "css", "robots",
    "probe", "url", "xhr", "meta", "scriptSrc", "scripts", "certIssuer",
}
_KEYED_TARGETS = {"headers", "cookies", "dns", "js", "meta", "probe"}


class RuleFetchError(RuntimeError):
    """Raised when a rule shard cannot be fetched and no usable cache exists."""


@dataclass(frozen=True)
class Pattern:
    """A regular-expression pattern and its optional Enthec metadata."""

    expression: str
    confidence: int = 100
    version: str | None = None
    property: str | None = None


@dataclass(frozen=True)
class Relation:
    """A relationship from one technology to another technology or category."""

    name: str
    confidence: int = 100
    version: str | None = None


@dataclass
class TechnologyRule:
    """A normalized technology rule from an Enthec shard."""

    name: str
    patterns: dict[str, dict[str, tuple[Pattern, ...]]] = field(default_factory=dict)
    categories: tuple[str, ...] = ()
    implies: tuple[Relation, ...] = ()
    requires: tuple[Relation, ...] = ()
    requires_category: tuple[Relation, ...] = ()
    excludes: tuple[Relation, ...] = ()


class EnthecRuleCache:
    """Load Enthec's sharded rules into a caller-owned, 30-day disk cache."""

    def __init__(
        self,
        cache_dir: str | os.PathLike[str],
        fetch: Callable[[str], Any] | None = None,
        *,
        base_url: str = ENTHEC_RULES_BASE_URL,
        ttl_seconds: int = CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Configure cache storage and an optional one-argument HTTP fetch callable."""
        self.cache_dir = Path(cache_dir)
        self.fetch = fetch or _default_fetch
        self.base_url = base_url.rstrip("/")
        self.ttl_seconds = ttl_seconds
        self.clock = clock

    def load(self) -> dict[str, Any]:
        """Return all shard mappings, using stale data only when refresh fails."""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        corpus: dict[str, Any] = {}
        failures: list[str] = []
        for shard in _SHARDS:
            path = self.cache_dir / f"{shard}.json"
            cached = _read_json_mapping(path)
            fresh = cached is not None and self._is_fresh(path)
            if fresh:
                corpus.update(cached or {})
                continue
            try:
                fetched = _coerce_json_mapping(self.fetch(f"{self.base_url}/{shard}.json"))
                _atomic_write_json(path, fetched, self.clock())
                corpus.update(fetched)
            except Exception as error:  # A stale cache is deliberately usable offline.
                if cached is not None:
                    corpus.update(cached)
                else:
                    failures.append(f"{shard}.json: {error}")
        if failures:
            raise RuleFetchError("unable to load rule shards: " + "; ".join(failures))
        return corpus

    def load_rules(self) -> dict[str, TechnologyRule]:
        """Load and normalize all cached or fetched technology rules."""
        return parse_rule_corpus(self.load())

    def _is_fresh(self, path: Path) -> bool:
        """Check whether one cache file is younger than the configured TTL."""
        try:
            return self.clock() - path.stat().st_mtime < self.ttl_seconds
        except OSError:
            return False


def load_enthec_rules(
    cache_dir: str | os.PathLike[str],
    fetch: Callable[[str], Any] | None = None,
    *,
    base_url: str = ENTHEC_RULES_BASE_URL,
) -> dict[str, TechnologyRule]:
    """Fetch or cache Enthec shard rules and return normalized technology rules."""
    return EnthecRuleCache(cache_dir, fetch, base_url=base_url).load_rules()


def parse_pattern(value: Any, *, property: str | None = None) -> Pattern | None:
    """Normalize a scalar or mapping pattern, including confidence and version metadata."""
    if isinstance(value, Mapping):
        expression = value.get("pattern", value.get("regex", value.get("value")))
        if expression is None:
            return None
        return Pattern(
            str(expression),
            _as_confidence(value.get("confidence", 100)),
            None if value.get("version") is None else str(value["version"]),
            property,
        )
    if value is None:
        return None
    parts = str(value).split(r"\;")
    expression, confidence, version = parts[0], 100, None
    for part in parts[1:]:
        key, separator, metadata = part.partition(":")
        if separator and key == "confidence":
            confidence = _as_confidence(metadata)
        elif separator and key == "version":
            version = metadata
    return Pattern(expression, confidence, version, property)


def parse_rule_corpus(corpus: Mapping[str, Any]) -> dict[str, TechnologyRule]:
    """Normalize Enthec-style rule maps, accepting scalar, list, and map patterns."""
    source = corpus.get("technologies", corpus)
    if not isinstance(source, Mapping):
        return {}
    rules: dict[str, TechnologyRule] = {}
    for name, definition in source.items():
        if not isinstance(definition, Mapping):
            continue
        patterns: dict[str, dict[str, tuple[Pattern, ...]]] = {}
        for target in _TARGETS:
            raw = _rule_value(definition, target)
            if raw is not None and (normalized := _normalize_target(target, raw)):
                patterns[target] = normalized
        rules[str(name)] = TechnologyRule(
            name=str(name),
            patterns=patterns,
            categories=tuple(str(item) for item in _as_list(_rule_value(definition, "cats", "categories"))),
            implies=_normalize_relations(_rule_value(definition, "implies")),
            requires=_normalize_relations(_rule_value(definition, "requires")),
            requires_category=_normalize_relations(
                _rule_value(definition, "requiresCategory", "requires_category")
            ),
            excludes=_normalize_relations(_rule_value(definition, "excludes")),
        )
    return rules


def coerce_rules(
    rules: Mapping[str, TechnologyRule] | Mapping[str, Any] | Iterable[TechnologyRule],
) -> dict[str, TechnologyRule]:
    """Accept normalized rule objects, sequences, or a raw rule corpus."""
    if isinstance(rules, Mapping):
        if all(isinstance(value, TechnologyRule) for value in rules.values()):
            return {str(name): value for name, value in rules.items()}
        return parse_rule_corpus({str(name): value for name, value in rules.items()})
    return {rule.name: rule for rule in rules if isinstance(rule, TechnologyRule)}


def _default_fetch(url: str) -> bytes:
    """Fetch one JSON shard with the standard library when no fetcher is injected."""
    with urlopen(url, timeout=20) as response:  # nosec B310 - fixed HTTPS default, caller can inject.
        return response.read()


def _read_json_mapping(path: Path) -> dict[str, Any] | None:
    """Read a valid JSON mapping or report an unusable cache entry."""
    try:
        return _coerce_json_mapping(path.read_bytes())
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return None


def _coerce_json_mapping(value: Any) -> dict[str, Any]:
    """Convert common HTTP payload shapes into a JSON object."""
    if hasattr(value, "read"):
        value = value.read()
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, Mapping):
        raise ValueError("rule shard is not a JSON object")
    return dict(value)


def _atomic_write_json(path: Path, payload: Mapping[str, Any], timestamp: float) -> None:
    """Atomically replace one cache shard so interrupted writes cannot corrupt it."""
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        os.utime(path, (timestamp, timestamp))
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _rule_value(definition: Mapping[str, Any], *names: str) -> Any:
    """Find a rule field while tolerating case and underscore variations."""
    wanted = {name.replace("_", "").lower() for name in names}
    for key, value in definition.items():
        if str(key).replace("_", "").lower() in wanted:
            return value
    return None


def _as_list(value: Any) -> list[Any]:
    """Return scalar values as a one-item list and mappings as one relationship item."""
    if value is None:
        return []
    if isinstance(value, (str, bytes, Mapping)):
        return [value]
    if isinstance(value, Sequence):
        return list(value)
    return [value]


def _as_confidence(value: Any) -> int:
    """Coerce confidence metadata into the supported 0--100 range."""
    try:
        return max(0, min(100, int(float(str(value)))))
    except (TypeError, ValueError):
        return 100


def _patterns(value: Any, property: str | None = None) -> tuple[Pattern, ...]:
    """Normalize a scalar or list of scalar patterns."""
    return tuple(
        pattern for candidate in _as_list(value) if (pattern := parse_pattern(candidate, property=property))
    )


def _normalize_target(target: str, raw: Any) -> dict[str, tuple[Pattern, ...]]:
    """Normalize a target field while retaining map keys such as header names."""
    if target == "dom":
        return _normalize_dom(raw)
    if target == "css":
        return _normalize_css(raw)
    if target in _KEYED_TARGETS and isinstance(raw, Mapping):
        return {str(key): patterns for key, value in raw.items() if (patterns := _patterns(value))}
    if isinstance(raw, Mapping) and not {"pattern", "regex", "value"}.intersection(raw):
        patterns = tuple(pattern for value in raw.values() for pattern in _patterns(value))
    else:
        patterns = _patterns(raw)
    return {"": patterns} if patterns else {}


def _normalize_dom(raw: Any) -> dict[str, tuple[Pattern, ...]]:
    """Normalize DOM selectors and selector property checks into patterns."""
    if not isinstance(raw, Mapping):
        return {"": _patterns(raw)} if _patterns(raw) else {}
    normalized: dict[str, tuple[Pattern, ...]] = {}
    for selector, checks in raw.items():
        entries: list[Pattern] = []
        if isinstance(checks, Mapping) and not {"pattern", "regex", "value"}.intersection(checks):
            for property, value in checks.items():
                if property == "attributes" and isinstance(value, Mapping):
                    for attribute, attribute_pattern in value.items():
                        entries.extend(_patterns(attribute_pattern, f"attribute:{attribute}"))
                else:
                    entries.extend(_patterns(value, str(property)))
        else:
            entries.extend(_patterns(checks, "exists"))
        if entries:
            normalized[str(selector)] = tuple(entries)
    return normalized


def _normalize_css(raw: Any) -> dict[str, tuple[Pattern, ...]]:
    """Normalize CSS selector checks, including optional computed-style properties."""
    if not isinstance(raw, Mapping):
        return {"": _patterns(raw)} if _patterns(raw) else {}
    normalized: dict[str, tuple[Pattern, ...]] = {}
    for selector, checks in raw.items():
        if isinstance(checks, Mapping) and not {"pattern", "regex", "value"}.intersection(checks):
            entries = tuple(
                pattern for property, value in checks.items() for pattern in _patterns(value, str(property))
            )
        else:
            entries = _patterns(checks, "exists" if checks == "" else "style")
        if entries:
            normalized[str(selector)] = entries
    return normalized


def _normalize_relations(value: Any) -> tuple[Relation, ...]:
    """Normalize scalar or list relationship declarations and their confidence metadata."""
    relations: list[Relation] = []
    for item in _as_list(value):
        if isinstance(item, Mapping):
            name = item.get("name", item.get("value", item.get("pattern")))
            if name is not None:
                version = item.get("version")
                relations.append(
                    Relation(
                        str(name),
                        _as_confidence(item.get("confidence", 100)),
                        None if version is None else str(version),
                    )
                )
            continue
        pattern = parse_pattern(item)
        if pattern and pattern.expression:
            relations.append(Relation(pattern.expression, pattern.confidence, pattern.version))
    return tuple(relations)
