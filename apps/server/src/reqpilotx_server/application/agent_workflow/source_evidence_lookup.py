"""Bounded local searches over a task's registered, immutable knowledge facts."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
import json
from pathlib import Path
import re
from typing import Any
import unicodedata

from reqpilotx.application.agent_workflow.source_item_analysis import validate_knowledge_catalog
from reqpilotx_server.adapters.agents.native_task_runtime import NativeLoopToolSpec


_HAN = r"\u3400-\u9fff"
_WORD = rf"(?:(?![{_HAN}])[^\W_])+"
_TOKENS = re.compile(rf"[{_HAN}]+|{_WORD}(?:[-._/－．＿／]{_WORD})*")
_STOPWORDS = frozenset({"a", "an", "and", "are", "for", "from", "is", "of", "shall", "the", "to", "with"})
_QUOTE_CHARS = 480


def evidence_search_spec() -> NativeLoopToolSpec:
    metadata_text = {"type": "string", "minLength": 1, "maxLength": 160}
    return NativeLoopToolSpec(
        "reqpilot_find_evidence",
        "Find exact citations in this task's registered project evidence. Results are leads, not compliance decisions.",
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["query"],
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 512},
                "document_ids": {"type": "array", "items": metadata_text, "maxItems": 64},
                "document_version": metadata_text,
                "applicability_terms": {"type": "array", "items": metadata_text, "maxItems": 8},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
        },
    )


def lookup_frozen_evidence(path: Path, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Search a catalog path already authenticated by the calling task host."""
    catalog = validate_knowledge_catalog(json.loads(path.read_bytes()))
    return lookup_source_evidence(catalog, **arguments)


