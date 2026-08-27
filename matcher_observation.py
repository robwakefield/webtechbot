"""Static HTML and duck-typed browser-page observation collection."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from html.parser import HTMLParser
import inspect
import json
from typing import Any, Mapping, Sequence

from matcher_rules import TechnologyRule, coerce_rules


@dataclass
class ObservationContext:
    """Facts collected from source HTML, a browser page, or caller-provided probes."""

    url: str = ""
    html: str = ""
    visible_text: str = ""
    text: str = ""
    headers: dict[str, str] = field(default_factory=dict)
    cookies: dict[str, str] = field(default_factory=dict)
    dom: dict[str, Any] = field(default_factory=dict)
    dns: dict[str, Any] = field(default_factory=dict)
    js: dict[str, Any] = field(default_factory=dict)
    css: dict[str, Any] = field(default_factory=dict)
    robots: str = ""
    probe: dict[str, Any] = field(default_factory=dict)
    xhr: list[str] = field(default_factory=list)
    meta: dict[str, str] = field(default_factory=dict)
    script_src: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)
    cert_issuer: str = ""
    _elements: list[dict[str, Any]] = field(default_factory=list, repr=False)


def observe_html(source: str, *, url: str = "") -> ObservationContext:
    """Parse HTML into visible text, metadata, scripts, and basic static DOM signals."""
    parser = _SourceParser()
    parser.feed(source)
    parser.close()
    visible_text = " ".join("".join(parser.visible).split())
    return ObservationContext(
        url=url,
        html=source,
        visible_text=visible_text,
        text=visible_text,
        meta=parser.meta,
        script_src=parser.script_src,
        scripts=parser.scripts,
        _elements=parser.elements,
    )


async def observe_page(
    page: Any,
    rules: Mapping[str, TechnologyRule] | Sequence[TechnologyRule] = (),
    *,
    response: Any = None,
) -> ObservationContext:
    """Collect observations, including headers from an optional navigation response."""
    normalized_rules = coerce_rules(rules)
    selectors = _requested_keys(normalized_rules, "dom")
    js_keys = _requested_keys(normalized_rules, "js")
    css_selectors = _requested_keys(normalized_rules, "css")
    probe_paths = [path for path in _requested_keys(normalized_rules, "probe") if _safe_probe_path(path)]
    needs_robots = any(rule.patterns.get("robots") for rule in normalized_rules.values())
    results = await asyncio.gather(
        _page_content(page), _page_url(page), _page_headers_and_certificate(page, response), _page_cookies(page),
        _page_resources(page), _evaluate(page, _dom_script(selectors)) if selectors else _empty_async(),
        _evaluate(page, _js_script(js_keys)) if js_keys else _empty_async(),
        _evaluate(page, _css_script(css_selectors)) if css_selectors else _empty_async(),
        _evaluate(page, _auxiliary_fetch_script(probe_paths, needs_robots))
        if probe_paths or needs_robots else _empty_async(),
        return_exceptions=True,
    )
    content, url, header_data, cookies, resources, dom, js, css, auxiliary = (
        "" if isinstance(value, Exception) else value for value in results
    )
    headers, cert_issuer = header_data if isinstance(header_data, tuple) else ({}, "")
    observation = observe_html(str(content or ""), url=str(url or ""))
    observation.headers.update(_string_mapping(headers))
    observation.cookies.update(_cookie_mapping(cookies))
    observation.xhr.extend(_string_list(resources))
    if isinstance(dom, Mapping):
        observation.dom.update(dict(dom))
    if isinstance(js, Mapping):
        observation.js.update(dict(js))
    if isinstance(css, Mapping):
        observation.css.update(dict(css))
    if isinstance(auxiliary, Mapping):
        observation.robots = str(auxiliary.get("robots") or "")
        probes = auxiliary.get("probe")
        if isinstance(probes, Mapping):
            observation.probe.update(_string_mapping(probes))
    observation.cert_issuer = str(cert_issuer or "")
    return observation


async def observe_playwright_page(
    page: Any,
    rules: Mapping[str, TechnologyRule] | Sequence[TechnologyRule] = (),
    *,
    response: Any = None,
) -> ObservationContext:
    """Alias for :func:`observe_page` for callers naming the page implementation."""
    return await observe_page(page, rules, response=response)


class _SourceParser(HTMLParser):
    """Collect source-level facts without executing document scripts."""

    _VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.visible: list[str] = []
        self.meta: dict[str, str] = {}
        self.script_src: list[str] = []
        self.scripts: list[str] = []
        self.elements: list[dict[str, Any]] = []
        self._stack: list[dict[str, Any]] = []
        self._hidden_depth = 0
        self._script_chunks: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attributes = {str(key).lower(): "" if value is None else str(value) for key, value in attrs}
        element = {"tag": tag, "attributes": attributes, "text": ""}
        self.elements.append(element)
        if tag == "meta":
            key = attributes.get("name") or attributes.get("property") or attributes.get("http-equiv")
            if key:
                self.meta[key.lower()] = attributes.get("content", "")
        if tag == "script":
            if "src" in attributes:
                self.script_src.append(attributes["src"])
            self._script_chunks = []
        if tag in {"script", "style"}:
            self._hidden_depth += 1
        if tag not in self._VOID_TAGS:
            self._stack.append(element)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in self._VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "script" and self._script_chunks is not None:
            script = "".join(self._script_chunks)
            if script:
                self.scripts.append(script)
            self._script_chunks = None
        if tag in {"script", "style"} and self._hidden_depth:
            self._hidden_depth -= 1
        for index in range(len(self._stack) - 1, -1, -1):
            if self._stack[index]["tag"] == tag:
                del self._stack[index:]
                break

    def handle_data(self, data: str) -> None:
        if self._script_chunks is not None:
            self._script_chunks.append(data)
        if self._hidden_depth:
            return
        self.visible.append(data)
        for element in self._stack:
            element["text"] += data


def _requested_keys(rules: Mapping[str, TechnologyRule], target: str) -> list[str]:
    """Collect map keys that browser observation needs to query."""
    return list({key for rule in rules.values() for key in rule.patterns.get(target, {}) if key})


async def _empty_async() -> Any:
    """Provide a gather-compatible empty browser observation task."""
    return None


async def _await_value(value: Any) -> Any:
    """Await a value only when the duck-typed page API returned an awaitable."""
    return await value if inspect.isawaitable(value) else value


async def _attribute_value(object_: Any, name: str) -> Any:
    """Read a page attribute, calling it when it is a zero-argument method."""
    value = getattr(object_, name, None)
    return await _await_value(value() if callable(value) else value)


async def _page_content(page: Any) -> str:
    """Read page content when the page API exposes it."""
    return str(await _attribute_value(page, "content") or "")


async def _page_url(page: Any) -> str:
    """Read a URL property or zero-argument URL method from a page-like object."""
    return str(await _attribute_value(page, "url") or "")


async def _page_headers_and_certificate(page: Any, response: Any = None) -> tuple[dict[str, str], str]:
    """Read navigation headers and certificate details, falling back for duck-typed callers."""
    if response is None:
        response = await _attribute_value(page, "response")
    if response is None:
        return {}, ""
    headers = await _attribute_value(response, "all_headers")
    if headers is None:
        headers = await _attribute_value(response, "headers")
    security = await _attribute_value(response, "security_details")
    issuer = ""
    if isinstance(security, Mapping):
        issuer = str(security.get("issuer", security.get("issuerName", "")) or "")
    return _string_mapping(headers), issuer


async def _page_cookies(page: Any) -> Any:
    """Read browser-context cookies without navigating or interacting with the page."""
    context = await _attribute_value(page, "context")
    return await _attribute_value(context, "cookies") if context is not None else []


async def _page_resources(page: Any) -> Any:
    """Read performance resource URLs and fall back to a page-provided request collection."""
    requests = await _attribute_value(page, "requests")
    if requests is not None:
        return [getattr(item, "url", item) for item in _as_list(requests)]
    return await _evaluate(page, "() => performance.getEntriesByType('resource').map(x => x.name) /* matcher:resources */")


async def _evaluate(page: Any, script: str) -> Any:
    """Safely invoke a page evaluate method; unavailable browser features become empty facts."""
    method = getattr(page, "evaluate", None)
    if not callable(method):
        return None
    try:
        return await _await_value(method(script))
    except Exception:
        return None


def _dom_script(selectors: list[str]) -> str:
    """Build browser-side DOM extraction for only the selectors referenced by rules."""
    return (
        "() => { const selectors = " + json.dumps(selectors) + "; return Object.fromEntries(selectors.map(selector => { "
        "const node = document.querySelector(selector); if (!node) return [selector, {exists:false}]; "
        "return [selector, {exists:true, text:node.innerText || node.textContent || '', html:node.outerHTML || '', "
        "attributes:Object.fromEntries(Array.from(node.attributes).map(a => [a.name, a.value]))}]; "
        "})); } /* matcher:dom */"
    )


def _js_script(keys: list[str]) -> str:
    """Build browser-side JavaScript property extraction for referenced dot paths."""
    return (
        "() => { const keys = " + json.dumps(keys) + "; const read = key => key.split('.').reduce((value, part) => "
        "value == null ? undefined : value[part], window); return Object.fromEntries(keys.map(key => { const value = read(key); "
        "return [key, value == null ? undefined : (typeof value === 'object' ? JSON.stringify(value) : String(value))]; "
        "}).filter(([, value]) => value !== undefined)); } /* matcher:js */"
    )


def _css_script(selectors: list[str]) -> str:
    """Build browser-side CSS extraction for selectors referenced by rules."""
    return (
        "() => { const selectors = " + json.dumps(selectors) + "; return Object.fromEntries(selectors.map(selector => { "
        "const node = document.querySelector(selector); if (!node) return [selector, {exists:false}]; const style = getComputedStyle(node); "
        "return [selector, {exists:true, style:Array.from(style).map(name => name + ':' + style.getPropertyValue(name)).join(';')}]; "
        "})); } /* matcher:css */"
    )


def _safe_probe_path(path: str) -> bool:
    """Allow only same-origin absolute paths from the trusted detector corpus."""
    return path.startswith("/") and not path.startswith("//")


def _auxiliary_fetch_script(probe_paths: list[str], needs_robots: bool) -> str:
    """Build bounded same-origin fetches for robots.txt and detector-defined probe paths."""
    return (
        "async () => { const probes = " + json.dumps(probe_paths) + "; const needsRobots = "
        + json.dumps(needs_robots) + "; const fetchText = async path => { try { "
        "const url = new URL(path, location.origin); if (url.origin !== location.origin) return null; "
        "const controller = new AbortController(); const timer = setTimeout(() => controller.abort(), 5000); "
        "try { const response = await fetch(url, {credentials:'include', redirect:'follow', signal:controller.signal}); "
        "return (await response.text()).slice(0, 262144); } finally { clearTimeout(timer); } "
        "} catch { return null; } }; const paths = [...new Set([...(needsRobots ? ['/robots.txt'] : []), ...probes])]; "
        "const values = Object.fromEntries(await Promise.all(paths.map(async path => [path, await fetchText(path)]))); "
        "return {robots: needsRobots ? values['/robots.txt'] : '', probe:Object.fromEntries(probes"
        ".filter(path => values[path] !== null).map(path => [path, values[path]]))}; } /* matcher:auxiliary */"
    )


def _as_list(value: Any) -> list[Any]:
    """Convert scalars and sequences into a list for browser payload handling."""
    if value is None:
        return []
    if isinstance(value, (str, bytes, Mapping)):
        return [value]
    return list(value) if isinstance(value, Sequence) else [value]


def _string_mapping(value: Any) -> dict[str, str]:
    """Convert mapping-like browser payloads into string dictionaries."""
    return {str(key): str(item) for key, item in value.items()} if isinstance(value, Mapping) else {}


def _cookie_mapping(value: Any) -> dict[str, str]:
    """Convert Playwright cookie records or mapping cookies into a name/value dictionary."""
    if isinstance(value, Mapping):
        return _string_mapping(value)
    return {
        str(item["name"]): str(item.get("value", ""))
        for item in _as_list(value)
        if isinstance(item, Mapping) and "name" in item
    }


def _string_list(value: Any) -> list[str]:
    """Convert a scalar or sequence browser payload into nonempty string values."""
    return [str(item) for item in _as_list(value) if item is not None]
