import os
import re
import time
import json
import hashlib
import socket
import ipaddress
from urllib.parse import urlparse, urljoin, quote_plus
import feedparser
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from multi_source_verifier import (
    extract_search_query as _verifier_extract_search_query,
    fast_extract_keywords,
    live_search_by_keywords,
    deduplicate_articles,
    fetch_pib_rss,
    normalize_article,
    classify_source_tier,
    _split_rss_title_publisher,
    _canonical_url,
    _canonical_title,
    _clean_text,
    DEFAULT_HEADERS,
    STOPWORDS,
    CLAIM_VERIFICATION_CACHE,
    SOURCE_TIMEOUT_SECONDS,
    TOTAL_PIPELINE_BUDGET_SECONDS,
)
from concurrent.futures import ThreadPoolExecutor, wait

# Optional spaCy NER model
try:
    import spacy
    try:
        nlp = spacy.load("en_core_web_sm")
    except Exception:
        nlp = None
except ImportError:
    nlp = None

# Optional SerpAPI
try:
    from serpapi import GoogleSearch
except ImportError:
    GoogleSearch = None

# Optional Google GenAI SDK
try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
SERPAPI_API_KEY = os.getenv("SERPAPI_API_KEY")

MAX_URL_RESPONSE_BYTES = 512 * 1024  # 512 KB cap to protect serverless memory

if GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here" and genai:
    try:
        ai_client = genai.Client(api_key=GEMINI_API_KEY)
    except Exception as e:
        print(f"Failed to create genai client: {e}")
        ai_client = None
else:
    ai_client = None


class UnsafeUrlError(ValueError):
    """Raised when a user-submitted URL violates SSRF or scheme safety policies."""


def looks_like_url(text: str) -> bool:
    """Returns True if the trimmed single-line input appears to be a URL with scheme."""
    if not text:
        return False
    stripped = text.strip()
    if "\n" in stripped or " " in stripped:
        return False
    return bool(re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://\S+$", stripped))


def _is_ip_public(ip_str: str) -> bool:
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    return bool(ip_obj.is_global)


def is_safe_public_url(url: str) -> tuple:
    """
    Strictly validates a user-supplied URL to prevent SSRF attacks:
    - Allows only http:// and https:// schemes and standard ports (80/443)
    - Blocks localhost, .local, .internal, metadata hosts
    - Resolves DNS and ensures ALL returned IPs are public/global (no 127.0.0.1,
      10.x, 172.16-31.x, 192.168.x, 169.254.x, ::1, fc00::/7, fe80::/10)
    Returns (is_safe: bool, reason: str).
    """
    if not url or not isinstance(url, str):
        return False, "Empty or invalid URL."
    cleaned = url.strip()
    try:
        parsed = urlparse(cleaned)
    except Exception:
        return False, "Malformed URL syntax."

    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        return False, f"Blocked non-HTTP URL scheme '{scheme}'. Only http:// and https:// are permitted."

    hostname = (parsed.hostname or "").strip().lower().rstrip(".")
    if not hostname:
        return False, "URL is missing a valid public domain hostname."

    if parsed.port not in (None, 80, 443):
        return False, f"Blocked non-standard port ':{parsed.port}'. Only public web ports 80/443 are permitted."

    blocked_hosts = {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
    }
    if hostname in blocked_hosts or hostname.endswith((".local", ".internal", ".localhost", ".arpa")):
        return False, f"Blocked internal or restricted hostname '{hostname}'."

    # Check literal IP hostname first
    try:
        ipaddress.ip_address(hostname)
        if not _is_ip_public(hostname):
            return False, f"Blocked private, loopback, or internal IP address '{hostname}'."
        return True, ""
    except ValueError:
        pass

    # Resolve domain DNS and check every returned IP address
    try:
        addr_info = socket.getaddrinfo(hostname, parsed.port or (443 if scheme == "https" else 80))
    except socket.gaierror:
        return False, f"Could not resolve hostname '{hostname}'."

    if not addr_info:
        return False, f"No public IP addresses resolved for '{hostname}'."

    for entry in addr_info:
        resolved_ip = entry[4][0]
        # Strip IPv6 zone index if present
        resolved_ip = resolved_ip.split("%")[0]
        if not _is_ip_public(resolved_ip):
            return False, f"Blocked URL resolving to private/internal IP ({resolved_ip})."

    return True, ""


def _fallback_query_from_url(url: str) -> str:
    """Derives readable search keywords from a URL path slug if scraping is blocked."""
    try:
        parsed = urlparse(url)
        domain = (parsed.hostname or "").replace("www.", "")
        slug_words = [
            w for w in re.findall(r"[A-Za-z0-9]{3,}", parsed.path or "")
            if w.lower() not in {"news", "article", "articles", "story", "india", "world", "html", "amp", "post", "posts", "view"}
        ]
        if slug_words:
            return " ".join(slug_words[:8])
        return domain
    except Exception:
        return url[:100]


def extract_claim_from_url(url: str, timeout_budget: float = 4.0) -> dict:
    """
    SSRF-safe URL fetcher with 4-second timeout, 512 KB size limit, manual redirect
    re-validation, BeautifulSoup headline + body extraction, and graceful blocked fallback.
    Raises UnsafeUrlError if SSRF/unsafe URL rules are violated.
    """
    safe, reason = is_safe_public_url(url)
    if not safe:
        raise UnsafeUrlError(reason)

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.8",
    }

    current_url = url.strip()
    deadline = time.monotonic() + min(4.0, max(1.0, float(timeout_budget)))

    try:
        resp = None
        for _hop in range(4):
            remaining = deadline - time.monotonic()
            if remaining <= 0.3:
                raise requests.Timeout("URL fetch exceeded 4-second budget.")
            req_timeout = (min(2.0, remaining), min(3.5, remaining))
            resp = requests.get(
                current_url,
                headers=headers,
                timeout=req_timeout,
                allow_redirects=False,
                stream=True,
            )
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("Location")
                resp.close()
                if not loc:
                    break
                next_url = urljoin(current_url, loc)
                ok_redir, bad_reason = is_safe_public_url(next_url)
                if not ok_redir:
                    raise UnsafeUrlError(f"Unsafe redirect blocked: {bad_reason}")
                current_url = next_url
                continue
            break

        if resp is None or resp.status_code >= 400:
            code = resp.status_code if resp is not None else "unknown"
            slug_claim = _fallback_query_from_url(current_url)
            return {
                "url": current_url,
                "headline": "",
                "body": "",
                "extracted_text": slug_claim,
                "scrape_blocked": True,
                "note": f"Target site blocked direct scraping (HTTP {code}); verifying URL topic across independent channels.",
            }

        ctype = (resp.headers.get("Content-Type") or "").lower()
        if ctype and not any(t in ctype for t in ("text/html", "application/xhtml", "text/plain")):
            resp.close()
            slug_claim = _fallback_query_from_url(current_url)
            return {
                "url": current_url,
                "headline": "",
                "body": "",
                "extracted_text": slug_claim,
                "scrape_blocked": True,
                "note": "URL does not serve readable HTML/text; verifying topic from URL slug.",
            }

        # Stream-read strictly up to MAX_URL_RESPONSE_BYTES
        chunks = []
        total_bytes = 0
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                continue
            remaining_bytes = MAX_URL_RESPONSE_BYTES - total_bytes
            if remaining_bytes <= 0:
                break
            chunks.append(chunk[:remaining_bytes])
            total_bytes += len(chunks[-1])
            if time.monotonic() >= deadline:
                break
        resp.close()

        raw_html = b"".join(chunks).decode(resp.encoding or "utf-8", errors="replace")
        soup = BeautifulSoup(raw_html, "html.parser")

        # Extract headline (og:title -> h1 -> <title>)
        headline = ""
        og_title = soup.find("meta", attrs={"property": "og:title"})
        if og_title and og_title.get("content"):
            headline = og_title["content"].strip()
        if not headline:
            h1 = soup.find("h1")
            if h1:
                headline = h1.get_text(" ", strip=True)
        if not headline and soup.title:
            headline = soup.title.get_text(" ", strip=True)

        # Strip non-content elements and extract body paragraphs
        for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside"]):
            tag.decompose()
        container = soup.find("article") or soup
        paragraphs = [
            p.get_text(" ", strip=True)
            for p in container.find_all("p")
            if len(p.get_text(" ", strip=True)) >= 25
        ]
        body_text = " ".join(paragraphs)[:2200]
        combined = f"{headline}. {body_text}".strip(" .") if headline else body_text

        if not combined or len(combined) < 20:
            slug_claim = _fallback_query_from_url(current_url)
            return {
                "url": current_url,
                "headline": headline,
                "body": "",
                "extracted_text": headline or slug_claim,
                "scrape_blocked": True,
                "note": "Limited readable content extracted from page; verifying URL headline across independent channels.",
            }

        return {
            "url": current_url,
            "headline": headline[:240],
            "body": body_text[:2000],
            "extracted_text": combined[:2800],
            "scrape_blocked": False,
            "note": "",
        }
    except UnsafeUrlError:
        raise
    except Exception as e:
        slug_claim = _fallback_query_from_url(current_url)
        return {
            "url": current_url,
            "headline": "",
            "body": "",
            "extracted_text": slug_claim,
            "scrape_blocked": True,
            "note": f"Could not scrape URL directly ({type(e).__name__}); verifying topic from URL across independent channels.",
        }


