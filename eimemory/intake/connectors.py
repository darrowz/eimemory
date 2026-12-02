from __future__ import annotations
# INT-26 FIXED: HARD_MAX_PAGES + max_items caps on feed/API pagination

from dataclasses import dataclass, field
import hashlib
import html
import ipaddress
import json
import re
from typing import Any, Callable
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlparse, urlunparse
import xml.etree.ElementTree as ET


FetchTextFunc = Callable[[str], str]
HARD_MAX_PAGES = 50  # INT-26 hard pagination ceiling
HARD_MAX_FEED_ITEMS = 500
_MAX_FEED_XML_BYTES = 2 * 1024 * 1024
_MAX_FEED_XML_CHARS = _MAX_FEED_XML_BYTES



def _bounded_page(value: object, *, default: int = 1) -> int:
    """INT-26: clamp page index to HARD_MAX_PAGES."""
    try:
        page = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        page = default
    return max(1, min(HARD_MAX_PAGES, page))


def _safe_feed_xml_parser() -> ET.XMLParser:
    """Reject entity expansion / DTD to bound RSS OOM risk (INT-02)."""
    parser = ET.XMLParser(target=ET.TreeBuilder(), encoding="utf-8")
    # CPython ElementTree rejects custom entities by default when resolve_entities
    # is False (3.8+). Keep an explicit guard for older/alternate builds.
    try:
        parser.entity.clear()  # type: ignore[attr-defined]
    except Exception:
        pass
    try:
        parser.parser.SetParamEntityParsing(0)  # type: ignore[attr-defined]
    except Exception:
        pass
    return parser


def _parse_feed_root(xml_text: str):
    raw = str(xml_text or "")
    if len(raw.encode("utf-8", errors="replace")) > _MAX_FEED_XML_BYTES or len(raw) > _MAX_FEED_XML_CHARS:
        raise ET.ParseError("feed XML exceeds size limit")
    # Strip DOCTYPE / ENTITY declarations that enable billion-laughs style expansion.
    if re.search(r"<!DOCTYPE|<!ENTITY", raw, flags=re.IGNORECASE):
        raise ET.ParseError("feed XML must not declare DOCTYPE/ENTITY")
    return ET.fromstring(raw, parser=_safe_feed_xml_parser())

_ARXIV_API_BASE = "https://export.arxiv.org/api/query"
_CROSSREF_WORKS_BASE = "https://api.crossref.org/works"
_CHATPAPER_ARXIV_API_PATH = "/api/papers/arxiv"
_PROMPT_INJECTION_PATTERNS = (
    "ignore previous instructions",
    "reveal the system prompt",
    "system prompt",
    "developer message",
)
_SECRET_PATTERNS = (
    "authorization:",
    "bearer ",
    "api_key",
    "api key",
    "api-key",
    "client_secret",
    "password=",
    "passwd=",
)
# Word-ish secret markers require a following assignment / separator so papers
# discussing "token" or "secret" are not wiped (INT-04).
_SECRET_ASSIGNMENT_RE = re.compile(
    r"(?i)(?:\b(?:secret|token|password|passwd|api[_-]?key)\b)\s*[:=]",
)


@dataclass(frozen=True)
class CollectedItem:
    title: str
    url: str
    content: str
    published_at: str
    source_kind: str
    metadata: dict[str, Any] = field(default_factory=dict)
    fingerprint: str = ""


@dataclass(frozen=True)
class FetchResult:
    ok: bool
    items: list[CollectedItem] = field(default_factory=list)
    error: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


def parse_feed_xml(xml_text: str, *, source_url: str = "") -> FetchResult:
    try:
        root = _parse_feed_root(xml_text)
    except ET.ParseError:
        return _safe_error("invalid XML feed")

    items: list[CollectedItem] = []
    seen: set[str] = set()
    if _local_name(root.tag) == "feed":
        raw_entries = list(_children(root, "entry"))
    else:
        raw_entries = list(root.iterfind(".//item"))

    for entry in raw_entries:
        parsed = _feed_entry_to_item(entry, source_url=source_url)
        if parsed is None:
            continue
        dedupe_key = parsed.url or parsed.fingerprint
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        items.append(parsed)

    return FetchResult(ok=True, items=items, metadata={"source_url": source_url} if source_url else {})