def _normalize(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _term_spans(text: str) -> Iterator[tuple[int, int, str]]:
    for match in _TOKENS.finditer(text):
        raw = match.group()
        if re.fullmatch(rf"[{_HAN}]+", raw) and len(raw) > 1:
            for index in range(len(raw) - 1):
                left = match.start() + index
                yield left, left + 2, raw[index:index + 2]
        else:
            term = _normalize(raw)
            if term not in _STOPWORDS:
                yield match.start(), match.end(), term


def _best_quote(text: str, terms: set[str]) -> tuple[int, int, int] | None:
    hits = [
        (start, end, term)
        for start, end, term in _term_spans(text)
        if term in terms and end - start <= _QUOTE_CHARS
    ]
    if not hits:
        return None

    # Pick the window with the most distinct query terms in one local passage.
    # Keep offsets in the original text so the quote stays exactly citeable.
    counts: Counter[str] = Counter()
    right = 0
    best_key = (0, 0)
    quote_start, quote_end = 0, 0
    for left, _, term in hits:
        while right < len(hits) and hits[right][1] <= left + _QUOTE_CHARS:
            counts[hits[right][2]] += 1
            right += 1
        span = hits[right - 1][1] - left
        key = (len(counts), -span)
        if key > best_key:
            best_key = key
            context = min(100, (_QUOTE_CHARS - span) // 2)
            quote_start = max(0, min(left - context, len(text) - _QUOTE_CHARS))
            quote_end = min(len(text), quote_start + _QUOTE_CHARS)
        counts[term] -= 1
        if counts[term] == 0:
            del counts[term]
    raw = text[quote_start:quote_end]
    return best_key[0], quote_start + len(raw) - len(raw.lstrip()), quote_start + len(raw.rstrip())


def _scope_values(values: Sequence[str] | None, *, maximum: int, name: str) -> tuple[str, ...] | None:
    if values is None:
        return None
    if (
        not isinstance(values, Sequence)
        or isinstance(values, (str, bytes))
        or len(values) > maximum
        or any(not isinstance(value, str) or not value.strip() or len(value) > 160 for value in values)
    ):
        raise ValueError(f"{name} must contain at most {maximum} nonempty strings of up to 160 characters")
    return tuple(dict.fromkeys(value.strip() for value in values))


def _applicability_patterns(terms: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    patterns = []
    for raw in terms:
        term = _normalize(raw)
        # Variant A-12 should not select A-123. Chinese phrases need no word separator.
        before = r"(?<![a-z0-9])" if re.match(r"[a-z0-9]", term) else ""
        after = r"(?![a-z0-9])" if re.search(r"[a-z0-9]$", term) else ""
        patterns.append(re.compile(before + re.escape(term) + after))
    return tuple(patterns)


def lookup_source_evidence(
    catalog: Mapping[str, Any],
    *,
    query: str,
    document_ids: Sequence[str] | None = None,
    document_version: str | None = None,
    applicability_terms: Sequence[str] | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Search the validated catalog the host froze for this task.

    Optional scope filters use registered metadata; omission includes every
    document in that catalog. Results preserve exact citation text and provide
    comparison signals without deciding applicability or interpreting evidence.
    """
    if not isinstance(query, str) or not query.strip() or len(query) > 512:
        raise ValueError("query must contain 1–512 characters")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit must be an integer between 1 and 20")
    if document_version is not None and (
        not isinstance(document_version, str) or not document_version.strip() or len(document_version) > 160
    ):
        raise ValueError("document_version must be a nonempty string of up to 160 characters")
    terms = {term for _, _, term in _term_spans(query)}
    if not terms:
        raise ValueError("query must include a searchable word, identifier, or number")

    selected = _scope_values(document_ids, maximum=64, name="document_ids")
    scope_terms = _scope_values(applicability_terms, maximum=8, name="applicability_terms") or ()
    scope_patterns = _applicability_patterns(scope_terms)
    facts = catalog["evidence_catalog"]
    documents = {document["id"]: document for document in catalog.get("documents", [])}
    known_ids = documents.keys() | {fact["document_id"] for fact in facts.values()}
    if selected is not None and set(selected) - known_ids:
        raise ValueError("Selected knowledge documents are outside this task's frozen catalog")
    allowed_ids = known_ids if selected is None else set(selected)
    version_filter = _normalize(document_version) if document_version else None

    ranked = []
    versions, applicabilities, matched_documents = set(), set(), set()
    metadata_keys = (
        "document_id", "document_name", "document_version", "source_sha256", "source_ref",
        "role", "claim_role", "authority", "authority_verified", "eligible", "applicability",
    )
    for fact_id, fact in facts.items():
        document_id = fact["document_id"]
        if document_id not in allowed_ids:
            continue
        document = documents.get(document_id, {})
        version = fact.get("document_version") or document.get("doc_version") or ""
        applicability = fact.get("applicability") or document.get("applicability") or ""
        if version_filter and _normalize(version) != version_filter:
            continue
        normalize_applicability = _normalize(applicability)
        if scope_patterns and (
            normalize_applicability in {"", "unknown"} or
            not all(pattern.search(normalize_applicability) for pattern in scope_patterns)
        ):
            continue
        quote = _best_quote(fact["text"], terms)
        if quote is None:
            continue
        matched_terms, start, end = quote
        ranked.append((
            -matched_terms, not (fact["eligible"] and fact["authority_verified"]),
            document_id, fact_id, start, end, version, applicability,
        ))
        matched_documents.add(document_id)
        versions.add(_normalize(version))
        applicabilities.add(normalize_applicability)

    matches = []
    for _, _, document_id, fact_id, start, end, version, applicability in sorted(ranked)[:limit]:
        fact = facts[fact_id]
        row = {key: deepcopy(fact[key]) for key in metadata_keys if key in fact}
        matches.append({
            **row,
            "fact_id": fact_id,
            "document_name": fact.get("document_name") or documents.get(document_id, {}).get("file_name"),
            "document_version": version,
            "applicability": applicability,
            "quote": fact["text"][start:end],
            "quote_start_offset": start,
            "quote_end_offset": end,
            "quote_is_excerpt": start > 0 or end < len(fact["text"]),
        })

    return {
        "catalog_sha256": catalog["catalog_sha256"],
        "knowledge_base_version": catalog["knowledge_base_version"],
        "matched_fact_count": len(ranked),
        "matches": matches,
        "review_signals": [
            signal for signal, present in (
                ("COMPARE_MATCHING_DOCUMENTS", len(matched_documents) > 1),
                ("MULTIPLE_REGISTERED_VERSIONS", len(versions - {""}) > 1),
                ("DIFFERENT_REGISTERED_APPLICABILITY", len(applicabilities - {"", "unknown"}) > 1),
                ("MORE_MATCHES_THAN_RETURNED", len(ranked) > limit),
            )
            if present
        ],
    }