def extract_search_query(claim_text: str, timeout_budget: float = 1.4) -> str:
    """
    Smart query-extraction helper:
    1. Cleans input and extracts 5-8 core keywords/entities using Gemini if active.
    2. Enriches or falls back via spaCy NER + fast stopword/keyword extraction
       so long raw sentences or paragraphs are never searched verbatim.
    """
    if not claim_text or not str(claim_text).strip():
        return ""

    query = _verifier_extract_search_query(
        str(claim_text),
        use_gemini=bool(ai_client),
        timeout_budget=timeout_budget,
    )

    if not ai_client and nlp is not None:
        try:
            doc = nlp(str(claim_text))
            selected_tokens = []
            seen_words = set()

            def _add_phrase(phrase: str):
                for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", phrase):
                    low = tok.lower().strip("'-")
                    if not low or (len(low) <= 1 and not low.isdigit()):
                        continue
                    if low in {"viral", "breaking", "urgent", "whatsapp", "forward", "forwards", "claims", "claim", "allegedly"}:
                        continue
                    if low not in seen_words:
                        seen_words.add(low)
                        selected_tokens.append(tok.strip("'-"))

            for ent in doc.ents:
                if ent.label_ in ("PERSON", "ORG", "GPE", "EVENT", "LOC", "PRODUCT", "NORP"):
                    _add_phrase(ent.text)

            for kw in fast_extract_keywords(str(claim_text), max_keywords=8).split():
                _add_phrase(kw)

            blended = " ".join(selected_tokens[:8]).strip()
            if blended:
                return blended
        except Exception:
            pass

    return query or fast_extract_keywords(str(claim_text), max_keywords=7)


def extract_entities(claim_text):
    """Extracts key entities/keywords from the claim to form a clean search query."""
    return extract_search_query(claim_text)


def search_live_news(query):
    """Uses SerpAPI (if key set) or concurrent multi-source search fallback."""
    clean_query = extract_search_query(query)
    if not SERPAPI_API_KEY or SERPAPI_API_KEY == "your_serpapi_api_key_here":
        articles = live_search_by_keywords(clean_query)
        return [a["url"] for a in articles[:5] if a.get("url")]

    params = {
        "engine": "google",
        "q": clean_query,
        "tbm": "nws",
        "api_key": SERPAPI_API_KEY,
        "num": 3,
    }
    try:
        search = GoogleSearch(params)
        results = search.get_dict()
        news_results = results.get("news_results", [])
        urls = [result["link"] for result in news_results[:3] if "link" in result]
        if not urls:
            organic_results = results.get("organic_results", [])
            urls = [result["link"] for result in organic_results[:3] if "link" in result]
        return urls
    except Exception as e:
        print(f"SerpAPI error: {e}")
        return []


def extract_page_content(url, timeout_budget: float = 3.5):
    """SSRF-safe paragraph extractor wrapper."""
    try:
        info = extract_claim_from_url(url, timeout_budget=timeout_budget)
        return (info.get("body") or info.get("extracted_text") or "")[:1500]
    except UnsafeUrlError:
        return ""
    except Exception as e:
        print(f"Error scraping {url}: {e}")
        return ""


def _active_channel_count() -> int:
    count = 10  # Google News IN 7d + IN + Global + FactCheck RSS + GDELT + PIB + Wikipedia + Inshorts x2 + OpenNews
    if os.getenv("NEWSAPI_KEY") and os.getenv("NEWSAPI_KEY") != "your_newsapi_key_here":
        count += 1
    if os.getenv("GOOGLE_FACT_CHECK_API_KEY") and os.getenv("GOOGLE_FACT_CHECK_API_KEY") != "your_fact_check_api_key_here":
        count += 1
    return count


_PURE_BAIT_LINE_RE = re.compile(
    r"^(?:urgent|alert|breaking|whatsapp|share|forward|must\s+(?:read|watch|share)|please\s+share)[\s!:\-]*$",
    re.I,
)


def _extract_factual_clauses(text: str) -> list:
    """Splits text into meaningful factual sentences/clauses, skipping pure forward-bait lines."""
    raw_parts = re.split(r"(?<=[.!?])\s+|\s*[\r\n;]+\s*", (text or "").strip())
    clauses = []
    for part in raw_parts:
        cleaned = re.sub(
            r"^(?:urgent(?:\s+whatsapp)?\s+alert|share\s+immediately\s+before\s+deleted|forward\s+to\s+everyone|breaking\s+today)\s*[!:\-]*\s*",
            "",
            part.strip(" \t\r\n.-"),
            flags=re.I,
        ).strip()
        if not cleaned or len(cleaned) < 16 or _PURE_BAIT_LINE_RE.match(cleaned):
            continue
        if len(cleaned.split()) <= 6 and any(w in cleaned.lower() for w in ("share", "deleted", "forward", "alert")):
            if not any(ch.isupper() and i > 0 for i, ch in enumerate(cleaned)):
                continue
        clauses.append(cleaned)
    return clauses[:3]


