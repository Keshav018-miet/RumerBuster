import os
import time
import json
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from multi_source_verifier import (
    extract_search_query as _verifier_extract_search_query,
    fast_extract_keywords,
    live_search_by_keywords,
    SOURCE_TIMEOUT_SECONDS,
    TOTAL_PIPELINE_BUDGET_SECONDS,
)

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

if GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here" and genai:
    try:
        ai_client = genai.Client(api_key=GEMINI_API_KEY)
    except Exception as e:
        print(f"Failed to create genai client: {e}")
        ai_client = None
else:
    ai_client = None


def extract_search_query(claim_text: str, timeout_budget: float = 1.4) -> str:
    """
    Smart query-extraction helper:
    1. Cleans input and extracts 5-8 core keywords/entities using Gemini if active.
    2. Enriches or falls back via spaCy NER + fast stopword/keyword extraction
       so long raw sentences or paragraphs are never searched verbatim.
    """
    if not claim_text or not str(claim_text).strip():
        return ""

    # Try smart Gemini/heuristic extraction from multi_source_verifier
    query = _verifier_extract_search_query(
        str(claim_text),
        use_gemini=bool(ai_client),
        timeout_budget=timeout_budget,
    )

    # If Gemini wasn't active and spaCy NER is loaded, blend named entities + fast keywords
    if not ai_client and nlp is not None:
        try:
            import re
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
    """Scrapes paragraph text from a URL within the serverless timeout budget."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }
    try:
        req_timeout = (2.0, min(3.2, float(timeout_budget)))
        response = requests.get(url, headers=headers, timeout=req_timeout)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        paragraphs = soup.find_all("p")
        text = " ".join([p.get_text().strip() for p in paragraphs if p.get_text().strip()])
        return text[:1500]
    except Exception as e:
        print(f"Error scraping {url}: {e}")
        return ""


def _build_offline_reasoning(claim, query, articles):
    official = [a for a in articles if a.get("source_tier") == "Official / Fact-Check"]
    trusted = [a for a in articles if a.get("source_tier") == "Trusted News"]

    debunk_markers = ("fake alert", "fake news", "fake claim", "hoax", "debunk", "misleading", "not true", "did not", "fact check:")
    top_haystack = " ".join(
        f"{a.get('title', '')} {a.get('snippet', '')}".lower()
        for a in (official + trusted)[:4]
    )
    if any(m in top_haystack for m in debunk_markers):
        top_src = (official + trusted)[0]
        return (
            "Fake / Fact-Check Debunk Found",
            90,
            (
                f"AI synthesis skipped; live fact-check/news coverage flags this claim as disputed or false "
                f"(e.g., {top_src['publisher']}: '{top_src['title']}'). Searched keywords: '{query}'."
            ),
        )

    if official:
        top = official[0]
        return (
            "Verified / Official Fact-Check Match",
            90,
            (
                f"AI synthesis skipped; found {len(articles)} live sources (including "
                f"{len(official)} official/fact-check source(s) such as {top['publisher']}). "
                f"Searched keywords: '{query}'."
            ),
        )
    if trusted:
        top = trusted[0]
        return (
            "Verified / Matched Online News",
            85,
            (
                f"AI synthesis skipped; found {len(articles)} matching live news sources "
                f"(including {top['publisher']}). Searched keywords: '{query}'."
            ),
        )
    return (
        "Matched Web / Reference Sources",
        70,
        (
            f"AI synthesis skipped; found {len(articles)} web/reference matches for "
            f"keywords '{query}'."
        ),
    )


def _active_channel_count() -> int:
    count = 9  # Google News IN, Google News Global, FactCheck RSS, GDELT, PIB, Wikipedia, Inshorts x2, OpenNews
    if os.getenv("NEWSAPI_KEY") and os.getenv("NEWSAPI_KEY") != "your_newsapi_key_here":
        count += 1
    if os.getenv("GOOGLE_FACT_CHECK_API_KEY") and os.getenv("GOOGLE_FACT_CHECK_API_KEY") != "your_fact_check_api_key_here":
        count += 1
    return count


def fact_check_claim(claim):
    """
    Unified Live Web RAG Fact-Checking Pipeline (strictly bounded within
    TOTAL_PIPELINE_BUDGET_SECONDS <= 7.5s so serverless deployments never time out).
    """
    from ml_model import FakeNewsModel

    deadline = time.monotonic() + TOTAL_PIPELINE_BUDGET_SECONDS

    q_budget = max(0.0, min(1.4, deadline - time.monotonic() - 5.2))
    query = extract_search_query(claim, timeout_budget=q_budget)
    if not query:
        query = (claim or "").strip()[:100]

    articles = []
    live_error = None
    search_budget = max(1.0, min(3.8, deadline - time.monotonic() - 2.0))
    try:
        articles = live_search_by_keywords(query, timeout_budget=search_budget)
    except Exception as e:
        live_error = str(e)
        print(f"Error fetching live articles: {e}")

    helper = FakeNewsModel()
    channels_checked = _active_channel_count()

    if articles:
        top_articles = articles[:8]
        rag_budget = max(0.0, deadline - time.monotonic() - 0.15)
        rag_out = helper._run_gemini_rag(
            claim,
            top_articles,
            {"channel_name": "Live Multi-Source Search", "status": "Web Retrieval Active", "trust_score": 50},
            timeout_budget=rag_budget,
        )
        if rag_out is not None:
            mode = "rag_live"
            offline_fallback = False
            verdict = rag_out["verdict"]
            confidence = rag_out["confidence"]
            summary = rag_out["summary"]
            stances = rag_out["source_stances"]
            ai_disabled = False
        else:
            synth = helper._synthesize_live_evidence_no_llm(top_articles)
            mode = "offline_fallback" if ai_client is not None else "live_evidence_fallback"
            offline_fallback = (mode == "offline_fallback")
            verdict = synth["verdict"]
            confidence = synth["confidence"]
            summary = synth["summary"]
            stances = synth["source_stances"]
            ai_disabled = (ai_client is None)

        formatted_articles = helper._format_supporting_sources(top_articles, stances)
        urls = [a["url"] for a in formatted_articles if a.get("url")]

        return {
            "verdict": verdict,
            "verification_status": verdict,
            "confidence": int(confidence),
            "confidence_score": int(confidence),
            "summary": summary,
            "reasoning": summary,
            "source_stances": stances,
            "supporting_sources": urls,
            "raw_articles": formatted_articles,
            "extracted_query": query,
            "mode": mode,
            "offline_fallback": offline_fallback,
            "ai_disabled": ai_disabled,
            "channels_checked": channels_checked,
        }

    reason = live_error if live_error else "no matching live articles found"
    off = helper._offline_tfidf_fallback(claim, helper.verifier.verify_source(None), reason)
    return {
        "verdict": off["verdict"],
        "verification_status": off["verdict"],
        "confidence": off["confidence"],
        "confidence_score": off["confidence"],
        "summary": off["summary"],
        "reasoning": off["summary"],
        "source_stances": [],
        "supporting_sources": [],
        "raw_articles": [],
        "extracted_query": query,
        "mode": "offline_fallback",
        "offline_fallback": True,
        "ai_disabled": (ai_client is None),
        "channels_checked": channels_checked,
    }
