import os
import re
import time
import json
import html
import hashlib
import socket
import threading
import datetime
import requests
import feedparser
import xml.etree.ElementTree as ET
from urllib.parse import quote, quote_plus, urlparse
from concurrent.futures import ThreadPoolExecutor, wait
from dotenv import load_dotenv

# Eliminate multi-second IPv6 DNS/handshake stalls on dual-stack Windows/Wi-Fi networks
if os.environ.get("ALLOW_IPV6") != "1":
    try:
        import urllib3.util.connection as _urllib3_cn
        _urllib3_cn.allowed_gai_family = lambda: socket.AF_INET
    except Exception:
        pass

# Optional third-party SDKs (kept for backward compatibility with existing channels)
try:
    from pygooglenews import GoogleNews
except Exception:
    GoogleNews = None

try:
    from newsapi import NewsApiClient
except Exception:
    NewsApiClient = None

try:
    from google import genai
    from google.genai import types
except Exception:
    genai = None
    types = None

load_dotenv()

NEWSAPI_KEY = os.getenv("NEWSAPI_KEY")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GOOGLE_FACT_CHECK_API_KEY = os.getenv("GOOGLE_FACT_CHECK_API_KEY")

# Strict per-source and overall pipeline timeouts to stay safely inside
# Vercel serverless limits (combined external HTTP calls <= 7.5s < 8.0s).
TOTAL_PIPELINE_BUDGET_SECONDS = 7.5
SOURCE_TIMEOUT_SECONDS = (2.0, 3.2)
PARALLEL_WAIT_BUDGET_SECONDS = 3.8

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, application/xml, application/rss+xml, text/xml, */*",
}

WIKIPEDIA_HEADERS = {
    "User-Agent": "RumorBusterFactChecker/2.0 (https://github.com/Keshav018-miet/RumerBuster)",
    "Accept": "application/json",
}

try:
    newsapi_client = (
        NewsApiClient(api_key=NEWSAPI_KEY)
        if (NEWSAPI_KEY and NEWSAPI_KEY != "your_newsapi_key_here" and NewsApiClient)
        else None
    )
except Exception as e:
    print(f"Failed to initialize NewsAPI: {e}")
    newsapi_client = None

try:
    if GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here" and genai:
        ai_client = genai.Client(api_key=GEMINI_API_KEY)
    else:
        ai_client = None
except Exception as e:
    print(f"Failed to initialize Gemini AI: {e}")
    ai_client = None


# ---------------------------------------------------------
# QUERY EXTRACTION & NORMALIZATION HELPERS
# ---------------------------------------------------------

STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "while", "as", "of", "at", "by",
    "for", "with", "about", "against", "between", "into", "through", "during",
    "before", "after", "above", "below", "to", "from", "up", "down", "in", "out",
    "on", "off", "over", "under", "again", "further", "then", "once", "here",
    "there", "when", "where", "why", "how", "all", "any", "both", "each", "few",
    "more", "most", "other", "some", "such", "no", "nor", "not", "only", "own",
    "same", "so", "than", "too", "very", "s", "t", "can", "will", "just", "don",
    "should", "now", "is", "am", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "having", "do", "does", "did", "doing", "would", "could",
    "ought", "i", "me", "my", "myself", "we", "our", "ours", "ourselves", "you",
    "your", "yours", "yourself", "yourselves", "he", "him", "his", "himself",
    "she", "her", "hers", "herself", "it", "its", "itself", "they", "them",
    "their", "theirs", "themselves", "what", "which", "who", "whom", "this",
    "that", "these", "those", "because", "until", "also", "get", "got", "make",
    "made", "say", "says", "said", "tell", "told", "claim", "claims", "claimed",
    "claiming", "rumor", "rumour", "viral", "breaking", "news", "report",
    "reports", "reported", "allegedly", "true", "false", "fake", "fact", "check",
    "really", "actually", "today", "yesterday", "tomorrow", "recently", "latest",
    "new", "video", "photo", "image", "watch", "read", "share", "forwarded",
}

OFFICIAL_FACTCHECK_DOMAINS = (
    "altnews.in", "boomlive.in", "factchecker.in", "pib.gov.in", "snopes.com",
    "politifact.com", "factcheck.org", "vishvasnews.com", "factcrescendo.com",
    "factly.in", "webqoof", "who.int", "isro.gov.in", "drdo.gov.in", "nic.in",
    "gov.in", "nasa.gov", "cdc.gov",
)

OFFICIAL_FACTCHECK_PUBLISHERS = (
    "alt news", "altnews", "boom", "boomlive", "factchecker", "pib",
    "press information bureau", "snopes", "politifact", "factcheck.org",
    "vishvas news", "fact crescendo", "factly", "webqoof", "who", "isro", "drdo",
)

TRUSTED_NEWS_DOMAINS = (
    "reuters.com", "bbc.com", "bbc.co.uk", "thehindu.com", "timesofindia.indiatimes.com",
    "hindustantimes.com", "indianexpress.com", "ndtv.com", "indiatoday.in",
    "apnews.com", "economictimes.indiatimes.com", "livemint.com", "theprint.in",
    "scroll.in", "deccanherald.com", "financialexpress.com", "business-standard.com",
    "nytimes.com", "theguardian.com", "aljazeera.com", "bloomberg.com", "wsj.com",
    "npr.org", "ptinews.com", "aninews.in", "news18.com", "firstpost.com", "thequint.com",
)

TRUSTED_NEWS_PUBLISHERS = (
    "reuters", "bbc", "the hindu", "times of india", "hindustan times",
    "indian express", "the indian express", "ndtv", "india today",
    "associated press", "ap news", "economic times", "livemint", "mint",
    "theprint", "scroll", "deccan herald", "financial express", "business standard",
    "new york times", "the guardian", "al jazeera", "bloomberg", "wall street journal",
    "npr", "pti", "ani", "news18", "firstpost", "cnbc", "forbes", "the quint",
)


def _clean_text(raw_text: str) -> str:
    """Strip HTML tags, entities, and extra whitespace."""
    if not raw_text:
        return ""
    unescaped = html.unescape(str(raw_text))
    no_tags = re.sub(r"<[^>]+>", " ", unescaped)
    return re.sub(r"\s+", " ", no_tags).strip()


def fast_extract_keywords(text: str, max_keywords: int = 7) -> str:
    """
    Fast heuristic keyword extractor producing 5-8 core query terms from a
    headline, sentence, or multi-sentence paragraph.
    """
    if not text:
        return ""
    cleaned = re.sub(r"https?://\S+", " ", str(text))
    cleaned = re.sub(r"^(?:breaking|urgent|alert|viral|fact\s*check)\s*[:\-]\s*", "", cleaned, flags=re.I)
    tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", cleaned)

    prioritized = []
    regular = []
    seen = set()

    for idx, tok in enumerate(tokens):
        low = tok.lower().strip("'-")
        if not low or len(low) <= 1 and not low.isdigit():
            continue
        if low in STOPWORDS or low in seen:
            continue
        seen.add(low)
        # Boost capitalized entities (mid-sentence) and numbers/acronyms
        is_entity_like = (idx > 0 and tok[0].isupper()) or tok.isupper() or any(ch.isdigit() for ch in tok)
        if is_entity_like:
            prioritized.append(tok.strip("'-"))
        else:
            regular.append(tok.strip("'-"))

    combined = prioritized + regular
    if not combined:
        fallback = [t for t in tokens if len(t) > 1][:max_keywords]
        return " ".join(fallback) if fallback else _clean_text(text)[:80]

    # Clamp to 5-8 terms where input has enough terms
    target_count = min(max(5, len(prioritized)), max_keywords, 8)
    selected = combined[:target_count]
    return " ".join(selected)


def extract_search_query(text: str, use_gemini: bool = True, timeout_budget: float = 1.4) -> str:
    """
    Cleans user input and extracts the 5-8 most important keywords/entities
    using Gemini when configured (with a strict short timeout), falling back
    instantly to keyword/stopword extraction.
    """
    cleaned = _clean_text(text)
    if not cleaned:
        return ""

    # Short inputs (<= 10 words) resolve instantly locally to reserve budget for search & RAG
    word_count = len(cleaned.split())
    if word_count <= 10 or timeout_budget < 0.8:
        kw = fast_extract_keywords(cleaned, max_keywords=7)
        return kw or cleaned

    if use_gemini and ai_client is not None:
        def _gemini_keywords():
            prompt = (
                "Extract ONLY the 5 to 8 most important search keywords or named entities "
                "from the following news headline/claim for searching a news index. "
                "Output a single plain space-separated line with no punctuation, quotes, or explanation:\n\n"
                f"{cleaned[:800]}"
            )
            resp = ai_client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
            )
            return (resp.text or "").strip()

        ex = ThreadPoolExecutor(max_workers=1)
        try:
            fut = ex.submit(_gemini_keywords)
            done, _ = wait([fut], timeout=min(1.4, float(timeout_budget)))
            if fut in done:
                raw_kw = fut.result()
                kw_tokens = re.findall(r"[A-Za-z0-9][A-Za-z0-9'\-]*", raw_kw)
                if 2 <= len(kw_tokens) <= 10:
                    return " ".join(kw_tokens[:8])
        except Exception as e:
            print(f"[extract_search_query] Gemini fallback triggered: {e}")
        finally:
            ex.shutdown(wait=False, cancel_futures=True)

    return fast_extract_keywords(cleaned, max_keywords=7)


def classify_source_tier(publisher: str, url: str, default_tier: str = "General Web") -> str:
    """Assigns standardized source_tier labels."""
    pub_low = (publisher or "").lower()
    url_low = (url or "").lower()
    domain = ""
    try:
        domain = urlparse(url_low).netloc
    except Exception:
        domain = url_low

    if any(d in domain or d in url_low for d in OFFICIAL_FACTCHECK_DOMAINS) or any(
        p in pub_low for p in OFFICIAL_FACTCHECK_PUBLISHERS
    ):
        return "Official / Fact-Check"

    if any(d in domain for d in TRUSTED_NEWS_DOMAINS) or any(
        p in pub_low for p in TRUSTED_NEWS_PUBLISHERS
    ):
        return "Trusted News"

    return default_tier


def normalize_article(
    title: str,
    url: str,
    publisher: str = "Web Source",
    published_date: str = "",
    snippet: str = "",
    source_tier: str = None,
) -> dict:
    """
    Returns a standardized result dictionary matching the upgraded RumorBuster
    schema while preserving backward-compatible keys (`source`, `published_time`, `summary`).
    """
    clean_title = _clean_text(title)
    clean_url = (url or "").strip()
    clean_pub = _clean_text(publisher) or "Web Source"
    clean_date = _clean_text(published_date)
    clean_snippet = _clean_text(snippet)[:360]

    # Google News titles often append " - Publisher"; strip duplicate suffix cleanly
    if clean_pub and clean_title.endswith(f" - {clean_pub}"):
        clean_title = clean_title[: -len(f" - {clean_pub}")].strip()

    tier = source_tier or classify_source_tier(clean_pub, clean_url)

    return {
        "title": clean_title,
        "url": clean_url,
        "publisher": clean_pub,
        "published_date": clean_date,
        "snippet": clean_snippet,
        "source_tier": tier,
        # Backward-compatible aliases for existing callers (ml_model.py, templates)
        "source": clean_pub,
        "published_time": clean_date,
        "summary": clean_snippet,
    }


def _split_rss_title_publisher(raw_title: str, explicit_source: str = "") -> tuple:
    clean = _clean_text(raw_title)
    if explicit_source:
        return clean, _clean_text(explicit_source)
    if " - " in clean:
        parts = clean.rsplit(" - ", 1)
        if len(parts[1]) <= 60:
            return parts[0].strip(), parts[1].strip()
    return clean, "Google News"


# ---------------------------------------------------------
# EXISTING NEWS CHANNELS (HARDENED WITH 4s TIMEOUT)
# ---------------------------------------------------------

def fetch_pygooglenews(query, timeframe_24h=False):
    """Fetches articles via PyGoogleNews when available (bounded by HTTP timeout)."""
    results = []
    if not GoogleNews:
        return results
    try:
        # Use direct Google News RSS with requests timeout=4s so urllib never hangs
        q = f"{query} when:1d" if timeframe_24h else query
        return fetch_google_news_rss(q, edition="GLOBAL", limit=5)
    except Exception as e:
        print(f"[PyGoogleNews] Error fetching for '{query}': {e}")
    return results


def fetch_newsapi(query, timeframe_24h=False):
    """Fetches articles using official NewsAPI Python wrapper (if NEWSAPI_KEY set)."""
    results = []
    if not newsapi_client:
        return results
    try:
        kwargs = {"q": query, "language": "en", "sort_by": "relevancy", "page_size": 5}
        if timeframe_24h:
            yesterday = (datetime.datetime.now() - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
            kwargs["from_param"] = yesterday

        response = newsapi_client.get_everything(**kwargs)
        for article in response.get("articles", []):
            pub = article.get("source", {}).get("name", "NewsAPI")
            results.append(
                normalize_article(
                    title=article.get("title", ""),
                    url=article.get("url", ""),
                    publisher=pub,
                    published_date=article.get("publishedAt", ""),
                    snippet=article.get("description", ""),
                )
            )
    except Exception as e:
        print(f"[NewsAPI] Error fetching for '{query}': {e}")
    return results


def fetch_inshorts_cyberboysumanjay(query):
    """Fetches from Cyberboysumanjay's Inshorts API (4s timeout)."""
    results = []
    try:
        url = "https://inshorts.deta.dev/news?category=all"
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code == 200:
            data = resp.json().get("data", [])
            kw_tokens = [t.lower() for t in query.split() if len(t) > 2]
            for article in data:
                haystack = f"{article.get('title', '')} {article.get('content', '')}".lower()
                if any(t in haystack for t in kw_tokens):
                    results.append(
                        normalize_article(
                            title=article.get("title", ""),
                            url=article.get("read_more_url") or article.get("url", ""),
                            publisher="Inshorts",
                            published_date=article.get("date", ""),
                            snippet=article.get("content", ""),
                            source_tier="Trusted News",
                        )
                    )
    except Exception:
        pass
    return results[:3]


def fetch_inshorts_kehsihba19(query):
    """Fetches from Kehsihba19's Inshorts API fork (4s timeout)."""
    results = []
    try:
        url = "https://inshorts-news.vercel.app/all"
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code == 200:
            data = resp.json().get("data", [])
            kw_tokens = [t.lower() for t in query.split() if len(t) > 2]
            for article in data:
                haystack = f"{article.get('title', '')} {article.get('content', '')}".lower()
                if any(t in haystack for t in kw_tokens):
                    results.append(
                        normalize_article(
                            title=article.get("title", ""),
                            url=article.get("url", ""),
                            publisher="Inshorts",
                            published_date=article.get("time", ""),
                            snippet=article.get("content", ""),
                            source_tier="Trusted News",
                        )
                    )
    except Exception:
        pass
    return results[:3]


def fetch_open_news(query):
    """Fetches from Open-News microservice (4s timeout)."""
    results = []
    try:
        url = f"https://open-news-api.vercel.app/search?q={quote_plus(query)}"
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code == 200:
            data = resp.json().get("articles", [])
            for article in data[:3]:
                results.append(
                    normalize_article(
                        title=article.get("title", ""),
                        url=article.get("url", ""),
                        publisher=article.get("source", "Open-News"),
                        published_date=article.get("publishedAt", ""),
                        snippet=article.get("description", ""),
                    )
                )
    except Exception:
        pass
    return results


# ---------------------------------------------------------
# NEW FREE REAL-TIME VERIFICATION SOURCES (4s STRICT TIMEOUT)
# ---------------------------------------------------------

def fetch_google_news_rss(query: str, edition: str = "IN", limit: int = 6) -> list:
    """
    Google News RSS (India + Global) via HTTP GET (4s timeout) + feedparser.
    """
    results = []
    if not query:
        return results
    if edition.upper() == "IN":
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-IN&gl=IN&ceid=IN:en"
    else:
        url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"

    try:
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code != 200:
            return results
        feed = feedparser.parse(resp.content)
        for entry in feed.get("entries", [])[:limit]:
            explicit_src = ""
            if hasattr(entry, "source") and isinstance(entry.source, dict):
                explicit_src = entry.source.get("title", "")
            title, publisher = _split_rss_title_publisher(entry.get("title", ""), explicit_src)
            results.append(
                normalize_article(
                    title=title,
                    url=entry.get("link", ""),
                    publisher=publisher,
                    published_date=entry.get("published", ""),
                    snippet=entry.get("summary", "") or title,
                )
            )
    except Exception as e:
        print(f"[GoogleNewsRSS-{edition}] Timeout/Error: {e}")
    return results


def fetch_factcheck_rss(query: str, limit: int = 6) -> list:
    """
    Targeted Google News RSS search restricted to major Indian & global fact-checkers
    and official/reputable publications.
    """
    results = []
    if not query:
        return results
    site_filter = (
        "(site:altnews.in OR site:boomlive.in OR site:factchecker.in OR "
        "site:pib.gov.in OR site:reuters.com OR site:bbc.com OR "
        "site:thehindu.com OR site:snopes.com OR site:politifact.com)"
    )
    scoped_query = f"{query} {site_filter}"
    url = f"https://news.google.com/rss/search?q={quote_plus(scoped_query)}&hl=en-IN&gl=IN&ceid=IN:en"

    try:
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code != 200:
            return results
        feed = feedparser.parse(resp.content)
        for entry in feed.get("entries", [])[:limit]:
            explicit_src = ""
            if hasattr(entry, "source") and isinstance(entry.source, dict):
                explicit_src = entry.source.get("title", "")
            title, publisher = _split_rss_title_publisher(entry.get("title", ""), explicit_src)
            results.append(
                normalize_article(
                    title=title,
                    url=entry.get("link", ""),
                    publisher=publisher,
                    published_date=entry.get("published", ""),
                    snippet=entry.get("summary", "") or title,
                )
            )
    except Exception as e:
        print(f"[FactCheckRSS] Timeout/Error: {e}")
    return results


def fetch_gdelt_articles(query: str, limit: int = 8) -> list:
    """
    GDELT 2.0 DOC API (keyless global news archive & real-time monitor, 4s timeout).
    """
    results = []
    if not query:
        return results
    # GDELT prefers clean alphanumeric terms >= 2 chars
    terms = [t for t in re.findall(r"[A-Za-z0-9]+", query) if len(t) >= 2]
    if not terms:
        return results
    gdelt_query = " ".join(terms[:6])
    url = (
        f"https://api.gdeltproject.org/api/v2/doc/doc?"
        f"query={quote_plus(gdelt_query)}&mode=artlist&maxrecords={limit}&format=json"
    )
    try:
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code != 200 or not resp.text.strip().startswith("{"):
            return results
        data = resp.json()
        for art in data.get("articles", [])[:limit]:
            domain = art.get("domain", "") or "GDELT News"
            seendate = art.get("seendate", "")
            if len(seendate) >= 8 and seendate[:8].isdigit():
                seendate = f"{seendate[:4]}-{seendate[4:6]}-{seendate[6:8]}"
            results.append(
                normalize_article(
                    title=art.get("title", ""),
                    url=art.get("url", ""),
                    publisher=domain,
                    published_date=seendate,
                    snippet=f"Global GDELT coverage from {domain} ({art.get('sourcecountry', 'International')}).",
                )
            )
    except Exception as e:
        print(f"[GDELT] Timeout/Error: {e}")
    return results


def fetch_google_factcheck_api(query: str, limit: int = 5) -> list:
    """
    Google Fact Check Tools API (runs only when GOOGLE_FACT_CHECK_API_KEY is configured).
    """
    results = []
    api_key = os.getenv("GOOGLE_FACT_CHECK_API_KEY") or GOOGLE_FACT_CHECK_API_KEY
    if not api_key or api_key == "your_fact_check_api_key_here" or not query:
        return results
    url = (
        f"https://factchecktools.googleapis.com/v1alpha1/claims:search?"
        f"query={quote_plus(query)}&pageSize={limit}&key={quote_plus(api_key)}"
    )
    try:
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code != 200:
            return results
        claims = resp.json().get("claims", [])
        for c in claims:
            claim_text = c.get("text", "")
            for rev in c.get("claimReview", []):
                pub = (rev.get("publisher") or {}).get("name") or (rev.get("publisher") or {}).get("site") or "Fact Checker"
                rating = rev.get("textualRating", "Reviewed")
                title = rev.get("title") or claim_text
                results.append(
                    normalize_article(
                        title=title,
                        url=rev.get("url", ""),
                        publisher=pub,
                        published_date=rev.get("reviewDate", ""),
                        snippet=f"Rating: {rating}. Claim: {claim_text}",
                        source_tier="Official / Fact-Check",
                    )
                )
    except Exception as e:
        print(f"[GoogleFactCheckAPI] Timeout/Error: {e}")
    return results[:limit]


def fetch_pib_rss(query: str, limit: int = 5) -> list:
    """
    Press Information Bureau (PIB India) Official RSS Feed, matched locally against
    extracted query keywords (strict 4s timeout).
    """
    results = []
    if not query:
        return results
    url = "https://pib.gov.in/RssMain.aspx?ModId=6&Lang=1&Regid=1"
    kw_tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9]+", query) if len(t) > 2 and t.lower() not in STOPWORDS]
    if not kw_tokens:
        return results

    try:
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=DEFAULT_HEADERS)
        if resp.status_code != 200:
            return results
        # Parse with ET or feedparser
        entries = []
        try:
            root = ET.fromstring(resp.content)
            for item in root.findall(".//item"):
                entries.append({
                    "title": (item.findtext("title") or "").strip(),
                    "link": (item.findtext("link") or "").strip(),
                    "description": (item.findtext("description") or "").strip(),
                    "pubDate": (item.findtext("pubDate") or "").strip(),
                })
        except Exception:
            feed = feedparser.parse(resp.content)
            for e in feed.get("entries", []):
                entries.append({
                    "title": e.get("title", ""),
                    "link": e.get("link", ""),
                    "description": e.get("summary", ""),
                    "pubDate": e.get("published", ""),
                })

        min_hits = 2 if len(kw_tokens) >= 3 else 1
        scored = []
        for entry in entries:
            haystack = f"{entry['title']} {entry['description']}".lower()
            hits = sum(1 for tok in kw_tokens if tok in haystack)
            if hits >= min_hits and entry["link"]:
                scored.append((hits, entry))

        scored.sort(key=lambda x: x[0], reverse=True)
        for _, entry in scored[:limit]:
            results.append(
                normalize_article(
                    title=entry["title"],
                    url=entry["link"],
                    publisher="Press Information Bureau (PIB India)",
                    published_date=entry["pubDate"],
                    snippet=entry["description"] or entry["title"],
                    source_tier="Official / Fact-Check",
                )
            )
    except Exception as e:
        print(f"[PIB-RSS] Timeout/Error: {e}")
    return results


def fetch_wikipedia_search(query: str, limit: int = 3) -> list:
    """
    Wikipedia Search API for general encyclopedic and factual statements (4s timeout).
    """
    results = []
    if not query:
        return results
    url = (
        f"https://en.wikipedia.org/w/api.php?"
        f"action=query&list=search&srsearch={quote_plus(query)}&format=json&srlimit={limit}"
    )
    try:
        resp = requests.get(url, timeout=SOURCE_TIMEOUT_SECONDS, headers=WIKIPEDIA_HEADERS)
        if resp.status_code != 200:
            return results
        items = resp.json().get("query", {}).get("search", [])
        for item in items[:limit]:
            title = item.get("title", "")
            if not title:
                continue
            slug = quote(title.replace(" ", "_"), safe="()")
            wiki_url = f"https://en.wikipedia.org/wiki/{slug}"
            snippet = _clean_text(item.get("snippet", ""))
            results.append(
                normalize_article(
                    title=title,
                    url=wiki_url,
                    publisher="Wikipedia",
                    published_date=item.get("timestamp", ""),
                    snippet=snippet,
                    source_tier="General Web",
                )
            )
    except Exception as e:
        print(f"[Wikipedia] Timeout/Error: {e}")
    return results


# ---------------------------------------------------------
# DEDUPLICATION, RANKING & CONCURRENT AGGREGATION
# ---------------------------------------------------------

def _canonical_url(url: str) -> str:
    try:
        p = urlparse((url or "").strip())
        clean_path = p.path.rstrip("/")
        return f"{p.scheme}://{p.netloc.lower()}{clean_path}".lower()
    except Exception:
        return (url or "").strip().lower()


def _canonical_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (title or "").lower()).strip()


def deduplicate_articles(articles: list, query: str = "") -> list:
    """
    Deduplicates normalized results by canonical URL and normalized title,
    then sorts cleanly by relevance to the query and source_tier credibility.
    """
    seen_urls = set()
    seen_titles = set()
    deduped = []

    for article in articles:
        url = (article.get("url") or "").strip()
        title = (article.get("title") or "").strip()
        if not url or not title:
            continue

        c_url = _canonical_url(url)
        c_title = _canonical_title(title)
        if not c_title:
            continue

        if c_url in seen_urls or c_title in seen_titles:
            continue

        seen_urls.add(c_url)
        seen_titles.add(c_title)
        deduped.append(article)

    if query:
        q_tokens = set(re.findall(r"[a-z0-9]+", query.lower())) - STOPWORDS
        tier_bonus = {
            "Official / Fact-Check": 5,
            "Trusted News": 3,
            "General Web": 0,
        }

        def _score(art):
            hay = f"{art.get('title', '')} {art.get('snippet', '')}".lower()
            overlap = sum(1 for tok in q_tokens if tok in hay)
            return overlap * 2 + tier_bonus.get(art.get("source_tier", "General Web"), 0)

        deduped.sort(key=_score, reverse=True)

    return deduped


_last_channel_stats_tls = threading.local()


def get_last_channel_stats() -> dict:
    """Returns per-channel hit counts & statuses from the latest concurrent search on this thread."""
    stats = getattr(_last_channel_stats_tls, "stats", None)
    return dict(stats) if isinstance(stats, dict) else {}


def _bucket_for_task(task_name: str) -> str:
    if task_name.startswith("google_news"):
        return "Google News"
    if task_name in ("factcheck_rss", "google_factcheck_api"):
        return "Fact-Checkers"
    if task_name == "gdelt":
        return "GDELT"
    if task_name == "pib_rss":
        return "PIB"
    if task_name == "wikipedia":
        return "Wikipedia"
    return "Other News"


def _run_concurrent_sources(search_query: str, timeframe_24h: bool = False, timeout_budget: float = None) -> list:
    """
    Executes all free + configured verification sources in parallel with a hard
    non-blocking ThreadPool wait budget so no single slow source can hang.
    Also records per-channel live hit counts on thread-local storage.
    """
    tasks = [
        ("google_news_in_7d", lambda: fetch_google_news_rss(
            f"{search_query} when:7d", edition="IN", limit=5
        )),
        ("google_news_in", lambda: fetch_google_news_rss(search_query, edition="IN", limit=6)),
        ("google_news_global", lambda: fetch_google_news_rss(
            f"{search_query} when:1d" if timeframe_24h else search_query, edition="US", limit=5
        )),
        ("factcheck_rss", lambda: fetch_factcheck_rss(search_query, limit=6)),
        ("gdelt", lambda: fetch_gdelt_articles(search_query, limit=8)),
        ("pib_rss", lambda: fetch_pib_rss(search_query, limit=4)),
        ("wikipedia", lambda: fetch_wikipedia_search(search_query, limit=3)),
        ("inshorts_1", lambda: fetch_inshorts_cyberboysumanjay(search_query)),
        ("inshorts_2", lambda: fetch_inshorts_kehsihba19(search_query)),
        ("open_news", lambda: fetch_open_news(search_query)),
    ]

    if newsapi_client is not None:
        tasks.append(("newsapi", lambda: fetch_newsapi(search_query, timeframe_24h=timeframe_24h)))

    if os.getenv("GOOGLE_FACT_CHECK_API_KEY") or GOOGLE_FACT_CHECK_API_KEY:
        tasks.append(("google_factcheck_api", lambda: fetch_google_factcheck_api(search_query, limit=5)))

    channel_stats = {
        "Google News": {"hits": 0, "latency_ms": 0, "status": "checked"},
        "Fact-Checkers": {"hits": 0, "latency_ms": 0, "status": "checked"},
        "GDELT": {"hits": 0, "latency_ms": 0, "status": "checked"},
        "PIB": {"hits": 0, "latency_ms": 0, "status": "checked"},
        "Wikipedia": {"hits": 0, "latency_ms": 0, "status": "checked"},
    }

    wait_limit = PARALLEL_WAIT_BUDGET_SECONDS
    if timeout_budget is not None:
        wait_limit = max(0.5, min(PARALLEL_WAIT_BUDGET_SECONDS, float(timeout_budget)))

    def _timed_call(callable_fn):
        t0 = time.perf_counter()
        out = callable_fn()
        elapsed_ms = int(round((time.perf_counter() - t0) * 1000))
        return out, elapsed_ms

    all_articles = []
    t_pool_start = time.perf_counter()
    executor = ThreadPoolExecutor(max_workers=len(tasks))
    try:
        future_map = {executor.submit(_timed_call, fn): name for name, fn in tasks}
        done, not_done = wait(future_map.keys(), timeout=wait_limit)
        for fut in done:
            name = future_map.get(fut, "source")
            bucket = _bucket_for_task(name)
            try:
                res, elapsed_ms = fut.result()
                if bucket in channel_stats:
                    channel_stats[bucket]["latency_ms"] = max(channel_stats[bucket]["latency_ms"], elapsed_ms)
                if res:
                    all_articles.extend(res)
                    if bucket in channel_stats:
                        channel_stats[bucket]["hits"] += len(res)
                        channel_stats[bucket]["status"] = "ok"
            except Exception as e:
                print(f"[{name}] Worker error: {e}")
                if bucket in channel_stats and channel_stats[bucket]["hits"] == 0:
                    channel_stats[bucket]["status"] = "error"
        pool_elapsed_ms = int(round((time.perf_counter() - t_pool_start) * 1000))
        for fut in not_done:
            name = future_map.get(fut, "source")
            bucket = _bucket_for_task(name)
            if bucket in channel_stats:
                channel_stats[bucket]["latency_ms"] = max(channel_stats[bucket]["latency_ms"], pool_elapsed_ms)
                if channel_stats[bucket]["hits"] == 0:
                    channel_stats[bucket]["status"] = "timeout"
            fut.cancel()
    finally:
        # Never block on slow background sockets during shutdown
        executor.shutdown(wait=False, cancel_futures=True)

    _last_channel_stats_tls.stats = channel_stats
    return deduplicate_articles(all_articles, query=search_query)


# ---------------------------------------------------------
# 10-MINUTE IN-MEMORY TTL CACHE FOR TRENDING CLAIMS
# ---------------------------------------------------------

class VerificationTTLCache:
    """Thread-safe in-memory TTL cache keyed by normalized claim SHA-256 hash."""

    def __init__(self, ttl_seconds: int = 600, max_entries: int = 256):
        self.ttl_seconds = int(ttl_seconds)
        self.max_entries = int(max_entries)
        self._store = {}
        self._lock = threading.Lock()

    @staticmethod
    def make_key(text: str, channel_url: str = "", scope: str = "rag") -> str:
        norm_text = re.sub(r"\s+", " ", (text or "").strip().lower())
        norm_chan = (channel_url or "").strip().lower()
        raw = f"{scope}|{norm_text}|{norm_chan}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(self, key: str):
        now = time.monotonic()
        with self._lock:
            entry = self._store.get(key)
            if not entry:
                return None
            expires_at, payload = entry
            if now >= expires_at:
                self._store.pop(key, None)
                return None
            # Return shallow clone so callers can attach request-specific fields safely
            cloned = dict(payload)
            cloned["cached"] = True
            return cloned

    def set(self, key: str, payload: dict):
        now = time.monotonic()
        with self._lock:
            # Purge expired entries first if approaching capacity
            if len(self._store) >= self.max_entries:
                expired = [k for k, (exp, _) in self._store.items() if now >= exp]
                for k in expired:
                    self._store.pop(k, None)
                while len(self._store) >= self.max_entries:
                    oldest_key = next(iter(self._store))
                    self._store.pop(oldest_key, None)
            stored = dict(payload)
            stored["cached"] = False
            self._store[key] = (now + self.ttl_seconds, stored)

    def clear(self):
        with self._lock:
            self._store.clear()


CLAIM_VERIFICATION_CACHE = VerificationTTLCache(ttl_seconds=600, max_entries=256)


# ---------------------------------------------------------
# PUBLIC AGGREGATION & VERIFICATION APIS
# ---------------------------------------------------------

def get_recent_context(topic_name: str, timeout_budget: float = None) -> list:
    """
    24-Hour Live Context Retrieval across all concurrent sources.
    Returns top 5 normalized, deduplicated articles.
    """
    clean_query = extract_search_query(topic_name, use_gemini=False) or topic_name
    return _run_concurrent_sources(clean_query, timeframe_24h=True, timeout_budget=timeout_budget)[:5]


def live_search_by_keywords(query: str, timeout_budget: float = None) -> list:
    """
    Query all verification channels concurrently using extracted keywords.
    Accepts either pre-extracted keywords or a full raw headline/sentence/paragraph.
    Returns a deduplicated list of normalized source dictionaries containing:
      title, url, publisher, published_date, snippet, source_tier
      (plus source, published_time, summary aliases).
    """
    if not query or not query.strip():
        return []

    raw = query.strip()
    extract_budget = 1.4 if timeout_budget is None else min(1.4, float(timeout_budget) * 0.25)
    search_query = (
        extract_search_query(raw, use_gemini=True, timeout_budget=extract_budget)
        if len(raw.split()) > 10
        else fast_extract_keywords(raw, max_keywords=7)
    )
    if not search_query:
        search_query = raw[:80]

    return _run_concurrent_sources(search_query, timeframe_24h=False, timeout_budget=timeout_budget)


def verify_claim(user_claim_text: str) -> dict:
    """
    Live News Verification across all concurrent channels + Gemini 2.5 Flash synthesis.
    """
    search_query = extract_search_query(user_claim_text, use_gemini=True)
    deduped_articles = _run_concurrent_sources(search_query, timeframe_24h=False)[:10]

    if not deduped_articles:
        return {
            "verification_status": "Unverified",
            "confidence_score": 0,
            "supporting_sources": [],
            "raw_articles": [],
            "extracted_query": search_query,
            "reasoning": "No relevant articles or records were found across live news, PIB, fact-checkers, GDELT, or Wikipedia.",
        }

    context_blocks = []
    source_urls = []
    for idx, article in enumerate(deduped_articles, 1):
        context_blocks.append(
            f"Source {idx} [{article['source_tier']}] ({article['publisher']} | {article['published_date']}): "
            f"{article['title']}\nSnippet: {article['snippet']}\nURL: {article['url']}"
        )
        source_urls.append(article["url"])

    combined_context = "\n\n".join(context_blocks)

    if not ai_client:
        official_or_trusted = [
            a for a in deduped_articles if a["source_tier"] in ("Official / Fact-Check", "Trusted News")
        ]
        if official_or_trusted:
            status = "Verified / Matched Online News"
            conf = 88 if any(a["source_tier"] == "Official / Fact-Check" for a in official_or_trusted) else 82
        else:
            status = "Matched Web / Reference Sources"
            conf = 70
        return {
            "verification_status": status,
            "confidence_score": conf,
            "supporting_sources": source_urls,
            "raw_articles": deduped_articles,
            "extracted_query": search_query,
            "reasoning": f"Retrieved {len(deduped_articles)} live sources matching keywords '{search_query}'. (Gemini AI key unavailable; showing direct retrieved sources.)",
        }

    prompt = f"""
    You are a Senior Fact-Checking Engine.
    Compare the user claim against the retrieved live multi-source context below.

    USER CLAIM: "{user_claim_text}"

    RETRIEVED SOURCES:
    {combined_context}

    Analyze the evidence. Output strictly as JSON matching the schema.
    """

    try:
        response = ai_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema={
                    "type": "OBJECT",
                    "properties": {
                        "verification_status": {"type": "STRING", "enum": ["True", "False", "Unverified"]},
                        "confidence_score": {"type": "INTEGER"},
                        "reasoning": {"type": "STRING"},
                    },
                    "required": ["verification_status", "confidence_score", "reasoning"],
                },
            ),
        )
        result = json.loads(response.text)
        result["supporting_sources"] = source_urls
        result["raw_articles"] = deduped_articles
        result["extracted_query"] = search_query
        return result
    except Exception as e:
        print(f"LLM Verification Error: {e}")
        return {
            "verification_status": "Error",
            "confidence_score": 0,
            "supporting_sources": source_urls,
            "raw_articles": deduped_articles,
            "extracted_query": search_query,
            "reasoning": f"Source retrieval succeeded ({len(deduped_articles)} sources), but LLM synthesis failed: {str(e)}",
        }


if __name__ == "__main__":
    import time
    t0 = time.perf_counter()
    res = live_search_by_keywords("India Chandrayaan 3 moon south pole landing")
    print(f"Fetched {len(res)} normalized sources in {time.perf_counter() - t0:.2f}s")
    for item in res[:3]:
        print(" -", item["source_tier"], "|", item["publisher"], "|", item["title"])