def retrieve_claim_evidence(claim_text: str, headline: str = "", timeout_budget: float = 3.8) -> tuple:
    """
    Retrieves live multi-source evidence. When a forward/article contains multiple
    distinct factual claims (or a clean URL headline), queries them in parallel
    within `timeout_budget` so mixed multi-claim forwards are verified accurately.
    Returns (primary_query: str, deduplicated_articles: list).
    """
    clauses = _extract_factual_clauses(claim_text)
    queries = []

    if headline and len(headline.strip()) >= 8:
        hq = fast_extract_keywords(headline.strip(), max_keywords=7)
        if hq:
            queries.append(hq)

    if len(clauses) >= 2:
        for cl in clauses[:2]:
            cq = fast_extract_keywords(cl, max_keywords=7)
            if cq and cq not in queries:
                queries.append(cq)
    elif not queries:
        q = extract_search_query(claim_text, timeout_budget=min(1.2, timeout_budget * 0.3))
        if q:
            queries.append(q)

    if not queries:
        fallback = fast_extract_keywords(claim_text, max_keywords=7) or (claim_text or "").strip()[:100]
        queries = [fallback] if fallback else []

    if not queries:
        return "", []

    import multi_source_verifier as _msv

    primary_query = queries[0]
    if len(queries) == 1:
        articles = _msv.live_search_by_keywords(primary_query, timeout_budget=timeout_budget)
        return primary_query, articles

    all_hits = []
    merged_stats = {
        "Google News": {"hits": 0, "latency_ms": 0, "status": "checked"},
        "Fact-Checkers": {"hits": 0, "latency_ms": 0, "status": "checked"},
        "GDELT": {"hits": 0, "latency_ms": 0, "status": "checked"},
        "PIB": {"hits": 0, "latency_ms": 0, "status": "checked"},
        "Wikipedia": {"hits": 0, "latency_ms": 0, "status": "checked"},
    }
    sub_budget = max(1.0, float(timeout_budget) - 0.15)

    def _run_with_stats(q_str):
        arts = _msv.live_search_by_keywords(q_str, timeout_budget=sub_budget)
        st = _msv.get_last_channel_stats()
        return arts, st

    executor = ThreadPoolExecutor(max_workers=len(queries[:2]))
    try:
        futs = [executor.submit(_run_with_stats, q) for q in queries[:2]]
        done, not_done = wait(futs, timeout=float(timeout_budget))
        for fut in done:
            try:
                res, st = fut.result()
                if res:
                    all_hits.extend(res)
                for k, v in (st or {}).items():
                    if k in merged_stats:
                        merged_stats[k]["hits"] += int(v.get("hits", 0))
                        merged_stats[k]["latency_ms"] = max(merged_stats[k]["latency_ms"], int(v.get("latency_ms", 0)))
                        if v.get("hits", 0) > 0:
                            merged_stats[k]["status"] = "ok"
                        elif merged_stats[k]["status"] == "checked" and v.get("status") in ("timeout", "error"):
                            merged_stats[k]["status"] = v["status"]
            except Exception as e:
                print(f"[retrieve_claim_evidence] Worker error: {e}")
        for fut in not_done:
            fut.cancel()
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    _msv._last_channel_stats_tls.stats = merged_stats
    return primary_query, deduplicate_articles(all_hits, query=" ".join(queries[:2]))


def fact_check_claim(claim: str, use_cache: bool = True):
    """
    Unified Public-Launch Live Web RAG Fact-Checking Pipeline:
    - Accepts raw claim text OR a public http(s):// URL (with strict SSRF validation)
    - Uses 10-minute normalized TTL cache to protect quota on trending rumors
    - Stays bounded strictly within TOTAL_PIPELINE_BUDGET_SECONDS (7.5s < 8s)
    - Returns atomic sub-claims, viral_risk, out_of_context_date, whats_true,
      whats_false_or_missing, source_stances, and offline fallback metadata.
    """
    from ml_model import FakeNewsModel

    raw_input = (claim or "").strip()
    if looks_like_url(raw_input):
        safe, reason = is_safe_public_url(raw_input)
        if not safe:
            raise UnsafeUrlError(reason)

    cache_key = CLAIM_VERIFICATION_CACHE.make_key(raw_input, "", scope="live_rag")
    if use_cache:
        cached_hit = CLAIM_VERIFICATION_CACHE.get(cache_key)
        if cached_hit is not None:
            return cached_hit

    deadline = time.monotonic() + TOTAL_PIPELINE_BUDGET_SECONDS
    url_info = None
    claim_for_analysis = raw_input
    url_headline = ""

    if looks_like_url(raw_input):
        url_budget = max(1.5, min(4.0, deadline - time.monotonic() - 3.5))
        url_info = extract_claim_from_url(raw_input, timeout_budget=url_budget)
        claim_for_analysis = url_info.get("extracted_text") or raw_input
        url_headline = url_info.get("headline") or ""

    query = ""
    articles = []
    live_error = None
    search_budget = max(1.0, min(3.8, deadline - time.monotonic() - 1.6))
    try:
        query, articles = retrieve_claim_evidence(
            claim_for_analysis, headline=url_headline, timeout_budget=search_budget
        )
    except Exception as e:
        live_error = str(e)
        print(f"Error fetching live articles: {e}")

    helper = FakeNewsModel()
    channels_checked = _active_channel_count()
    from ml_model import _get_current_dates
    dates = _get_current_dates()
    claim_sha256 = hashlib.sha256(raw_input.encode("utf-8")).hexdigest()

    if articles:
        top_articles = articles[:8]
        rag_budget = max(0.0, deadline - time.monotonic() - 0.15)
        rag_out = helper._run_gemini_rag(
            claim_for_analysis,
            top_articles,
            {"channel_name": "Live Multi-Source Search", "status": "Web Retrieval Active", "trust_score": 50},
            timeout_budget=rag_budget,
        )
        if rag_out is not None:
            mode = "rag_live"
            offline_fallback = False
            data = rag_out
            ai_disabled = False
        else:
            data = helper._synthesize_live_evidence_no_llm(claim_for_analysis, top_articles)
            mode = "offline_fallback" if ai_client is not None else "live_evidence_fallback"
            offline_fallback = (mode == "offline_fallback")
            ai_disabled = (ai_client is None)

        formatted_articles = helper._format_supporting_sources(top_articles, data["source_stances"])
        urls = [a["url"] for a in formatted_articles if a.get("url")]
        from multi_source_verifier import get_last_channel_stats

        payload = {
            "verdict": data["verdict"],
            "verification_status": data["verdict"],
            "confidence": int(data["confidence"]),
            "confidence_score": int(data["confidence"]),
            "viral_risk": data["viral_risk"],
            "out_of_context_date": bool(data["out_of_context_date"]),
            "whats_true": data["whats_true"],
            "whats_false_or_missing": data["whats_false_or_missing"],
            "summary": data["summary"],
            "reasoning": data["summary"],
            "atomic_claims": data["atomic_claims"],
            "source_stances": data["source_stances"],
            "supporting_sources": urls,
            "raw_articles": formatted_articles,
            "extracted_query": query,
            "claim_sha256": claim_sha256,
            "verified_at_utc": dates["utc_str"],
            "verified_at_ist": dates["ist_str"],
            "url_info": url_info,
            "channel_stats": get_last_channel_stats(),
            "mode": mode,
            "offline_fallback": offline_fallback,
            "cached": False,
            "ai_disabled": ai_disabled,
            "channels_checked": channels_checked,
        }
        if use_cache:
            CLAIM_VERIFICATION_CACHE.set(cache_key, payload)
        return payload

    reason = live_error if live_error else "no matching live articles found"
    off = helper._offline_tfidf_fallback(claim_for_analysis, helper.verifier.verify_source(None), reason)
    fallback_payload = {
        "verdict": off["verdict"],
        "verification_status": off["verdict"],
        "confidence": off["confidence"],
        "confidence_score": off["confidence"],
        "viral_risk": off["viral_risk"],
        "out_of_context_date": False,
        "whats_true": off["whats_true"],
        "whats_false_or_missing": off["whats_false_or_missing"],
        "summary": off["summary"],
        "reasoning": off["summary"],
        "atomic_claims": off["atomic_claims"],
        "source_stances": [],
        "supporting_sources": [],
        "raw_articles": [],
        "extracted_query": query,
        "claim_sha256": claim_sha256,
        "verified_at_utc": dates["utc_str"],
        "verified_at_ist": dates["ist_str"],
        "url_info": url_info,
        "channel_stats": {},
        "mode": "offline_fallback",
        "offline_fallback": True,
        "cached": False,
        "ai_disabled": (ai_client is None),
        "channels_checked": channels_checked,
    }
    if use_cache:
        CLAIM_VERIFICATION_CACHE.set(cache_key, fallback_payload)
    return fallback_payload