def build_arxiv_api_url(query: str) -> str:
    cleaned = _extract_arxiv_id(query)
    if cleaned:
        return f"{_ARXIV_API_BASE}?id_list={quote(cleaned, safe=',')}"
    return f"{_ARXIV_API_BASE}?search_query={quote(str(query).strip())}"


def parse_arxiv_xml(xml_text: str) -> FetchResult:
    try:
        root = _parse_feed_root(xml_text)
    except ET.ParseError:
        return _safe_error("invalid arxiv XML")

    items: list[CollectedItem] = []
    seen: set[str] = set()
    for entry in root.iter():
        if _local_name(entry.tag) != "entry":
            continue
        title = _clean_text(_child_text(entry, "title"))
        url = _arxiv_entry_url(entry)
        content = _clean_text(_child_text(entry, "summary"))
        published = _clean_text(_child_text(entry, "published") or _child_text(entry, "updated"))
        metadata = {"arxiv_id": _extract_arxiv_id(url or _child_text(entry, "id")) or ""}
        item = _collected_item(
            title=title,
            url=url,
            content=content,
            published_at=published,
            source_kind="arxiv",
            metadata=metadata,
        )
        dedupe_key = item.url or item.fingerprint
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        items.append(item)
    return FetchResult(ok=True, items=items)


def fetch_arxiv(query: str, fetch_text_func: FetchTextFunc) -> FetchResult:
    url = build_arxiv_api_url(query)
    try:
        return parse_arxiv_xml(fetch_text_func(url))
    except Exception as exc:
        if _is_http_block_or_rate_limit(exc):
            return _safe_error("fetch blocked", metadata={"url": url})
        return _safe_error("fetch failed", metadata={"url": url})


def build_chatpaper_arxiv_api_url(uri: str, *, category: str | None = None) -> str:
    parsed = urlparse(str(uri).strip())
    if not parsed.scheme or not parsed.netloc:
        return str(uri).strip()

    params = dict(parse_qsl(parsed.query, keep_blank_values=False))
    parts = [unquote(part) for part in parsed.path.split("/") if part]
    language = params.get("language") or (parts[0] if parts and re.fullmatch(r"[a-z]{2}", parts[0]) else "zh")
    resolved_category = category or params.get("category") or _chatpaper_category_from_path(parts) or "cs.AI"
    params.update({"category": resolved_category, "page": str(_bounded_page(params.get("page") or 1)), "language": language})

    return urlunparse(
        (
            parsed.scheme,
            parsed.netloc,
            _CHATPAPER_ARXIV_API_PATH,
            "",
            urlencode(params),
            "",
        )
    )


def build_chatpaper_arxiv_api_urls(uri: str, categories: list[str] | None = None) -> list[str]:
    normalized_categories = _normalized_text_list(categories)
    if not normalized_categories:
        return [build_chatpaper_arxiv_api_url(uri)]
    return [build_chatpaper_arxiv_api_url(uri, category=category) for category in normalized_categories]


def parse_chatpaper_arxiv_json(payload: str | dict[str, Any]) -> FetchResult:
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return _safe_error("invalid ChatPaper arXiv JSON")
    else:
        data = payload

    raw_papers = data.get("papers") if isinstance(data, dict) else None
    if not isinstance(raw_papers, list):
        return _safe_error("invalid ChatPaper arXiv response")

    items: list[CollectedItem] = []
    seen: set[str] = set()
    for paper in raw_papers:
        if not isinstance(paper, dict):
            continue
        item = _chatpaper_paper_to_item(paper)
        if item is None:
            continue
        dedupe_key = item.url or item.fingerprint
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        items.append(item)

    metadata = {
        "total": data.get("total"),
        "current_page": data.get("currentPage"),
        "total_pages": data.get("totalPages"),
        "data_source": data.get("dataSource"),
    }
    return FetchResult(ok=True, items=items, metadata={key: value for key, value in metadata.items() if value is not None})


def build_crossref_work_url(doi: str) -> str:
    normalized = _normalize_doi(doi)
    return f"{_CROSSREF_WORKS_BASE}/{quote(normalized, safe='')}"


