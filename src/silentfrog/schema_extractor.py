from __future__ import annotations

import html as _html
import json
import logging
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import bs4
from bs4 import BeautifulSoup

from .crawler_utils import _attr, as_tag
from .markup_items import microdata_items, rdfa_items
from .schema_rules import AUDITED_TYPES, audited_type, is_mention, recommendations, required_errors, type_names

Tag = bs4.element.Tag

DEBUG_SCHEMA = os.environ.get("SILENTFROG_DEBUG", "").lower() in ("1", "true", "yes", "y")
_SCHEMA_LOGGER = logging.getLogger("silentfrog.schema")


def _log_schema(msg: str) -> None:
    if DEBUG_SCHEMA:
        _SCHEMA_LOGGER.info(msg)


def _schema_primary_type(value: Any) -> str:
    return next(iter(type_names(value)), "")


def _schema_block_label(index: int, obj: dict[str, Any]) -> str:
    type_name = _schema_primary_type(obj.get("@type"))
    via = obj.get("_extracted_via", "")
    label = f"Block #{index}"
    if type_name:
        label += f" ({type_name})"
    if via:
        label += f" via {via}"
    return label


@dataclass
class _SchemaState:
    collected: list[dict[str, Any]] = field(default_factory=list)
    seen: set[str] = field(default_factory=set)
    syntax_counter: Counter[str] = field(default_factory=Counter)
    type_counter: Counter[str] = field(default_factory=Counter)
    fallback_raw: list[str] = field(default_factory=list)