# ==========================================================================
# Live Search Tab: Real-Time News Briefing Engine (Freshness-First + Gemini)
# ==========================================================================

_BRIEFING_SOURCE_TIMEOUT_SECONDS = 4.0

_BRIEFING_FILLER_RE = re.compile(
    r"\b(?:what\s+(?:happened|is\s+happening|are\s+the)|tell\s+me\s+about|give\s+me|"
    r"in\s+the\s+last\s+24\s*hours?|last\s+24\s*hours?|past\s+24\s*hours?|24\s*hours?|24h|24\s*hrs|"
    r"in\s+the\s+last\s+7\s*days?|last\s+7\s*days?|past\s+week|this\s+week|right\s+now|"
    r"today|latest|current|breaking|top\s+news|updates?\s+on|news\s+about)\b",
    re.I,
)


def resolve_briefing_timeframe(query: str, explicit_timeframe: str = None) -> str:
    """
    Resolves timeframe into '24h', '7d', or 'any'.
    Defaults to '24h' automatically when query mentions '24 hours', 'today',
    'right now', 'latest', or 'breaking'.
    """
    tf = (explicit_timeframe or "").strip().lower()
    if tf in ("24h", "7d", "any"):
        return tf

    q_low = (query or "").lower()
    if any(
        cue in q_low
        for cue in ("24 hours", "24 hour", "24h", "24 hrs", "today", "right now", "latest", "breaking", "tonight", "this morning")
    ):
        return "24h"
    if any(cue in q_low for cue in ("7 days", "7d", "this week", "past week", "last week")):
        return "7d"
    return "any"


