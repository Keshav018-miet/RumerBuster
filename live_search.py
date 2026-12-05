import os
import re
import time
import json
import hashlib
import socket
import ipaddress
from urllib.parse import urlparse, urljoin
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from multi_source_verifier import (
    extract_search_query as _verifier_extract_search_query,
    fast_extract_keywords,
    live_search_by_keywords,
    deduplicate_articles,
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