def _unique_text(values: list[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value).strip()
        if not text or text in seen:
            continue
        ordered.append(text)
        seen.add(text)
    return ordered


def _eligibility_row(label: str, matches: list[dict[str, Any]]) -> dict[str, Any]:
    if not matches:
        return {
            "type": label,
            "detected": False,
            "count": 0,
            "eligibility": "Not detected",
            "missing_fields": [],
            "warnings": [],
        }
    valid_blocks = sum(1 for block in matches if not block.get("_schema_errors"))
    warnings: list[str] = []
    if valid_blocks and valid_blocks < len(matches):
        warnings.append(f"{len(matches) - valid_blocks} block(s) need fixes")
    if not valid_blocks:
        warnings.append("Missing required fields")
    warnings.extend(note for block in matches for note in recommendations(block))
    return {
        "type": label,
        "detected": True,
        "count": len(matches),
        "eligibility": "Eligible" if valid_blocks else "Incomplete",
        "missing_fields": _unique_text([error for block in matches for error in block.get("_schema_errors", [])]),
        "warnings": _unique_text(warnings),
    }


def _schema_build_eligibility(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    indexed: dict[str, list[dict[str, Any]]] = {key: [] for key in AUDITED_TYPES}
    for block in blocks:
        key = audited_type(block.get("@type"))
        if key and not is_mention(block):
            indexed[key].append(block)
    return [_eligibility_row(label, indexed[key]) for key, label in AUDITED_TYPES.items()]


def _schema_add_flat(state: _SchemaState, obj: dict[str, Any], via: str) -> None:
    graph = obj.get("@graph")
    if isinstance(graph, list) and graph:
        for node in graph:
            if isinstance(node, dict):
                _schema_add_flat(state, node, via)
        return
    signature = json.dumps(obj, sort_keys=True, ensure_ascii=False)
    if signature in state.seen:
        return
    state.seen.add(signature)
    enriched = dict(obj)
    enriched["_extracted_via"] = via
    state.collected.append(enriched)
    state.syntax_counter[via] += 1
    primary_type = _schema_primary_type(enriched.get("@type"))
    if primary_type:
        state.type_counter[primary_type] += 1


def _scrub_jsonish(text: str) -> str:
    cleaned = text.lstrip("\ufeff").strip()
    cleaned = re.sub(r"(?s)<!--.*?-->", "", cleaned)
    cleaned = re.sub(r"(?s)/\*.*?\*/", "", cleaned)
    cleaned = re.sub(r"(?m)^\s*//.*$", "", cleaned)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    return cleaned


def _safe_load_json(text: str) -> Any:
    variants = (text, _scrub_jsonish(text), _scrub_jsonish(_html.unescape(text)))
    for candidate in variants:
        try:
            return json.loads(candidate)
        except Exception:
            continue
    return None


def _walk_jsonld(obj: Any) -> list[dict]:
    out: list[dict] = []
    stack = [obj]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if any(key in current for key in ("@context", "@type", "@graph")):
                out.append(current)
            stack.extend(current.values())
            continue
        if isinstance(current, list):
            stack.extend(current)
            continue
        if not isinstance(current, str) or ("@context" not in current and "@type" not in current):
            continue
        loaded = _safe_load_json(current)
        if isinstance(loaded, (list, dict)):
            stack.append(loaded)
    return out


_STRING_OR_BRACE = re.compile(r"""\"(?:\\.|[^"\\])*\"|'(?:\\.|[^'\\])*'|[{}]""", re.S)


def _find_json_objects(text: str) -> list[str]:
    """Outermost ``{...}`` spans of a script; braces inside strings do not count."""
    out: list[str] = []
    depth = 0
    start = 0
    for token in _STRING_OR_BRACE.finditer(text):
        if token[0] == "{":
            start = start if depth else token.start()
            depth += 1
            continue
        if token[0] != "}" or not depth:
            continue
        depth -= 1
        if not depth:
            out.append(text[start : token.end()])
    return out


def _is_schema_jsonld_script(node: Tag) -> bool:
    tag_type = _attr(node, "type").lower().strip()
    if "ld+json" in tag_type or tag_type in ("application/jsonld", "application/json+ld"):
        return True
    ident = _attr(node, "id")
    class_attr = node.get("class") or []
    class_text = " ".join(class_attr) if isinstance(class_attr, (list, tuple)) else str(class_attr)
    return "schema" in f"{ident} {class_text}".lower()


def _collect_manual_jsonld(state: _SchemaState, soup: BeautifulSoup) -> None:
    parsed_count = 0
    raw_bad = 0
    for node in soup.find_all("script"):
        if not isinstance(node, Tag) or not _is_schema_jsonld_script(node):
            continue
        raw = (node.string or node.get_text() or "").strip()
        if not raw:
            continue
        parsed = _safe_load_json(raw)
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict):
                    _schema_add_flat(state, item, "json-ld")
            parsed_count += 1
            continue
        if isinstance(parsed, dict):
            _schema_add_flat(state, parsed, "json-ld")
            parsed_count += 1
            continue
        state.collected.append({"@raw": raw, "_extracted_via": "json-ld-raw"})
        raw_bad += 1
    _log_schema(f"manual json-ld blocks parsed={parsed_count}, raw_bad={raw_bad}")


def _collect_heuristic_jsonld(state: _SchemaState, soup: BeautifulSoup) -> None:
    hits = 0
    for script_node in soup.find_all("script"):
        script = as_tag(script_node)
        raw = str(getattr(script, "string", None) or script.get_text() or "") if script else ""
        if not raw:
            continue
        parsed = _safe_load_json(raw)
        if isinstance(parsed, (list, dict)):
            for item in _walk_jsonld(parsed):
                _schema_add_flat(state, item, "json-ld")
                hits += 1
            continue
        for chunk in _find_json_objects(raw):
            parsed_chunk = _safe_load_json(chunk)
            if not isinstance(parsed_chunk, (list, dict)):
                continue
            for item in _walk_jsonld(parsed_chunk):
                _schema_add_flat(state, item, "json-ld")
                hits += 1
    if hits:
        _log_schema(f"heuristic nested json-ld nodes found={hits}")


def _collect_markup_items(state: _SchemaState, soup: BeautifulSoup, response_url: str) -> None:
    for syntax, read_items in (("microdata", microdata_items), ("rdfa", rdfa_items)):
        for item in read_items(soup, response_url):
            _schema_add_flat(state, item, syntax)


def _collect_raw_jsonld_fallback(state: _SchemaState, soup: BeautifulSoup) -> None:
    if state.collected:
        return
    fallback_blocks: list[dict[str, Any]] = []
    for script in soup.find_all("script", {"type": "application/ld+json"}):
        raw = script.get_text(strip=True) or ""
        if not raw:
            continue
        state.fallback_raw.append(raw)
        fallback_blocks.append({"@raw": raw, "_extracted_via": "json-ld-raw"})
    if not fallback_blocks:
        return
    state.collected.extend(fallback_blocks)
    state.syntax_counter["json-ld-raw"] += len(fallback_blocks)
    _log_schema(f"fallback: raw json-ld captured={len(fallback_blocks)}")


_SCHEMA_INJECTED_KEYS = {"_extracted_via", "_schema_errors", "_schema_role", "_schema_nested_in"}


def _schema_clean_signature(obj: dict[str, Any]) -> str:
    clean = {key: value for key, value in obj.items() if key not in _SCHEMA_INJECTED_KEYS}
    return json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str)