def extract_briefing_query(query: str) -> str:
    """Cleans natural-language briefing prompts into crisp search keywords."""
    raw = (query or "").strip()
    if not raw:
        return ""
    stripped = _BRIEFING_FILLER_RE.sub(" ", raw)
    stripped = re.sub(r"[?!.,;:\"'()\[\]]+", " ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()

    tokens = [
        tok for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", stripped)
        if tok.lower() not in STOPWORDS and (len(tok) > 1 or tok.isdigit())
    ]
    if len(tokens) > 7:
        kw = fast_extract_keywords(stripped, max_keywords=7)
        if kw:
            return kw
    if tokens:
        return " ".join(tokens[:7])
    return fast_extract_keywords(raw, max_keywords=7) or raw[:80]


def _fetch_briefing_google_rss(query: str, timeframe: str, edition: str = "IN", limit: int = 10) -> list:
    """Freshness-scoped Google News RSS fetch (supports when:1d and when:7d)."""
    if not query:
        return []
    q_scoped = query
    if timeframe == "24h":
        q_scoped = f"{query} when:1d"
    elif timeframe == "7d":
        q_scoped = f"{query} when:7d"

    if edition.upper() == "IN":
        url = f"https://news.google.com/rss/search?q={quote_plus(q_scoped)}&hl=en-IN&gl=IN&ceid=IN:en"
    else:
        url = f"https://news.google.com/rss/search?q={quote_plus(q_scoped)}&hl=en-US&gl=US&ceid=US:en"

    results = []
    try:
        resp = requests.get(url, timeout=_BRIEFING_SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code != 200:
            return results
        feed = feedparser.parse(resp.content)
        for entry in feed.get("entries", [])[:limit]:
            explicit_src = ""
            if hasattr(entry, "source") and isinstance(entry.source, dict):
                explicit_src = entry.source.get("title", "")
            title, publisher = _split_rss_title_publisher(entry.get("title", ""), explicit_src)
            snippet = _clean_text(entry.get("summary", "") or title)
            art = normalize_article(
                title=title,
                url=entry.get("link", ""),
                publisher=publisher,
                published_date=entry.get("published", ""),
                snippet=snippet[:280] if snippet else title,
            )
            art["published_at"] = art["published_date"]
            results.append(art)
    except Exception as e:
        print(f"[Briefing-GoogleNews-{edition}] Timeout/Error: {e}")
    return results


def _format_gdelt_seendate(seendate: str) -> str:
    """Formats GDELT seendate (e.g., 20261205T143000Z) while retaining HH:MM UTC."""
    s = (seendate or "").strip()
    m = re.match(r"^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})", s)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)} UTC"
    if len(s) >= 8 and s[:8].isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _fetch_briefing_gdelt(query: str, timeframe: str, limit: int = 12) -> list:
    """GDELT 2.0 DOC API sorted newest-first with optional timespan=24h or 7d."""
    if not query:
        return []
    terms = [t for t in re.findall(r"[A-Za-z0-9]+", query) if len(t) >= 2]
    if not terms:
        return []
    gdelt_query = " ".join(terms[:6])
    url = (
        f"https://api.gdeltproject.org/api/v2/doc/doc?"
        f"query={quote_plus(gdelt_query)}&mode=artlist&maxrecords={limit}&sort=DateDesc&format=json"
    )
    if timeframe == "24h":
        url += "&timespan=24h"
    elif timeframe == "7d":
        url += "&timespan=7d"

    results = []
    try:
        resp = requests.get(url, timeout=_BRIEFING_SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code != 200 or not resp.text.strip().startswith("{"):
            return results
        data = resp.json()
        for art_raw in data.get("articles", [])[:limit]:
            domain = art_raw.get("domain", "") or "GDELT News"
            pub_at = _format_gdelt_seendate(art_raw.get("seendate", ""))
            art = normalize_article(
                title=art_raw.get("title", ""),
                url=art_raw.get("url", ""),
                publisher=domain,
                published_date=pub_at,
                snippet=f"Reported by {domain} ({art_raw.get('sourcecountry', 'Global')}).",
            )
            art["published_at"] = art["published_date"]
            results.append(art)
    except Exception as e:
        print(f"[Briefing-GDELT] Timeout/Error: {e}")
    return results


BRIEFING_CATEGORY_CONFIG = {
    "All": {
        "query": "India world breaking news headlines",
        "persona": "General Reader: highlight the top high-impact national and international events chronologically.",
        "subtopics": {},
        "keywords": (),
    },
    "Defense & Security": {
        "query": "India defence military security Ministry of Defence",
        "persona": "Defense & Security Analyst: highlight military deployments, procurement deals, joint exercises, DRDO/HAL tests, and strategic security policy.",
        "subtopics": {
            "All Defense": "India defence military security Ministry of Defence",
            "Indian Army/Navy/IAF": "Indian Army Indian Navy Indian Air Force IAF defence operations",
            "DRDO & Tech": "DRDO HAL missile defence technology indigenous India",
            "Global Defense": "global defense NATO Pentagon military security defense procurement",
        },
        "keywords": ("defense", "defence", "military", "army", "navy", "iaf", "air force", "drdo", "missile", "hal", "tejas", "pentagon", "nato", "border", "security"),
    },
    "Sports": {
        "query": "India sports cricket football hockey badminton match results",
        "persona": "Sports Desk Reader: highlight live match results, final scores, upcoming fixtures, tournament standings, and standout player performances.",
        "subtopics": {
            "All Sports": "India sports cricket football hockey badminton tournament match",
            "Cricket": "India cricket BCCI IPL test match ODI T20 score",
            "Football": "football ISL FIFA Premier League Champions League match result",
            "Hockey": "Indian hockey Hockey India FIH Pro League match result",
            "Badminton": "Indian badminton BWF PV Sindhu Lakshya Sen Satwik Chirag",
        },
        "keywords": ("sports", "cricket", "ipl", "bcci", "football", "fifa", "isl", "premier league", "hockey", "fih", "badminton", "bwf", "tennis", "olympics", "match", "tournament"),
    },
    "Tech & AI": {
        "query": "technology artificial intelligence cybersecurity AI chips startups",
        "persona": "Tech & AI Reader: highlight model releases, developer tools, semiconductor news, cybersecurity advisories, and major tech policy shifts.",
        "subtopics": {
            "All Tech & AI": "technology artificial intelligence cybersecurity AI startups",
            "Artificial Intelligence": "artificial intelligence LLM Gemini OpenAI AI models",
            "Cybersecurity": "cybersecurity data breach vulnerability zero-day CERT-In",
            "Startups & Chips": "semiconductors chips startups SaaS cloud India tech",
        },
        "keywords": ("ai", "artificial intelligence", "llm", "tech", "technology", "cybersecurity", "cyber", "hack", "breach", "chip", "semiconductor", "startup", "software", "gemini", "openai"),
    },
    "Business": {
        "query": "India business economy RBI Sensex Nifty corporate markets",
        "persona": "Business & Markets Reader: highlight market movements, RBI monetary policy signals, inflation/GDP data, corporate earnings, and M&A deals.",
        "subtopics": {
            "All Business": "India business economy RBI Sensex Nifty markets",
            "Markets & Sensex": "Sensex Nifty BSE NSE stock market rupee rally",
            "RBI & Economy": "RBI monetary policy repo rate inflation GDP India economy",
            "Deals & Earnings": "corporate earnings IPO merger acquisition investment India",
        },
        "keywords": ("business", "economy", "rbi", "sensex", "nifty", "stock", "market", "gdp", "inflation", "ipo", "bank", "repo rate", "earnings", "rupee"),
    },
    "World": {
        "query": "world news geopolitics diplomacy international summit",
        "persona": "International Affairs Reader: highlight diplomatic summits, geopolitical shifts, treaties, elections, and major cross-border developments.",
        "subtopics": {
            "All World": "world news geopolitics diplomacy international developments",
            "Geopolitics": "geopolitics diplomacy UN sanctions international security",
            "Asia-Pacific": "Asia Pacific Indo-Pacific China Japan ASEAN news",
            "US & Europe": "United States Europe EU UK foreign policy summit",
        },
        "keywords": ("world", "global", "geopolitics", "diplomacy", "un", "europe", "china", "russia", "ukraine", "middle east", "gaza", "us election", "summit"),
    },
    "Science & Space": {
        "query": "ISRO NASA space mission science discovery research",
        "persona": "Science & Space Reader: highlight rocket launches, ISRO/NASA mission milestones, peer-reviewed discoveries, and climate or biotech findings.",
        "subtopics": {
            "All Science & Space": "ISRO NASA space launch scientific discovery research",
            "ISRO & Space": "ISRO Gaganyaan Chandrayaan Aditya NASA SpaceX launch",
            "Climate & Earth": "climate change weather science glacier monsoon study",
            "Health & Biotech": "medical research biotech vaccine genome clinical breakthrough",
        },
        "keywords": ("science", "space", "isro", "nasa", "spacex", "rocket", "satellite", "moon", "mars", "chandrayaan", "gaganyaan", "climate", "biotech", "discovery"),
    },
    "Weather & Travel": {
        "query": "India weather IMD snowfall rainfall highway flight travel advisory",
        "persona": "Weather & Travel Reader: highlight current IMD alerts, snowfall/rain conditions, road and highway closures, flight delays, and official travel advisories.",
        "subtopics": {
            "All Weather & Travel": "India weather IMD snowfall rain highway flight advisory",
            "IMD & Snowfall": "IMD weather alert snowfall cold wave heatwave rain India",
            "Highways & Flights": "highway road closure landslide flight delay airport advisory India",
            "Travel Advisories": "travel advisory railway train delay tourism Manali Shimla Kashmir",
        },
        "keywords": ("weather", "imd", "snowfall", "snow", "rain", "monsoon", "cyclone", "flood", "heatwave", "manali", "shimla", "rohtang", "atal tunnel", "highway", "road", "flight", "train", "travel", "airport"),
    },
}


def resolve_briefing_routing(
    query: str,
    explicit_category: str = None,
    explicit_subtopic: str = None,
    favorites: list = None,
) -> dict:
    """
    Resolves category, subtopic, search query strings, and Gemini persona instructions.
    Supports 'My Taste' multi-favorite blending and automatic category inference from free-form questions.
    """
    raw_q = (query or "").strip()
    cat = (explicit_category or "").strip()
    sub = (explicit_subtopic or "").strip()

    valid_cats = [k for k in BRIEFING_CATEGORY_CONFIG.keys() if k != "All"]
    clean_favs = [c for c in (favorites or []) if c in valid_cats][:3]

    # 1. My Taste personalized multi-category briefing
    if cat == "My Taste" and clean_favs:
        sub_queries = []
        personas = []
        for fav in clean_favs:
            cfg = BRIEFING_CATEGORY_CONFIG[fav]
            fav_q = cfg["query"]
            if raw_q:
                eq = extract_briefing_query(raw_q)
                fav_q = f"{eq} {fav.split('&')[0].strip()}".strip() if eq else fav_q
            sub_queries.append((fav, fav_q))
            personas.append(cfg["persona"])
        display_label = raw_q or f"My Taste ({', '.join(clean_favs)})"
        return {
            "category": "My Taste",
            "subtopic": ", ".join(clean_favs),
            "favorites": clean_favs,
            "search_queries": sub_queries,
            "primary_query": raw_q or " ".join(clean_favs),
            "display_topic": display_label,
            "persona": "Personalized Multi-Topic Briefing blending user's selected interests ("
            + "; ".join(personas)
            + "). Tag or focus highlights clearly around those interests.",
            "inferred": False,
        }

    inferred = False
    if not cat or cat not in BRIEFING_CATEGORY_CONFIG or (cat == "All" and raw_q):
        q_low = raw_q.lower()
        # Infer best matching category + subtopic from free-form question
        best_cat = None
        best_score = 0
        for cname, cfg in BRIEFING_CATEGORY_CONFIG.items():
            if cname == "All":
                continue
            score = sum(1 for kw in cfg["keywords"] if kw in q_low)
            if score > best_score:
                best_score = score
                best_cat = cname
        if best_cat and best_score >= 1:
            cat = best_cat
            inferred = True
        elif not cat or cat not in BRIEFING_CATEGORY_CONFIG:
            cat = "All"

    cfg = BRIEFING_CATEGORY_CONFIG[cat]
    sub_map = cfg.get("subtopics") or {}
    if sub not in sub_map:
        sub = ""
        if inferred and sub_map and raw_q:
            q_low = raw_q.lower()
            for sname, squery in sub_map.items():
                if sname.startswith("All "):
                    continue
                if any(tok in q_low for tok in sname.lower().replace("/", " ").split() if len(tok) >= 3):
                    sub = sname
                    break

    if raw_q:
        eq = extract_briefing_query(raw_q)
        search_q = eq or (sub_map.get(sub) if sub else cfg["query"])
        display_topic = raw_q
    else:
        search_q = sub_map.get(sub) if sub else cfg["query"]
        display_topic = f"{cat} — {sub}" if sub and not sub.startswith("All ") else cat

    return {
        "category": cat,
        "subtopic": sub,
        "favorites": clean_favs,
        "search_queries": [(cat, search_q)],
        "primary_query": search_q,
        "display_topic": display_topic,
        "persona": cfg["persona"],
        "inferred": inferred,
    }


def fetch_fresh_news_articles(
    query: str,
    timeframe: str = None,
    timeout_budget: float = 4.0,
    max_articles: int = 12,
    category: str = None,
    subtopic: str = None,
    favorites: list = None,
) -> dict:
    """
    Freshness-first concurrent fetch across Google News RSS (IN & Global),
    GDELT 2.0 DOC API, and PIB Press Releases RSS (4s max timeout per source).
    Supports category/subtopic routing and 'My Taste' multi-favorite queries.
    Deduplicates by URL/headline, sorts newest-first, and keeps top 10-12 articles.
    """
    from ml_model import _parse_article_date

    resolved_tf = resolve_briefing_timeframe(query, timeframe)
    routing = resolve_briefing_routing(
        query,
        explicit_category=category,
        explicit_subtopic=subtopic,
        favorites=favorites,
    )
    query_pairs = routing["search_queries"]
    search_query = routing["primary_query"]
    if not search_query:
        return {
            "query": "",
            "timeframe": resolved_tf,
            "routing": routing,
            "articles": [],
            "channel_stats": {},
        }

    tasks = []
    if len(query_pairs) > 1:
        # My Taste multi-category parallel fetch (stays strictly within 4s budget)
        for fav_name, fav_q in query_pairs[:3]:
            tasks.append((f"Google News ({fav_name})", lambda fq=fav_q: _fetch_briefing_google_rss(fq, resolved_tf, edition="IN", limit=6)))
            tasks.append((f"GDELT ({fav_name})", lambda fq=fav_q: _fetch_briefing_gdelt(fq, resolved_tf, limit=6)))
        tasks.append(("PIB", lambda: fetch_pib_rss(search_query, limit=5)))
    else:
        tasks = [
            ("Google News (IN)", lambda: _fetch_briefing_google_rss(search_query, resolved_tf, edition="IN", limit=10)),
            ("Google News (Global)", lambda: _fetch_briefing_google_rss(search_query, resolved_tf, edition="GLOBAL", limit=6)),
            ("GDELT", lambda: _fetch_briefing_gdelt(search_query, resolved_tf, limit=12)),
            ("PIB", lambda: fetch_pib_rss(search_query, limit=6)),
        ]

    stats = {
        name: {"hits": 0, "latency_ms": 0, "status": "checked"}
        for name, _ in tasks
    }

    def _run_timed(fn):
        t0 = time.perf_counter()
        res = fn()
        return res, int((time.perf_counter() - t0) * 1000)

    raw_articles = []
    executor = ThreadPoolExecutor(max_workers=min(6, len(tasks)))
    try:
        future_map = {executor.submit(_run_timed, fn): name for name, fn in tasks}
        done, not_done = wait(list(future_map.keys()), timeout=float(timeout_budget))
        for fut in done:
            name = future_map[fut]
            try:
                res, elapsed_ms = fut.result()
                stats[name]["latency_ms"] = elapsed_ms
                if res:
                    stats[name]["hits"] = len(res)
                    stats[name]["status"] = "ok"
                    raw_articles.extend(res)
            except Exception as e:
                stats[name]["status"] = "error"
                print(f"[Briefing-{name}] Worker error: {e}")
        for fut in not_done:
            name = future_map[fut]
            fut.cancel()
            stats[name]["status"] = "timeout"
            stats[name]["latency_ms"] = int(float(timeout_budget) * 1000)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    # Deduplicate by canonical URL & normalized headline
    seen_urls = set()
    seen_titles = set()
    deduped = []
    all_q_str = " ".join(q for _, q in query_pairs)
    q_tokens = set(re.findall(r"[a-z0-9]+", all_q_str.lower())) - STOPWORDS
    tier_weight = {
        "Official / Fact-Check": 3,
        "Trusted News": 2,
        "General Web": 1,
    }

    for art in raw_articles:
        url = (art.get("url") or "").strip()
        title = (art.get("title") or "").strip()
        if not url or not title:
            continue
        c_url = _canonical_url(url)
        c_title = _canonical_title(title)
        if not c_title or c_url in seen_urls or c_title in seen_titles:
            continue
        seen_urls.add(c_url)
        seen_titles.add(c_title)

        pub_str = art.get("published_at") or art.get("published_date") or "Recent"
        dt = _parse_article_date(pub_str)
        hay = f"{title} {art.get('snippet', '')}".lower()
        overlap = sum(1 for tok in q_tokens if tok in hay) if q_tokens else 1

        clean_item = {
            "title": title,
            "publisher": art.get("publisher") or "News Outlet",
            "published_at": pub_str,
            "published_date": pub_str,
            "url": url,
            "snippet": art.get("snippet") or title,
            "source_tier": art.get("source_tier") or classify_source_tier(art.get("publisher", ""), url),
            "_sort_ts": dt.timestamp() if dt else 0.0,
            "_sort_rel": overlap,
            "_sort_tier": tier_weight.get(art.get("source_tier", "General Web"), 1),
        }
        deduped.append(clean_item)

    if q_tokens:
        matched = [a for a in deduped if a["_sort_rel"] >= 1]
        if len(matched) >= 5:
            deduped = matched

    deduped.sort(
        key=lambda a: (a["_sort_ts"], a["_sort_rel"], a["_sort_tier"]),
        reverse=True,
    )

    top_articles = []
    for item in deduped[:max_articles]:
        top_articles.append({
            "title": item["title"],
            "publisher": item["publisher"],
            "published_at": item["published_at"],
            "published_date": item["published_date"],
            "url": item["url"],
            "snippet": item["snippet"],
            "source_tier": item["source_tier"],
        })

    return {
        "query": search_query,
        "timeframe": resolved_tf,
        "routing": routing,
        "articles": top_articles,
        "channel_stats": stats,
    }


def _generate_briefing_with_gemini(
    user_query: str,
    timeframe: str,
    articles: list,
    dates: dict,
    timeout_budget: float = 3.2,
    routing: dict = None,
):
    """
    Uses Gemini 2.5 Flash to synthesize retrieved live articles into a strict JSON
    news briefing (`overview` + 5-10 sourced `bulletins`), tailored to the reader's
    category/subtopic persona and strictly grounded in retrieved URLs.
    """
    wait_limit = float(timeout_budget)
    if not ai_client or not types or not articles or wait_limit < 0.8:
        return None

    routing = routing or {}
    cat_label = routing.get("category") or "All"
    sub_label = routing.get("subtopic") or ""
    persona = routing.get("persona") or BRIEFING_CATEGORY_CONFIG["All"]["persona"]
    topic_label = routing.get("display_topic") or user_query
    cat_context = f"{cat_label} ({sub_label})" if sub_label else cat_label

    tf_label = {"24h": "Last 24 hours", "7d": "Last 7 days", "any": "Latest available coverage"}.get(timeframe, "Latest")
    article_lines = []
    url_lookup = {}
    for idx, art in enumerate(articles[:12], 1):
        art_url = art["url"]
        url_lookup[art_url] = art
        article_lines.append(
            f"[{idx}] Publisher: {art['publisher']} | Published: {art['published_at']}\n"
            f"Headline: {art['title']}\n"
            f"Snippet: {art['snippet']}\n"
            f"URL: {art_url}"
        )
    articles_block = "\n\n".join(article_lines)

    prompt = f"""You are RumorBuster Live News Briefing Engine.
Today's Reference Date: {dates['ist_str']} ({dates['utc_str']})
Requested Timeframe: {tf_label}
Category / Focus: {cat_context}
Reader Persona Guidance: {persona}
User Query / Topic: {topic_label}

Retrieved Live News Articles (sorted newest-first):
{articles_block}

Instructions:
1. Write a concise 2-3 sentence `overview` tailored to the Reader Persona Guidance above, directly answering the user's question/topic based ONLY on the retrieved articles. Do NOT judge True/Fake and do NOT invent external facts.
2. Produce between 5 and 10 key `bulletins` covering the most important, distinct updates tailored to this category (or as many as exist if fewer than 5 articles were retrieved).
3. For every bulletin object provide:
   - `headline`: short, scannable title
   - `summary`: 1-2 sentence factual takeaway strictly from the article
   - `publisher`: exact publisher name
   - `published_at`: exact published date/time string from the article
   - `url`: EXACT verbatim URL from one of the retrieved articles above (never invent or alter a URL)."""

    def _invoke():
        return ai_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema={
                    "type": "OBJECT",
                    "properties": {
                        "overview": {"type": "STRING"},
                        "bulletins": {
                            "type": "ARRAY",
                            "items": {
                                "type": "OBJECT",
                                "properties": {
                                    "headline": {"type": "STRING"},
                                    "summary": {"type": "STRING"},
                                    "publisher": {"type": "STRING"},
                                    "published_at": {"type": "STRING"},
                                    "url": {"type": "STRING"},
                                },
                                "required": ["headline", "summary", "publisher", "published_at", "url"],
                            },
                        },
                    },
                    "required": ["overview", "bulletins"],
                },
            ),
        )

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        fut = executor.submit(_invoke)
        done, _ = wait([fut], timeout=wait_limit)
        if fut not in done:
            fut.cancel()
            print(f"[live_search] Gemini briefing timed out after {wait_limit:.2f}s.")
            return None

        parsed = json.loads(fut.result().text)
        overview = (parsed.get("overview") or "").strip()
        raw_bulletins = parsed.get("bulletins") or []

        valid_bulletins = []
        used_urls = set()
        for b in raw_bulletins[:10]:
            if not isinstance(b, dict):
                continue
            b_url = (b.get("url") or "").strip()
            matched_art = url_lookup.get(b_url)
            if not matched_art:
                # Match by canonical URL or publisher/headline fallback inside retrieved set only
                c_b_url = _canonical_url(b_url)
                for candidate in articles:
                    if _canonical_url(candidate["url"]) == c_b_url:
                        matched_art = candidate
                        break
            if not matched_art:
                continue

            headline = (b.get("headline") or "").strip() or matched_art["title"]
            summary = (b.get("summary") or "").strip() or matched_art["snippet"]
            valid_bulletins.append({
                "headline": headline,
                "summary": summary,
                "publisher": (b.get("publisher") or "").strip() or matched_art["publisher"],
                "published_at": (b.get("published_at") or "").strip() or matched_art["published_at"],
                "url": matched_art["url"],
            })
            used_urls.add(matched_art["url"])

        # Guarantee 5-10 bulletins whenever enough articles exist
        target_min = min(5, len(articles))
        for art in articles:
            if len(valid_bulletins) >= target_min:
                break
            if art["url"] not in used_urls:
                valid_bulletins.append({
                    "headline": art["title"],
                    "summary": art["snippet"] if art["snippet"] and art["snippet"] != art["title"] else f"Reported by {art['publisher']}.",
                    "publisher": art["publisher"],
                    "published_at": art["published_at"],
                    "url": art["url"],
                })
                used_urls.add(art["url"])

        if not overview or not valid_bulletins:
            return None

        return {
            "overview": overview,
            "bulletins": valid_bulletins[:10],
        }
    except Exception as e:
        print(f"[live_search] Gemini briefing error: {e}")
        return None
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _build_feed_fallback_briefing(user_query: str, timeframe: str, articles: list, dates: dict) -> dict:
    """
    Deterministic RSS/GDELT/PIB briefing fallback when Gemini is unavailable or times out.
    Returns an extractive overview + top 5-10 newest headlines with direct source links.
    """
    if not articles:
        return {
            "overview": (
                f"No recent matching news articles were retrieved for \"{user_query}\" "
                f"across Google News RSS, GDELT, or PIB as of {dates['ist_str']}. "
                "Try broadening your keywords or switching the timeframe to 'any'."
            ),
            "bulletins": [],
        }

    top_pubs = []
    for a in articles:
        p = a.get("publisher", "")
        if p and p not in top_pubs:
            top_pubs.append(p)
        if len(top_pubs) >= 4:
            break

    tf_phrase = {
        "24h": "the last 24 hours",
        "7d": "the past 7 days",
        "any": "recent live coverage",
    }.get(timeframe, "recent live coverage")

    overview = (
        f"Retrieved {len(articles)} live reports covering \"{user_query}\" across {tf_phrase} "
        f"from sources including {', '.join(top_pubs)}. "
        f"AI narrative summarization is temporarily in feed fallback mode; newest headlines and direct links are listed below as of {dates['ist_str']}."
    )

    bulletins = []
    for art in articles[:10]:
        snip = (art.get("snippet") or "").strip()
        if not snip or snip == art["title"]:
            snip = f"Latest dispatch published by {art['publisher']} ({art['published_at']})."
        bulletins.append({
            "headline": art["title"],
            "summary": snip,
            "publisher": art["publisher"],
            "published_at": art["published_at"],
            "url": art["url"],
        })

    return {
        "overview": overview,
        "bulletins": bulletins,
    }