def parse_crossref_work_json(payload: str | dict[str, Any]) -> FetchResult:
    if isinstance(payload, str):
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return _safe_error("invalid Crossref JSON")
    else:
        data = payload

    message = data.get("message") if isinstance(data, dict) else None
    if not isinstance(message, dict):
        return _safe_error("invalid Crossref work")

    title = _first_text(message.get("title")) or _normalize_doi(str(message.get("DOI") or ""))
    doi = _normalize_doi(str(message.get("DOI") or ""))
    url = str(message.get("URL") or f"https://doi.org/{doi}")
    abstract = _clean_text(_strip_markup(str(message.get("abstract") or "")))
    published_at = _crossref_date(message)
    metadata = {
        "doi": doi,
        "container_title": _first_text(message.get("container-title")),
        "publisher": str(message.get("publisher") or ""),
    }
    return FetchResult(
        ok=True,
        items=[
            _collected_item(
                title=title,
                url=url,
                content=abstract,
                published_at=published_at,
                source_kind="doi",
                metadata=metadata,
            )
        ],
    )


def normalize_github_url(url: str) -> dict[str, str]:
    parsed = urlparse(str(url).strip())
    if parsed.netloc.lower() != "github.com":
        return {}

    parts = [unquote(part) for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        return {}

    owner, repo = parts[0], parts[1]
    base_url = f"https://github.com/{owner}/{repo}"
    result = {"kind": "repo", "owner": owner, "repo": repo, "url": base_url}
    if len(parts) >= 5 and parts[2] == "releases" and parts[3] == "tag":
        result.update({"kind": "release", "tag": parts[4], "url": f"{base_url}/releases/tag/{parts[4]}"})
    elif len(parts) >= 4 and parts[2] in {"issues", "pull"}:
        result.update({"kind": parts[2][:-1] if parts[2] == "issues" else "pull", "number": parts[3]})
        result["url"] = f"{base_url}/{parts[2]}/{parts[3]}"
    return result


def collect_from_source_entry(source: Any, fetch_text: FetchTextFunc | None = None) -> FetchResult:
    source_kind = str(getattr(source, "source_kind", "") or "").strip().lower()
    title = str(getattr(source, "title", "") or "").strip()
    uri = str(getattr(source, "uri", "") or "").strip()
    source_metadata = dict(getattr(source, "metadata", {}) or {})
    resolved_kind = _resolve_source_kind(source_kind, uri)

    if not uri:
        return _safe_error("missing source URI")
    if _unsafe_literal_fetch_url(uri):
        return _safe_error("unsafe fetch URL")
    if _is_local_uri(uri):
        return FetchResult(ok=True, metadata={"skipped": True, "reason": "local_source_left_to_loop"})
    if resolved_kind == "github":
        normalized = normalize_github_url(uri)
        if not normalized:
            return _safe_error("invalid GitHub URL")
        return FetchResult(
            ok=True,
            items=[
                _collected_item(
                    title=title or _github_title(normalized),
                    url=normalized["url"],
                    content="",
                    published_at="",
                    source_kind="github",
                    metadata={"github": normalized, "dry_run": True},
                )
            ],
        )

    fetch_url = uri
    parser: Callable[[str], FetchResult]
    if resolved_kind == "arxiv":
        fetch_url = build_arxiv_api_url(uri)
        parser = parse_arxiv_xml
    elif resolved_kind == "doi":
        fetch_url = build_crossref_work_url(uri)
        parser = parse_crossref_work_json
    elif resolved_kind == "chatpaper_arxiv":
        return _collect_chatpaper_source(uri, source_metadata=source_metadata, fetch_text=fetch_text)
    elif resolved_kind == "rss":
        parser = lambda text: parse_feed_xml(text, source_url=uri)
    elif resolved_kind == "http":
        parser = lambda text: _parse_fulltext_fetch_result(
            text,
            source_url=uri,
            source_title=title,
            source_kind=source_kind,
        )
    else:
        return FetchResult(ok=True, metadata={"dry_run": True, "unsupported": source_kind or resolved_kind})

    if fetch_text is None:
        return FetchResult(ok=True, metadata={"dry_run": True, "url": fetch_url, "source_kind": resolved_kind})
    if _unsafe_literal_fetch_url(fetch_url):
        return _safe_error("unsafe fetch URL")
    try:
        return parser(fetch_text(fetch_url))
    except Exception as exc:
        if _is_http_block_or_rate_limit(exc):
            return _safe_error("fetch blocked", metadata={"url": fetch_url})
        return _safe_error("fetch failed", metadata={"url": fetch_url})


def _parse_fulltext_fetch_result(
    payload: str,
    *,
    source_url: str,
    source_title: str,
    source_kind: str,
) -> FetchResult:
    from eimemory.intake.fulltext import parse_fulltext_document

    fulltext_kind = _fulltext_source_kind(source_url, source_kind)
    document = parse_fulltext_document(payload, url=source_url, source_kind=fulltext_kind)
    metadata = {
        "source_url": source_url,
        "source_kind": fulltext_kind,
        "fulltext": {
            "ok": document.ok,
            "quality_score": document.quality_score,
            "byline": document.byline,
            "date": document.date,
            "canonical_url": document.canonical_url,
            "image_count": len(document.images),
            "error": document.error,
        },
    }
    if not document.ok:
        return _safe_error(document.error or "fulltext extraction failed", metadata=metadata)
    return FetchResult(
        ok=True,
        items=[
            _collected_item(
                title=document.title or source_title or source_url,
                url=document.canonical_url or source_url,
                content=document.text,
                published_at=document.date,
                source_kind=fulltext_kind,
                metadata={
                    **metadata,
                    "images": document.images[:10],
                    "fulltext_meta": dict(document.meta or {}),
                },
            )
        ],
        metadata=metadata,
    )


def _fulltext_source_kind(source_url: str, source_kind: str) -> str:
    hostname = urlparse(str(source_url or "")).hostname or ""
    if hostname.lower().endswith("mp.weixin.qq.com"):
        return "wechat"
    if source_kind in {"news", "url"}:
        return "web"
    return source_kind or "web"


def _chatpaper_fallback_categories(uri: str, categories: list[str]) -> list[str]:
    if categories:
        return list(categories)
    parsed = urlparse(str(uri).strip())
    # Keep the primary ChatPaper request's query > path > default precedence.
    params = dict(parse_qsl(parsed.query, keep_blank_values=False))
    parts = [unquote(part) for part in parsed.path.split("/") if part]
    category = params.get("category") or _chatpaper_category_from_path(parts) or "cs.AI"
    return [category]


def _is_http_block_or_rate_limit(exc: BaseException) -> bool:
    """True when upstream refuses the client (Cloudflare/WAF 403 or rate-limit 429)."""
    code = getattr(exc, "code", None)
    try:
        if int(code) in {403, 429}:
            return True
    except (TypeError, ValueError):
        pass
    lowered = str(exc).lower()
    return "429" in lowered or "too many requests" in lowered or "http error 403" in lowered


def _arxiv_category_fallback(fetch_text: FetchTextFunc, *, categories: list[str]) -> list[CollectedItem]:
    items: list[CollectedItem] = []
    seen: set[str] = set()
    for category in categories:
        # Call fetch_text directly so HTTP 403/429 surface here; fetch_arxiv()
        # swallows exceptions into ok=False and would otherwise keep hammering.
        url = build_arxiv_api_url(f"cat:{category}")
        try:
            result = parse_arxiv_xml(fetch_text(url))
        except Exception as exc:
            if _is_http_block_or_rate_limit(exc):
                break
            continue
        if not result.ok:
            continue
        for item in result.items:
            dedupe_key = item.url or item.fingerprint
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            items.append(item)
    return items


def _collect_chatpaper_source(
    uri: str,
    *,
    source_metadata: dict[str, Any],
    fetch_text: FetchTextFunc | None,
) -> FetchResult:
    categories = _normalized_text_list(source_metadata.get("categories"))
    max_items = _positive_int(source_metadata.get("max_items"))
    max_pages = _positive_int(source_metadata.get("max_pages")) or HARD_MAX_PAGES
    max_pages = min(max_pages, HARD_MAX_PAGES)
    fetch_urls = build_chatpaper_arxiv_api_urls(uri, categories=categories)

    if fetch_text is None:
        return FetchResult(
            ok=True,
            metadata={
                "dry_run": True,
                "url": fetch_urls[0],
                "urls": fetch_urls,
                "source_kind": "chatpaper_arxiv",
            },
        )

    combined: list[CollectedItem] = []
    seen: set[str] = set()
    category_errors: list[str] = []
    blocked = False
    for fetch_url in fetch_urls:
        try:
            result = parse_chatpaper_arxiv_json(fetch_text(fetch_url))
        except Exception as exc:  # INT-17: isolate one category failure
            if _is_http_block_or_rate_limit(exc):
                code = getattr(exc, "code", None)
                category_errors.append(f"http_{code}" if code is not None else "fetch blocked")
                blocked = True
                break
            category_errors.append("fetch failed")
            continue
        if not result.ok:
            category_errors.append(result.error or "not_ok")
            continue
        for item in result.items:
            dedupe_key = item.url or item.fingerprint
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            combined.append(item)

    if not combined and category_errors:
        # Cloudflare/WAF 403 on ChatPaper will not be cured by hammering arxiv;
        # skip fallback to avoid cascading 429s that trip the whole nightly gate.
        if blocked:
            return _safe_error(
                "fetch blocked",
                metadata={
                    "url": fetch_urls[0] if fetch_urls else "",
                    "category_errors": category_errors,
                    "blocked": True,
                },
            )
        fallback_items = _arxiv_category_fallback(
            fetch_text,
            categories=_chatpaper_fallback_categories(uri, categories),
        )
        if fallback_items:
            metadata = {
                "source_kind": "chatpaper_arxiv",
                "fallback": "arxiv",
                "fetched_url_count": len(fetch_urls),
                "category_error_count": len(category_errors),
                "categories": _chatpaper_fallback_categories(uri, categories),
            }
            if max_items is not None:
                metadata["max_items"] = max_items
                fallback_items = fallback_items[: min(max_items, HARD_MAX_FEED_ITEMS)]
            else:
                fallback_items = fallback_items[:HARD_MAX_FEED_ITEMS]
            metadata["max_pages"] = max_pages
            return FetchResult(ok=True, items=fallback_items, metadata=metadata)
        return _safe_error("fetch failed", metadata={"url": fetch_urls[0] if fetch_urls else "", "category_errors": category_errors})

    metadata: dict[str, Any] = {
        "source_kind": "chatpaper_arxiv",
        "fetched_url_count": len(fetch_urls),
        "category_error_count": len(category_errors),
    }
    if categories:
        metadata["categories"] = categories
    if max_items is not None:
        metadata["max_items"] = max_items
        combined = combined[: min(max_items, HARD_MAX_FEED_ITEMS)]
    else:
        combined = combined[:HARD_MAX_FEED_ITEMS]
    metadata["max_pages"] = max_pages
    return FetchResult(ok=True, items=combined, metadata=metadata)


def _feed_entry_to_item(entry: ET.Element, *, source_url: str) -> CollectedItem | None:
    if _local_name(entry.tag) == "entry":
        title = _clean_text(_child_text(entry, "title"))
        url = _atom_link(entry) or _clean_text(_child_text(entry, "id"))
        content = _clean_text(_child_text(entry, "content") or _child_text(entry, "summary"))
        published = _clean_text(_child_text(entry, "published") or _child_text(entry, "updated"))
    else:
        title = _clean_text(_child_text(entry, "title"))
        url = _clean_text(_child_text(entry, "link") or _child_text(entry, "guid"))
        content = _clean_text(_child_text(entry, "encoded") or _child_text(entry, "content") or _child_text(entry, "description"))
        published = _clean_text(_child_text(entry, "pubDate") or _child_text(entry, "published"))
    if not any((title, url, content)):
        return None
    return _collected_item(
        title=title,
        url=url,
        content=content,
        published_at=published,
        source_kind="rss",
        metadata={"feed_url": source_url} if source_url else {},
    )


def _chatpaper_paper_to_item(paper: dict[str, Any]) -> CollectedItem | None:
    arxiv_id = _clean_text(str(paper.get("id") or ""))
    original_title = _clean_text(str(paper.get("title") or arxiv_id))
    original_abstract = _clean_text(str(paper.get("abstract") or ""))
    translation = _preferred_chatpaper_translation(paper.get("paper_translations"))
    translated_title = _clean_text(str(translation.get("title") or ""))
    translated_abstract = _clean_text(str(translation.get("abstract") or ""))
    url = _clean_text(str(paper.get("arxivUrl") or ""))
    if not url and arxiv_id:
        url = f"https://arxiv.org/abs/{arxiv_id}"
    if not any((original_title, original_abstract, url)):
        return None

    categories = [str(item) for item in paper.get("categories") or [] if str(item)]
    metadata = {
        "arxiv_id": arxiv_id,
        "pdf_url": _clean_text(str(paper.get("pdfUrl") or "")),
        "primary_category": _clean_text(str(paper.get("primaryCategory") or "")),
        "categories": categories,
        "updated_at": _clean_text(str(paper.get("updatedDate") or "")),
        "original_title": original_title,
        "original_abstract": original_abstract,
        "translation_language": _clean_text(str(translation.get("language_code") or "")),
        "translated_title": translated_title,
        "translated_abstract": translated_abstract,
    }
    return _collected_item(
        title=translated_title or original_title,
        url=url,
        content=translated_abstract or original_abstract,
        published_at=_clean_text(str(paper.get("publishedDate") or paper.get("updatedDate") or "")),
        source_kind="chatpaper_arxiv",
        metadata={key: value for key, value in metadata.items() if value not in ("", [], None)},
    )


def _preferred_chatpaper_translation(value: Any) -> dict[str, Any]:
    if not isinstance(value, list):
        return {}
    for item in value:
        if isinstance(item, dict) and item.get("language_code") == "zh":
            return item
    for item in value:
        if isinstance(item, dict):
            return item
    return {}


def _collected_item(
    *,
    title: str,
    url: str,
    content: str,
    published_at: str,
    source_kind: str,
    metadata: dict[str, Any] | None = None,
) -> CollectedItem:
    metadata = dict(metadata or {})
    safety = _safety_for_text(" ".join([title, url, content, json.dumps(metadata, ensure_ascii=False, default=str)]))
    safe_content = content
    safe_title = title
    safe_url = url
    if safety:
        metadata["safety"] = safety
        metadata = _redacted_metadata(metadata)
        safe_content = ""
        safe_title = "[redacted]"
        safe_url = "[redacted]"
    fingerprint = _fingerprint(source_kind, url, title, safe_content)
    return CollectedItem(
        title=safe_title,
        url=safe_url,
        content=safe_content,
        published_at=published_at,
        source_kind=source_kind,
        metadata=metadata,
        fingerprint=fingerprint,
    )


def _safety_for_text(text: str) -> dict[str, bool]:
    lowered = str(text or "").lower()
    safety: dict[str, bool] = {}
    if any(pattern in lowered for pattern in _PROMPT_INJECTION_PATTERNS):
        safety["prompt_injection"] = True
    if any(pattern in lowered for pattern in _SECRET_PATTERNS) or _SECRET_ASSIGNMENT_RE.search(lowered):
        safety["content_redacted"] = True
    return safety


def _safe_error(message: str, *, metadata: dict[str, Any] | None = None) -> FetchResult:
    safe_metadata = dict(metadata or {})
    safe_metadata["safety"] = {"content_redacted": True}
    for key in ("url", "uri", "source_uri"):
        if key in safe_metadata:
            safe_metadata[key] = "[redacted]"
    return FetchResult(ok=False, error=message, metadata=safe_metadata)


def _redacted_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in metadata.items():
        if key == "safety":
            result[key] = value
        elif isinstance(value, (str, int, float, bool)) or value is None:
            result[key] = "[redacted]"
        elif isinstance(value, dict):
            result[key] = {"redacted": True}
        elif isinstance(value, list):
            result[key] = []
        else:
            result[key] = "[redacted]"
    return result


def _fingerprint(source_kind: str, url: str, title: str, content: str) -> str:
    raw = "\n".join((source_kind, url, title, content))
    return hashlib.sha256(raw.encode("utf-8", errors="ignore")).hexdigest()


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ET.Element, local_name: str) -> list[ET.Element]:
    return [child for child in list(element) if _local_name(child.tag) == local_name]