def _schema_nested_signatures(obj: dict[str, Any], known: dict[int, str]) -> set[str]:
    """Content signatures of every @type-bearing dict STRICTLY inside obj's
    property values (i.e. its nested component objects). ``known`` keeps them by
    object id: blocks share their nested objects, so each is serialised once."""
    found: set[str] = set()
    stack: list[Any] = [value for key, value in obj.items() if key not in _SCHEMA_INJECTED_KEYS]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if "@type" in current:
                signature = known.get(id(current)) or _schema_clean_signature(current)
                known[id(current)] = signature
                found.add(signature)
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)
    return found


def _classify_schema_nesting(blocks: list[dict[str, Any]]) -> None:
    """Mark each block ``_schema_role`` = primary | nested. A block is nested
    when its content appears inside another collected block — e.g. a
    PostalAddress inside a LocalBusiness, or the ListItems of a Breadcrumb.
    They stay surfaced (the user wants to see them) but the UI groups them
    under their parent instead of treating them as independent blocks."""
    nested_parent: dict[str, str] = {}
    known_signatures: dict[int, str] = {}
    for parent in blocks:
        parent_label = _schema_primary_type(parent.get("@type")) or "block"
        for child_sig in _schema_nested_signatures(parent, known_signatures):
            nested_parent.setdefault(child_sig, parent_label)
    for block in blocks:
        signature = _schema_clean_signature(block)
        parent_label = nested_parent.get(signature)
        if parent_label and parent_label != _schema_primary_type(block.get("@type")):
            block["_schema_role"] = "nested"
            block["_schema_nested_in"] = parent_label
        else:
            block["_schema_role"] = "primary"


def _schema_block_issues(obj: dict[str, Any]) -> list[str]:
    via_lower = str(obj.get("_extracted_via", "")).strip().lower()
    issues: list[str] = []
    if via_lower in {"json-ld", "json-ld-raw"}:
        checks = [
            ("@raw" in obj, "Unparseable JSON-LD block"),
            ("@type" not in obj and "@raw" not in obj, "JSON-LD missing @type"),
        ]
        issues.extend(message for condition, message in checks if condition)
    issues.extend(required_errors(obj))
    return sorted(set(issues))


def _annotate_schema_blocks(blocks: list[dict[str, Any]]) -> list[str]:
    aggregate: list[str] = []
    for index, obj in enumerate(blocks, start=1):
        issues = _schema_block_issues(obj)
        if not issues:
            continue
        obj["_schema_errors"] = issues
        label = _schema_block_label(index, obj)
        aggregate.extend(f"{label}: {message}" for message in issues)
    return aggregate


def _schema_summary(state: _SchemaState, aggregate: list[str]) -> dict[str, Any]:
    return {
        "total": int(sum(state.syntax_counter.values())),
        "by_syntax": {
            name: state.syntax_counter[name] for name in sorted(state.syntax_counter) if state.syntax_counter[name]
        },
        "by_type": {name: state.type_counter[name] for name in sorted(state.type_counter) if state.type_counter[name]},
        "errors": sorted(set(aggregate)),
    }


def _extract_schema_all(html_text: str, response_url: str) -> dict[str, Any]:
    state = _SchemaState()
    soup = BeautifulSoup(html_text, "html.parser")
    try:
        _collect_manual_jsonld(state, soup)
    except Exception as exc:
        _log_schema(f"manual json-ld error: {exc!r}")

    try:
        _collect_heuristic_jsonld(state, soup)
    except Exception as exc:
        _log_schema(f"heuristic json-ld error: {exc!r}")

    _collect_markup_items(state, soup, response_url)
    _collect_raw_jsonld_fallback(state, soup)

    dict_blocks = [obj for obj in state.collected if isinstance(obj, dict)]
    _classify_schema_nesting(dict_blocks)
    aggregate = _annotate_schema_blocks(dict_blocks)
    eligibility = _schema_build_eligibility(dict_blocks)
    summary = _schema_summary(state, aggregate)
    return {
        "blocks": state.collected,
        "summary": summary,
        "eligibility": eligibility,
        "issues": summary["errors"],
        "fallback_raw": state.fallback_raw,
    }