def live_news_briefing(
    query: str,
    timeframe: str = None,
    use_cache: bool = True,
    category: str = None,
    subtopic: str = None,
    favorites: list = None,
) -> dict:
    """
    Unified Real-Time Category & Taste-Aware News Briefing Pipeline for Live Search:
    - Accepts a topic, free-form question, public URL, or category/subtopic chip
    - Supports 'My Taste' multi-favorite personalization across 2-3 categories
    - Resolves timeframe ('24h', '7d', 'any') and infers category from free-form text
    - Fetches newest deduplicated articles concurrently across Google News RSS, GDELT, PIB (<=4s/source)
    - Generates persona-tailored overview + 5-10 sourced bulletins via Gemini 2.5 Flash
      with an automatic RSS/GDELT headline fallback if Gemini is unavailable.
    """
    from ml_model import _get_current_dates

    raw_input = (query or "").strip()
    if looks_like_url(raw_input):
        safe, reason = is_safe_public_url(raw_input)
        if not safe:
            raise UnsafeUrlError(reason)

    routing_preview = resolve_briefing_routing(
        raw_input,
        explicit_category=category,
        explicit_subtopic=subtopic,
        favorites=favorites,
    )
    resolved_tf = resolve_briefing_timeframe(raw_input, timeframe)
    scope_tag = "|".join([
        resolved_tf,
        routing_preview["category"],
        routing_preview["subtopic"],
        ",".join(sorted(routing_preview["favorites"])),
    ])
    cache_key = CLAIM_VERIFICATION_CACHE.make_key(raw_input or routing_preview["display_topic"], scope_tag, scope="live_briefing")
    if use_cache:
        cached_hit = CLAIM_VERIFICATION_CACHE.get(cache_key)
        if cached_hit is not None:
            cached_copy = dict(cached_hit)
            cached_copy["cached"] = True
            return cached_copy

    deadline = time.monotonic() + TOTAL_PIPELINE_BUDGET_SECONDS
    url_info = None
    topic_for_search = raw_input
    if looks_like_url(raw_input):
        url_budget = max(1.5, min(3.8, deadline - time.monotonic() - 3.5))
        url_info = extract_claim_from_url(raw_input, timeout_budget=url_budget)
        topic_for_search = url_info.get("headline") or url_info.get("extracted_text") or raw_input

    search_budget = max(1.5, min(4.0, deadline - time.monotonic() - 1.5))
    fetch_res = fetch_fresh_news_articles(
        topic_for_search,
        timeframe=resolved_tf,
        timeout_budget=search_budget,
        max_articles=12,
        category=category,
        subtopic=subtopic,
        favorites=favorites,
    )

    articles = fetch_res["articles"]
    routing = fetch_res["routing"]
    extracted_query = fetch_res["query"]
    channel_stats = fetch_res["channel_stats"]
    dates = _get_current_dates()
    display_topic = routing["display_topic"]
    query_sha256 = hashlib.sha256((raw_input or display_topic).encode("utf-8")).hexdigest()

    if articles:
        ai_budget = max(0.0, deadline - time.monotonic() - 0.15)
        gemini_out = _generate_briefing_with_gemini(
            display_topic,
            resolved_tf,
            articles,
            dates,
            timeout_budget=ai_budget,
            routing=routing,
        )
        if gemini_out is not None:
            mode = "briefing_live"
            ai_fallback = False
            briefing_data = gemini_out
        else:
            mode = "briefing_feed_fallback"
            ai_fallback = True
            briefing_data = _build_feed_fallback_briefing(display_topic, resolved_tf, articles, dates)
    else:
        mode = "no_results"
        ai_fallback = True
        briefing_data = _build_feed_fallback_briefing(display_topic, resolved_tf, [], dates)

    sources_clean = [
        {
            "title": a["title"],
            "publisher": a["publisher"],
            "published_at": a["published_at"],
            "url": a["url"],
            "snippet": a["snippet"],
            "source_tier": a["source_tier"],
        }
        for a in articles
    ]

    payload = {
        "query": raw_input or display_topic,
        "display_topic": display_topic,
        "extracted_query": extracted_query,
        "timeframe": resolved_tf,
        "category": routing["category"],
        "subtopic": routing["subtopic"],
        "inferred_category": bool(routing["inferred"]),
        "overview": briefing_data["overview"],
        "bulletins": briefing_data["bulletins"],
        "sources": sources_clean,
        "channel_stats": channel_stats,
        "url_info": url_info,
        "retrieved_at_utc": dates["utc_str"],
        "retrieved_at_ist": dates["ist_str"],
        "query_sha256": query_sha256,
        "mode": mode,
        "ai_fallback": ai_fallback,
        "cached": False,
    }
    if use_cache:
        CLAIM_VERIFICATION_CACHE.set(cache_key, payload)
    return payload