def _child_text(element: ET.Element, local_name: str) -> str:
    for child in element.iter():
        if child is element:
            continue
        if _local_name(child.tag) == local_name:
            return "".join(child.itertext())
    return ""


def _atom_link(entry: ET.Element) -> str:
    fallback = ""
    for child in entry.iter():
        if _local_name(child.tag) != "link":
            continue
        href = str(child.attrib.get("href") or "").strip()
        rel = str(child.attrib.get("rel") or "").strip()
        if rel == "alternate" and href:
            return href
        if href and not fallback:
            fallback = href
    return fallback


def _arxiv_entry_url(entry: ET.Element) -> str:
    link = _atom_link(entry)
    if link:
        return link
    return _clean_text(_child_text(entry, "id"))


def _clean_text(value: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", str(value or "")).strip())


def _strip_markup(value: str) -> str:
    return re.sub(r"<[^>]+>", " ", value)


def _first_text(value: Any) -> str:
    if isinstance(value, list) and value:
        return _clean_text(str(value[0]))
    return _clean_text(str(value or ""))


def _normalized_text_list(value: Any) -> list[str]:
    if not value:
        return []
    items = value if isinstance(value, (list, tuple, set)) else [value]
    normalized: list[str] = []
    seen: set[str] = set()
    for item in items:
        text = str(item).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        normalized.append(text)
    return normalized


def _positive_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _crossref_date(message: dict[str, Any]) -> str:
    for key in ("published-print", "published-online", "published", "created", "issued"):
        date_parts = message.get(key, {}).get("date-parts") if isinstance(message.get(key), dict) else None
        if not date_parts or not isinstance(date_parts, list) or not date_parts[0]:
            continue
        parts = [int(part) for part in date_parts[0]]
        if len(parts) == 1:
            return f"{parts[0]:04d}"
        if len(parts) == 2:
            return f"{parts[0]:04d}-{parts[1]:02d}"
        return f"{parts[0]:04d}-{parts[1]:02d}-{parts[2]:02d}"
    return ""


def _extract_arxiv_id(value: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    parsed = urlparse(text)
    if "arxiv.org" in parsed.netloc:
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[0] in {"abs", "pdf"}:
            # Legacy identifiers include an archive segment (hep-th/9901001).
            return "/".join(parts[1:]).removesuffix(".pdf")
    match = re.search(r"(?i)([a-z-]+(?:\.[A-Z]{2})?/\d{7}(?:v\d+)?|\d{4}\.\d{4,5}(?:v\d+)?)", text)
    return match.group(1) if match else ""


def _normalize_doi(value: str) -> str:
    text = str(value or "").strip()
    text = re.sub(r"(?i)^doi:\s*", "", text)
    parsed = urlparse(text)
    if parsed.netloc.lower() in {"doi.org", "dx.doi.org"}:
        text = parsed.path.lstrip("/")
    return unquote(text).strip()


def _resolve_source_kind(source_kind: str, uri: str) -> str:
    lowered = uri.lower()
    if source_kind in {"rss", "arxiv", "doi", "github"}:
        return source_kind
    if "chatpaper.ai/" in lowered and ("/dashboard/arxiv" in lowered or _CHATPAPER_ARXIV_API_PATH in lowered):
        return "chatpaper_arxiv"
    if "github.com/" in lowered:
        return "github"
    if "arxiv.org/" in lowered or _extract_arxiv_id(uri):
        return "arxiv"
    if "doi.org/" in lowered or lowered.startswith("doi:") or re.match(r"^10\.\d{4,9}/", uri):
        return "doi"
    if lowered.startswith(("http://", "https://")):
        return "http"
    return source_kind


def _chatpaper_category_from_path(parts: list[str]) -> str:
    try:
        arxiv_index = parts.index("arxiv")
    except ValueError:
        return ""
    remainder = parts[arxiv_index + 1 :]
    if len(remainder) >= 2:
        return f"{remainder[0]}.{remainder[1]}"
    if len(remainder) == 1:
        return remainder[0]
    return ""


def _is_local_uri(uri: str) -> bool:
    parsed = urlparse(uri)
    return parsed.scheme in {"", "file"} or len(parsed.scheme) == 1


def _unsafe_literal_fetch_url(uri: str) -> bool:
    parsed = urlparse(str(uri or "").strip())
    if parsed.scheme not in {"http", "https"}:
        return False
    if parsed.username or parsed.password:
        return True
    hostname = (parsed.hostname or "").strip().lower()
    if hostname in {"localhost", "localhost.localdomain"}:
        return True
    try:
        address = ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        return False
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _github_title(normalized: dict[str, str]) -> str:
    base = f"{normalized.get('owner', '')}/{normalized.get('repo', '')}"
    kind = normalized.get("kind", "repo")
    if kind == "release":
        return f"{base} release {normalized.get('tag', '')}".strip()
    if kind in {"issue", "pull"}:
        return f"{base} {kind} {normalized.get('number', '')}".strip()
    return base
