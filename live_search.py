import os
import json
import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from multi_source_verifier import (
    extract_search_query as _verifier_extract_search_query,
    fast_extract_keywords,
    live_search_by_keywords,
    SOURCE_TIMEOUT_SECONDS,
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


def extract_search_query(claim_text: str) -> str:
    """
    Smart query-extraction helper:
    1. Cleans input and extracts 5-8 core keywords/entities using Gemini if active.
    2. Enriches or falls back via spaCy NER + fast stopword/keyword extraction
       so long raw sentences or paragraphs are never searched verbatim.
    """
    if not claim_text or not str(claim_text).strip():
        return ""

    # Try smart Gemini/heuristic extraction from multi_source_verifier
    query = _verifier_extract_search_query(str(claim_text), use_gemini=bool(ai_client))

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


def extract_page_content(url):
    """Scrapes paragraph text from a URL with a strict 4-second timeout."""
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        )
    }
    try:
        response = requests.get(url, headers=headers, timeout=SOURCE_TIMEOUT_SECONDS)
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


def fact_check_claim(claim):
    """
    Main RAG pipeline:
    1. Extracts 5-8 crisp keywords/entities via extract_search_query().
    2. Queries all free verification channels concurrently (4s strict timeout/source).
    3. Synthesizes verdict via Gemini 2.5 Flash if enabled, or returns normalized
       real clickable sources with intelligent tier-based confidence.
    """
    query = extract_search_query(claim)
    if not query:
        query = (claim or "").strip()[:100]

    try:
        articles = live_search_by_keywords(query)
    except Exception as e:
        print(f"Error fetching live articles: {e}")
        articles = []

    urls = [a.get("url") for a in articles if a.get("url")]

    # Graceful fallback when GEMINI_API_KEY is absent/disabled
    if not ai_client:
        if articles:
            status, conf, reasoning = _build_offline_reasoning(claim, query, articles)
            return {
                "verification_status": status,
                "confidence_score": conf,
                "supporting_sources": urls,
                "reasoning": reasoning,
                "raw_articles": articles,
                "extracted_query": query,
                "ai_disabled": True,
            }
        return {
            "verification_status": "Unverified",
            "confidence_score": 0,
            "supporting_sources": [],
            "reasoning": (
                f"No relevant matches found across Google News (IN/Global), Fact-Checkers, "
                f"GDELT, PIB, or Wikipedia for keywords '{query}'."
            ),
            "raw_articles": [],
            "extracted_query": query,
            "ai_disabled": True,
        }

    # LLM RAG Fact-Checking when Gemini is active
    context_texts = []
    for a in articles[:10]:
        context_texts.append(
            f"Source [{a.get('source_tier', 'General Web')}] ({a.get('publisher', 'Source')} | "
            f"{a.get('published_date', '')} | {a.get('url', '')}):\n"
            f"{a.get('title', '')}\n{a.get('snippet', '')}"
        )

    combined_context = "\n\n".join(context_texts)

    if not combined_context:
        return {
            "verification_status": "Unverified",
            "confidence_score": 0,
            "supporting_sources": [],
            "reasoning": f"Could not retrieve live context to verify keywords '{query}'.",
            "raw_articles": [],
            "extracted_query": query,
        }

    prompt = f"""
    You are an expert fact-checker. You will be provided with a claim and live multi-source evidence
    retrieved from Google News, official press releases (PIB), fact-checkers, GDELT, and Wikipedia.

    Claim to verify: "{claim}"

    Live Context:
    {combined_context}

    Compare the claim against the live context. Determine if it is True, Fake, or Unverified.
    Provide a confidence score (0-100) and clear reasoning citing the retrieved publishers based ONLY on the provided context.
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
                        "verification_status": {"type": "STRING", "enum": ["True", "Fake", "Unverified"]},
                        "confidence_score": {"type": "INTEGER"},
                        "reasoning": {"type": "STRING"},
                    },
                    "required": ["verification_status", "confidence_score", "reasoning"],
                },
            ),
        )
        result = json.loads(response.text)
        result["supporting_sources"] = urls
        result["raw_articles"] = articles
        result["extracted_query"] = query
        return result
    except Exception as e:
        print(f"LLM Error: {e}")
        status, conf, fallback_reason = _build_offline_reasoning(claim, query, articles)
        return {
            "verification_status": status if articles else "Error",
            "confidence_score": conf if articles else 0,
            "supporting_sources": urls,
            "reasoning": f"{fallback_reason} (LLM fallback note: {str(e)})",
            "raw_articles": articles,
            "extracted_query": query,
        }
