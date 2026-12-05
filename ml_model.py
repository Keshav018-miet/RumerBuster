import os
import re
import time
import json
import hashlib
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from concurrent.futures import ThreadPoolExecutor, wait
from dotenv import load_dotenv

from multi_source_verifier import CLAIM_VERIFICATION_CACHE

try:
    from google import genai
    from google.genai import types
except Exception:
    genai = None
    types = None

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")

try:
    if GEMINI_API_KEY and GEMINI_API_KEY != "your_gemini_api_key_here" and genai:
        ai_client = genai.Client(api_key=GEMINI_API_KEY)
    else:
        ai_client = None
except Exception as e:
    print(f"[ml_model] Failed to initialize Gemini client: {e}")
    ai_client = None

VERDICT_REAL = "Verified / Likely Real"
VERDICT_FAKE = "Likely Fake / Misleading"
VERDICT_UNVERIFIED = "Unverified / Insufficient Evidence"
VALID_VERDICTS = {VERDICT_REAL, VERDICT_FAKE, VERDICT_UNVERIFIED}
VALID_STANCES = {"Supports", "Refutes", "Mentions"}
VALID_ATOMIC_STATUSES = {"Supported", "Refuted", "Unverified"}
VALID_VIRAL_RISKS = {"Low", "Moderate", "High"}

DEBUNK_MARKERS = (
    "rating: false",
    "rating: fake",
    "rating: misleading",
    "rating: mostly false",
    "rating: altered",
    "fake alert",
    "fake news",
    "fake claim",
    "false claim",
    "hoax",
    "debunk",
    "misleading",
    "not true",
    "did not",
    "did not declare",
    "no, ",
    "fact check:",
)

VIRAL_BAIT_PATTERNS = (
    r"\burgent\b",
    r"\bbreaking\s*(?:news|now|alert|today)?[!:\-]*",
    r"\bshare\s+(?:this|fast|immediately|before\s+(?:it\s+is\s+)?deleted)\b",
    r"\bforward\s+(?:to|as\s+received|this\s+to\s+everyone|immediately)\b",
    r"\bwhatsapp\b",
    r"\bmust\s+(?:watch|read|share)\b",
    r"\b100%\s*(?:true|real|confirmed)\b",
    r"\bshocking\b",
    r"\bmiracle\s+cure\b",
    r"\bsecretly\b",
    r"\bgovt\s+hiding\b",
    r"\bdoctors\s+hate\b",
    r"!!+",
)

RECENCY_ASSERTION_PATTERNS = (
    r"\btoday\b",
    r"\bjust\s+now\b",
    r"\bright\s+now\b",
    r"\bhappening\s+now\b",
    r"\bthis\s+morning\b",
    r"\btonight\b",
    r"\byesterday\b",
    r"\bbreaking\b",
    r"\blatest\s+update\b",
    r"\bviral\s+today\b",
)


def _get_current_dates():
    """Returns exact current UTC datetime and formatted UTC + IST date strings."""
    now_utc = datetime.now(timezone.utc)
    ist_tz = timezone(timedelta(hours=5, minutes=30))
    now_ist = now_utc.astimezone(ist_tz)
    return {
        "now_utc": now_utc,
        "utc_str": now_utc.strftime("%Y-%m-%d %H:%M UTC"),
        "ist_str": now_ist.strftime("%Y-%m-%d %H:%M IST"),
    }


def _parse_article_date(date_str: str):
    """Best-effort parser for RSS RFC-2822 and ISO-8601 timestamps -> timezone-aware UTC datetime."""
    if not date_str or not isinstance(date_str, str):
        return None
    s = date_str.strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        iso = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    m = re.search(r"(\d{4}-\d{2}-\d{2})", s)
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y-%m-%d").replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return None


def _detect_out_of_context_date(claim_text: str, articles: list, now_utc: datetime) -> bool:
    """
    Detects whether a claim asserts current/breaking recency while retrieved
    news/fact-check reports are older than 45 days (recycled old news).
    Ignores Wikipedia article edit timestamps since wiki edits are not news dates.
    """
    if not claim_text or not articles:
        return False
    low = claim_text.lower()
    claims_recency = any(re.search(pat, low) for pat in RECENCY_ASSERTION_PATTERNS)
    if not claims_recency:
        return False

    news_ages_days = []
    debunk_ages_days = []
    for art in articles:
        pub_low = (art.get("publisher") or art.get("source") or "").strip().lower()
        if pub_low == "wikipedia":
            continue
        dt = _parse_article_date(art.get("published_date") or art.get("published_time") or "")
        if dt is not None:
            age_days = (now_utc - dt).total_seconds() / 86400.0
            news_ages_days.append(age_days)
            if FakeNewsModel._has_explicit_debunk(art):
                debunk_ages_days.append(age_days)

    if debunk_ages_days and min(debunk_ages_days) > 45.0:
        return True
    if not news_ages_days:
        return False
    return min(news_ages_days) > 45.0


def _assess_viral_risk(claim_text: str, verdict: str = VERDICT_UNVERIFIED, out_of_context_date: bool = False) -> str:
    """
    Evaluates viral manipulation risk ("Low", "Moderate", "High") from forward-bait,
    urgency, all-caps ratio, fake/debunked verdict, or recycled-date context.
    """
    text = (claim_text or "").strip()
    low = text.lower()
    cue_hits = sum(1 for pat in VIRAL_BAIT_PATTERNS if re.search(pat, low))

    alpha_chars = [c for c in text if c.isalpha()]
    upper_ratio = (sum(1 for c in alpha_chars if c.isupper()) / len(alpha_chars)) if len(alpha_chars) >= 20 else 0.0
    if upper_ratio > 0.45:
        cue_hits += 1

    if cue_hits >= 2 or (verdict == VERDICT_FAKE and (cue_hits >= 1 or out_of_context_date)):
        return "High"
    if cue_hits == 1 or verdict == VERDICT_FAKE or out_of_context_date:
        return "Moderate"
    return "Low"


def _decompose_atomic_claims_heuristic(text: str, articles: list, overall_verdict: str) -> list:
    """
    Breaks a claim or multi-sentence forward into up to 3 atomic checkable sub-claims
    (filtering out pure forward-bait lines) and evaluates each clause independently
    against retrieved supporting vs refuting evidence.
    """
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []

    raw_parts = re.split(r"(?<=[.!?])\s+|\s*[\r\n;]+\s*|\s+\band\b\s+(?=[A-Z])", clean)
    clauses = []
    for part in raw_parts:
        p = re.sub(
            r"^(?:urgent(?:\s+whatsapp)?\s+alert|share\s+immediately\s+before\s+deleted|forward\s+to\s+everyone|breaking\s+today)\s*[!:\-]*\s*",
            "",
            part.strip(" \t\r\n.-"),
            flags=re.I,
        ).strip()
        if not p or len(p) < 16:
            continue
        if len(p.split()) <= 6 and any(w in p.lower() for w in ("share", "deleted", "forward", "alert")):
            continue
        clauses.append(p[:220])
        if len(clauses) == 3:
            break
    if not clauses:
        clauses = [clean[:220]]

    article_blobs = []
    for a in articles[:10]:
        blob = f"{a.get('title', '')} {a.get('snippet', '') or a.get('summary', '')}".lower()
        is_debunk = FakeNewsModel._has_explicit_debunk(a)
        is_credible = a.get("source_tier") in ("Official / Fact-Check", "Trusted News")
        article_blobs.append((blob, is_debunk, is_credible))

    atomic_list = []
    for clause in clauses:
        tokens = [
            tok for tok in re.findall(r"[a-z0-9]{3,}", clause.lower())
            if tok not in {"that", "this", "with", "from", "have", "were", "will", "about", "today", "claims", "viral", "also"}
        ]
        min_match = min(2, max(1, len(tokens)))
        refuted_hit = any(
            is_debunk and sum(1 for t in tokens if t in blob) >= min_match
            for blob, is_debunk, _ in article_blobs
        )
        supported_hit = any(
            (not is_debunk) and is_cred and sum(1 for t in tokens if t in blob) >= min_match
            for blob, is_debunk, is_cred in article_blobs
        )
        if refuted_hit:
            status = "Refuted"
        elif supported_hit:
            status = "Supported"
        elif overall_verdict == VERDICT_FAKE and len(clauses) == 1:
            status = "Refuted"
        elif overall_verdict == VERDICT_REAL and len(clauses) == 1:
            status = "Supported"
        else:
            status = "Unverified"

        atomic_list.append({"claim": clause, "status": status})

    return atomic_list[:3]


class ChannelVerifier:
    def __init__(self):
        self.verified_channels = [
            {
                "id": "defence_squad",
                "name": "Defence Squad Official",
                "category": "Defense & Military News",
                "patterns": [
                    r"youtube\.com/c/defencesquad",
                    r"youtube\.com/@defencesquad",
                    r"instagram\.com/defencesquad",
                    r"twitter\.com/defence_squad_",
                    r"t\.me/dsquadofficial",
                    r"bit\.ly/defencesquadapp",
                ],
                "trust_score": 95,
                "status": "Verified Official Channel",
                "badge": "VERIFIED_OFFICIAL",
            }
        ]

        self.trusted_domains = {
            "reuters.com": ("Reuters Official", 98),
            "bbc.com": ("BBC News", 95),
            "pib.gov.in": ("Press Information Bureau (Govt of India)", 99),
            "defense.gov": ("US Dept of Defense", 98),
            "isro.gov.in": ("ISRO Official", 99),
            "drdo.gov.in": ("DRDO Official", 99),
            "thehindu.com": ("The Hindu", 95),
            "altnews.in": ("Alt News (Fact-Checker)", 96),
            "boomlive.in": ("BOOM Fact Check", 96),
            "factchecker.in": ("FactChecker.in", 96),
            "snopes.com": ("Snopes", 95),
            "politifact.com": ("PolitiFact", 95),
        }

    def verify_source(self, channel_input):
        if not channel_input or not channel_input.strip():
            return {
                "provided": False,
                "channel_name": "Not Provided",
                "status": "No Channel Specified",
                "trust_score": 50,
                "badge": "UNSPECIFIED",
                "details": "No specific source link or handle was provided with this article.",
            }

        cleaned_input = channel_input.strip().lower()

        for ch in self.verified_channels:
            for pattern in ch["patterns"]:
                if re.search(pattern, cleaned_input):
                    return {
                        "provided": True,
                        "channel_name": ch["name"],
                        "category": ch["category"],
                        "status": ch["status"],
                        "trust_score": ch["trust_score"],
                        "badge": ch["badge"],
                        "details": f"Authenticated match with official registry for {ch['name']}.",
                    }

        for domain, (name, score) in self.trusted_domains.items():
            if domain in cleaned_input:
                return {
                    "provided": True,
                    "channel_name": name,
                    "status": "Trusted News Domain",
                    "trust_score": score,
                    "badge": "TRUSTED_DOMAIN",
                    "details": f"Source matched known trusted domain: {domain}.",
                }

        return {
            "provided": True,
            "channel_name": channel_input.strip(),
            "status": "Unverified / Unknown Channel",
            "trust_score": 45,
            "badge": "UNVERIFIED",
            "details": "Channel link provided, but not found in the pre-verified official database.",
        }


class FakeNewsModel:
    def __init__(self):
        self.dataset = [
            ("The earth is flat and scientists have been lying to us.", 1),
            ("New study shows that eating apples cures all forms of cancer instantly.", 1),
            ("Aliens landed in New York yesterday and nobody noticed.", 1),
            ("The government is secretly controlled by lizard people.", 1),
            ("Breaking: Water found to be wet.", 1),
            ("NASA launches new rover to Mars to study geological history.", 0),
            ("The stock market closed higher today after tech earnings were reported.", 0),
            ("A new species of frog was discovered in the Amazon rainforest.", 0),
            ("The president signed a new bill into law regarding infrastructure.", 0),
            ("Local team wins the championship game after a stunning comeback.", 0),
            ("Consuming excessive amounts of sugar is linked to health issues.", 0),
            ("Eating garlic cures COVID-19 in 24 hours.", 1),
            ("5G networks are causing the spread of viruses.", 1),
            ("Global temperatures reached record highs this summer.", 0),
            ("Drinking bleach will clean your body of all toxins.", 1),
        ]
        self.model = None
        self.verifier = ChannelVerifier()
        self.nlp = None

    def train_model(self):
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer
            from sklearn.linear_model import LogisticRegression
            from sklearn.pipeline import make_pipeline

            texts = [item[0] for item in self.dataset]
            labels = [item[1] for item in self.dataset]  # 1 = Fake, 0 = Real
            self.model = make_pipeline(TfidfVectorizer(), LogisticRegression())
            self.model.fit(texts, labels)
            print("Model training complete.")
        except Exception as e:
            print(f"ML training note: {e}")
            self.model = None

    def extract_keywords(self, text, timeout_budget: float = 1.4):
        try:
            from live_search import extract_search_query
            q = extract_search_query(text, timeout_budget=timeout_budget)
            if q:
                return q
        except Exception:
            pass
        import string
        stop_words = {
            "a", "an", "the", "in", "on", "at", "to", "for", "of", "with", "is",
            "are", "was", "were", "and", "or", "by", "from", "as", "about", "that", "this",
        }
        text_clean = text.translate(str.maketrans("", "", string.punctuation))
        tokens = [t.lower() for t in text_clean.split() if t.lower() not in stop_words]
        fallback = " ".join(tokens[:7])
        return fallback if fallback else text[:100]

    @staticmethod
    def _has_explicit_debunk(article: dict) -> bool:
        """Detect explicit debunk / false rating wording in an article or fact-check."""
        hay = f"{article.get('title', '')} {article.get('snippet', '') or article.get('summary', '')}".lower()
        return any(marker in hay for marker in DEBUNK_MARKERS)

    @staticmethod
    def _normalize_stances(raw_stances, articles: list) -> list:
        """Ensure every retrieved source URL has a valid stance mapping."""
        stance_by_url = {}
        if isinstance(raw_stances, list):
            for entry in raw_stances:
                if isinstance(entry, dict):
                    u = (entry.get("url") or "").strip()
                    s = entry.get("stance", "Mentions")
                    if u and s in VALID_STANCES:
                        stance_by_url[u] = s
        elif isinstance(raw_stances, dict):
            for u, s in raw_stances.items():
                if s in VALID_STANCES:
                    stance_by_url[str(u).strip()] = s

        normalized = []
        for art in articles:
            url = (art.get("url") or "").strip()
            if not url:
                continue
            stance = stance_by_url.get(url)
            if not stance:
                if FakeNewsModel._has_explicit_debunk(art):
                    stance = "Refutes"
                elif art.get("source_tier") in ("Official / Fact-Check", "Trusted News"):
                    stance = "Supports"
                else:
                    stance = "Mentions"
            normalized.append({
                "url": url,
                "publisher": art.get("publisher") or art.get("source") or "Web Source",
                "stance": stance,
            })
        return normalized

    @staticmethod
    def _normalize_atomic_claims(raw_atomic, fallback_text: str, articles: list, verdict: str) -> list:
        normalized = []
        if isinstance(raw_atomic, list):
            for item in raw_atomic[:3]:
                if isinstance(item, dict):
                    c = (item.get("claim") or "").strip()
                    st = item.get("status", "Unverified")
                    if st not in VALID_ATOMIC_STATUSES:
                        st = "Unverified"
                    if c:
                        normalized.append({"claim": c[:240], "status": st})
        if normalized:
            return normalized
        return _decompose_atomic_claims_heuristic(fallback_text, articles, verdict)

    @staticmethod
    def _format_supporting_sources(articles: list, source_stances: list) -> list:
        stance_map = {s["url"]: s["stance"] for s in source_stances}
        formatted = []
        for i, art in enumerate(articles):
            url = art.get("url", "")
            formatted.append({
                "title": art.get("title") or art.get("publisher") or f"Source {i + 1}",
                "source": art.get("publisher") or art.get("source") or "News Outlet",
                "publisher": art.get("publisher") or art.get("source") or "News Outlet",
                "url": url,
                "published_date": art.get("published_date") or art.get("published_time") or "",
                "snippet": art.get("snippet") or art.get("summary") or "",
                "source_tier": art.get("source_tier", "General Web"),
                "stance": stance_map.get(url, "Mentions"),
            })
        return formatted

    def _run_gemini_rag(self, claim: str, articles: list, source_verification: dict, timeout_budget: float = 3.2):
        """
        True RAG over retrieved multi-source articles using Gemini 2.5 Flash.
        Passes exact UTC/IST current dates + each source's publication date, decomposes
        up to 3 atomic claims, assesses viral_risk, and returns strict JSON or None.
        """
        if not ai_client or not types or not articles:
            return None
        wait_limit = max(0.0, min(3.5, float(timeout_budget)))
        if wait_limit < 0.8:
            print(f"[ml_model] Skipping Gemini RAG call (remaining budget {wait_limit:.2f}s < 0.8s).")
            return None

        dates = _get_current_dates()
        evidence_lines = []
        for idx, art in enumerate(articles[:8], 1):
            pub = art.get("publisher") or art.get("source") or "Unknown"
            tier = art.get("source_tier", "General Web")
            pub_date = art.get("published_date") or art.get("published_time") or "Unknown Date"
            title = art.get("title", "")
            snippet = art.get("snippet") or art.get("summary") or ""
            url = art.get("url", "")
            evidence_lines.append(
                f"[{idx}] Publisher: {pub} | Tier: {tier} | Published: {pub_date}\n"
                f"Title: {title}\n"
                f"Snippet: {snippet}\n"
                f"URL: {url}"
            )

        channel_note = (
            f"Submitted Channel Check: {source_verification.get('channel_name')} "
            f"({source_verification.get('status')}, trust={source_verification.get('trust_score')}/100)"
        )
        evidence_block = "\n\n".join(evidence_lines)

        prompt = f"""You are RumorBuster's senior forensic fact-checking RAG engine.
Current Reference Date/Time: {dates['utc_str']} ({dates['ist_str']})

Evaluate the USER CLAIM strictly against the RETRIEVED EVIDENCE below.

USER CLAIM:
\"\"\"{claim}\"\"\"

{channel_note}

RETRIEVED EVIDENCE:
{evidence_block}

Rules:
1. Choose verdict strictly as one of:
   - "{VERDICT_REAL}"
   - "{VERDICT_FAKE}"
   - "{VERDICT_UNVERIFIED}"
   IMPORTANT: Do NOT mark a claim as "{VERDICT_FAKE}" merely because evidence is sparse or inconclusive — use "{VERDICT_UNVERIFIED}" whenever retrieved sources do not clearly confirm or refute it.
2. FACT-CHECK DEBUNK WEIGHTING: If any Fact-Checker / Trusted News article explicitly debunks the claim (e.g., Rating: False, Fake, Misleading, Hoax, or proving it did NOT happen), weight that heavily toward "{VERDICT_FAKE}".
3. RECYCLED OLD NEWS CHECK (`out_of_context_date`): Compare the Current Reference Date against each source's Published date. If the claim frames an old event (>30-45 days old or older year) as "breaking today / just happened / right now", set `out_of_context_date: true` and note it in `whats_false_or_missing`.
4. ATOMIC CLAIM DECOMPOSITION (`atomic_claims`): Break multi-sentence claims/forwards into up to 3 atomic checkable sub-claims and rate each as "Supported", "Refuted", or "Unverified".
5. VIRAL RISK (`viral_risk`): Rate "Low", "Moderate", or "High" based on urgency, forward-bait, sensationalism, or misinformation risk.
6. Provide concise `whats_true`, `whats_false_or_missing`, and a 2-3 sentence `summary` referencing specific publishers/fact-checkers.
7. Map EVERY retrieved source URL in `source_stances` to "Supports", "Refutes", or "Mentions"."""

        def _invoke():
            return ai_client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema={
                        "type": "OBJECT",
                        "properties": {
                            "verdict": {
                                "type": "STRING",
                                "enum": [VERDICT_REAL, VERDICT_FAKE, VERDICT_UNVERIFIED],
                            },
                            "confidence": {"type": "INTEGER"},
                            "viral_risk": {
                                "type": "STRING",
                                "enum": ["Low", "Moderate", "High"],
                            },
                            "out_of_context_date": {"type": "BOOLEAN"},
                            "whats_true": {"type": "STRING"},
                            "whats_false_or_missing": {"type": "STRING"},
                            "summary": {"type": "STRING"},
                            "atomic_claims": {
                                "type": "ARRAY",
                                "items": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "claim": {"type": "STRING"},
                                        "status": {
                                            "type": "STRING",
                                            "enum": ["Supported", "Refuted", "Unverified"],
                                        },
                                    },
                                    "required": ["claim", "status"],
                                },
                            },
                            "source_stances": {
                                "type": "ARRAY",
                                "items": {
                                    "type": "OBJECT",
                                    "properties": {
                                        "url": {"type": "STRING"},
                                        "stance": {
                                            "type": "STRING",
                                            "enum": ["Supports", "Refutes", "Mentions"],
                                        },
                                    },
                                    "required": ["url", "stance"],
                                },
                            },
                        },
                        "required": [
                            "verdict", "confidence", "viral_risk", "out_of_context_date",
                            "whats_true", "whats_false_or_missing", "summary",
                            "atomic_claims", "source_stances",
                        ],
                    },
                ),
            )

        executor = ThreadPoolExecutor(max_workers=1)
        try:
            fut = executor.submit(_invoke)
            done, _ = wait([fut], timeout=wait_limit)
            if fut not in done:
                fut.cancel()
                print(f"[ml_model] Gemini RAG timed out after {wait_limit:.2f}s.")
                return None
            response = fut.result()
            parsed = json.loads(response.text)
            verdict = parsed.get("verdict")
            if verdict not in VALID_VERDICTS:
                verdict = VERDICT_UNVERIFIED
            conf = int(max(0, min(100, int(parsed.get("confidence", 50)))))
            summary = (parsed.get("summary") or "").strip()
            whats_true = (parsed.get("whats_true") or "").strip() or "No independently confirmed facts cited."
            whats_false = (parsed.get("whats_false_or_missing") or "").strip() or "No missing or contradicted elements noted."
            out_of_context = bool(parsed.get("out_of_context_date", False)) or _detect_out_of_context_date(
                claim, articles[:8], dates["now_utc"]
            )

            stances = self._normalize_stances(parsed.get("source_stances"), articles[:8])
            atomic = self._normalize_atomic_claims(parsed.get("atomic_claims"), claim, articles[:8], verdict)

            # Safety enforcement for explicit Official / Fact-Check debunks
            official_debunks = [
                a for a in articles[:8]
                if a.get("source_tier") == "Official / Fact-Check" and self._has_explicit_debunk(a)
            ]
            if official_debunks and verdict != VERDICT_FAKE:
                refutes_count = sum(1 for s in stances if s["stance"] == "Refutes")
                if refutes_count >= 1 or len(official_debunks) >= 1:
                    verdict = VERDICT_FAKE
                    conf = max(conf, 88)

            viral_risk = parsed.get("viral_risk")
            if viral_risk not in VALID_VIRAL_RISKS:
                viral_risk = _assess_viral_risk(claim, verdict, out_of_context)
            elif verdict == VERDICT_FAKE or out_of_context:
                heuristic_risk = _assess_viral_risk(claim, verdict, out_of_context)
                rank = {"Low": 0, "Moderate": 1, "High": 2}
                if rank[heuristic_risk] > rank[viral_risk]:
                    viral_risk = heuristic_risk

            return {
                "verdict": verdict,
                "confidence": conf,
                "viral_risk": viral_risk,
                "out_of_context_date": out_of_context,
                "whats_true": whats_true,
                "whats_false_or_missing": whats_false,
                "summary": summary,
                "atomic_claims": atomic,
                "source_stances": stances,
            }
        except Exception as e:
            print(f"[ml_model] Gemini RAG error: {e}")
            return None
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def _synthesize_live_evidence_no_llm(self, claim_text: str, articles: list) -> dict:
        """
        Deterministic multi-source evidence consensus used when live search succeeded
        but Gemini API is unavailable or timed out (heavily weights Fact-Check debunks,
        checks out_of_context_date, decomposes atomic claims, and computes viral_risk).
        """
        top_articles = articles[:8]
        dates = _get_current_dates()
        out_of_context = _detect_out_of_context_date(claim_text, top_articles, dates["now_utc"])

        debunk_hits = [
            a for a in top_articles
            if a.get("source_tier") in ("Official / Fact-Check", "Trusted News")
            and self._has_explicit_debunk(a)
        ]
        official_hits = [a for a in top_articles if a.get("source_tier") == "Official / Fact-Check"]
        trusted_hits = [a for a in top_articles if a.get("source_tier") == "Trusted News"]

        stances = []
        for a in top_articles:
            if self._has_explicit_debunk(a):
                stance = "Refutes"
            elif a.get("source_tier") in ("Official / Fact-Check", "Trusted News") and not debunk_hits:
                stance = "Supports"
            else:
                stance = "Mentions"
            stances.append({
                "url": a.get("url", ""),
                "publisher": a.get("publisher") or a.get("source") or "Web Source",
                "stance": stance,
            })

        pubs = []
        for a in top_articles:
            p = a.get("publisher") or a.get("source")
            if p and p not in pubs:
                pubs.append(p)
        pub_str = ", ".join(pubs[:4]) if pubs else "live web sources"

        if debunk_hits:
            first_debunk = debunk_hits[0]
            verdict = VERDICT_FAKE
            conf = 90 if first_debunk.get("source_tier") == "Official / Fact-Check" else 84
            summary = (
                f"Fact-checking and reputable news sources ({pub_str}) explicitly refute or flag this claim "
                f"as false or misleading. Top debunking report from {first_debunk.get('publisher')}: "
                f"\"{first_debunk.get('title')}\"."
            )
            whats_true = "The referenced entities/topics exist in public discourse, as documented by retrieved sources."
            whats_false = (
                f"{first_debunk.get('publisher')} and corroborating fact-checkers explicitly refute the core claim"
                + (" — moreover, the claim appears to recycle older coverage out of date context." if out_of_context else ".")
            )
        elif out_of_context and (official_hits or trusted_hits):
            verdict = VERDICT_FAKE
            conf = 82
            summary = (
                f"Matched news reports from {pub_str} show these events occurred in an older timeframe rather than "
                f"breaking today ({dates['ist_str']}). Recycled news shared as new breaks timeline context."
            )
            whats_true = f"Historical coverage exists in {pub_str} matching the underlying event."
            whats_false = "The claim asserts recent/breaking urgency for an older archived event (out-of-context date)."
        elif len(official_hits) >= 1 or len(trusted_hits) >= 2:
            verdict = VERDICT_REAL
            conf = 90 if official_hits else 85
            summary = (
                f"Multiple credible news and official publishers ({pub_str}) report matching coverage "
                f"corroborating key details of this claim. Top matched article: \"{top_articles[0].get('title')}\"."
            )
            whats_true = f"Corroborated by live coverage from {pub_str}."
            whats_false = "No major contradictions detected across retrieved trusted sources."
        elif len(trusted_hits) == 1:
            verdict = VERDICT_REAL
            conf = 75
            summary = (
                f"Credible news coverage from {trusted_hits[0].get('publisher')} aligns with elements of the claim "
                f"(alongside {pub_str}). Additional independent corroboration is recommended."
            )
            whats_true = f"Core event reported by {trusted_hits[0].get('publisher')}."
            whats_false = "Only one major trusted outlet matched directly; secondary details remain lightly corroborated."
        else:
            verdict = VERDICT_UNVERIFIED
            conf = 45
            summary = (
                f"Retrieved general web references ({pub_str}), but no authoritative fact-checker or multiple "
                f"trusted news outlets conclusively confirm or refute the specific claim."
            )
            whats_true = f"Background topics appear in general web references ({pub_str})."
            whats_false = "No verified newsroom or official press release confirms this specific claim."

        atomic = _decompose_atomic_claims_heuristic(claim_text, top_articles, verdict)
        viral_risk = _assess_viral_risk(claim_text, verdict, out_of_context)

        return {
            "verdict": verdict,
            "confidence": conf,
            "viral_risk": viral_risk,
            "out_of_context_date": out_of_context,
            "whats_true": whats_true,
            "whats_false_or_missing": whats_false,
            "summary": summary,
            "atomic_claims": atomic,
            "source_stances": stances,
        }

    def _offline_tfidf_fallback(self, text: str, source_verification: dict, reason_note: str) -> dict:
        """
        Graceful fallback to local scikit-learn TF-IDF + LogisticRegression when
        Gemini/live retrieval fails or returns no evidence.
        """
        if not self.model:
            self.train_model()

        text_real_prob = 0.5
        if self.model is not None:
            try:
                probabilities = self.model.predict_proba([text])[0]
                text_real_prob = float(probabilities[0])
            except Exception:
                text_real_prob = 0.5

        badge = source_verification.get("badge", "UNSPECIFIED")
        trust_score = source_verification.get("trust_score", 50)

        if badge in ("VERIFIED_OFFICIAL", "TRUSTED_DOMAIN"):
            combined_real_prob = (text_real_prob * 0.55) + ((trust_score / 100.0) * 0.45)
        elif badge == "UNVERIFIED":
            combined_real_prob = (text_real_prob * 0.85) + ((trust_score / 100.0) * 0.15)
        else:
            combined_real_prob = text_real_prob

        fake_prob = 1.0 - combined_real_prob
        text_lower = text.lower()
        known_hoax_phrases = ("earth is flat", "drinking bleach", "lizard people", "cures covid", "cures all forms of cancer")

        if badge in ("VERIFIED_OFFICIAL", "TRUSTED_DOMAIN") and combined_real_prob >= 0.5:
            verdict = VERDICT_REAL
            confidence = int(round(combined_real_prob * 100))
            summary = (
                f"Offline fallback mode: source link matches {source_verification.get('channel_name')}, "
                f"though live news corroboration was unavailable ({reason_note})."
            )
            whats_true = f"Source domain authenticated as {source_verification.get('channel_name')}."
            whats_false = "Live web article cross-checking could not be completed."
        elif any(p in text_lower for p in known_hoax_phrases) or fake_prob >= 0.72:
            verdict = VERDICT_FAKE
            confidence = int(round(max(fake_prob, 0.75) * 100))
            summary = (
                f"Offline fallback mode: linguistic pattern matches known misinformation indicators "
                f"({reason_note}). Independent live source verification is recommended."
            )
            whats_true = "None confirmed offline."
            whats_false = "Claim wording aligns with known misinformation / sensationalist templates."
        else:
            verdict = VERDICT_UNVERIFIED
            confidence = int(round(min(max(combined_real_prob, fake_prob) * 100, 60)))
            summary = (
                f"Insufficient live evidence was retrieved to confirm or refute this claim ({reason_note}). "
                f"Evaluated in offline TF-IDF fallback mode without external corroboration."
            )
            whats_true = "No external corroboration available offline."
            whats_false = "Live sources could not be retrieved to confirm or debunk the claim."

        atomic = _decompose_atomic_claims_heuristic(text, [], verdict)
        viral_risk = _assess_viral_risk(text, verdict, False)

        return {
            "verdict": verdict,
            "prediction": verdict,
            "confidence": confidence,
            "viral_risk": viral_risk,
            "out_of_context_date": False,
            "whats_true": whats_true,
            "whats_false_or_missing": whats_false,
            "summary": summary,
            "fact_check_info": summary,
            "atomic_claims": atomic,
            "source_stances": [],
            "mode": "offline_fallback",
            "offline_fallback": True,
            "cached": False,
            "source_verification": source_verification,
            "supporting_sources": [],
        }

    def predict(self, text, channel_url=None, use_cache: bool = True):
        from live_search import (
            looks_like_url,
            extract_claim_from_url,
            is_safe_public_url,
            retrieve_claim_evidence,
            UnsafeUrlError,
        )

        raw_text = (text or "").strip()
        url_info = None
        if looks_like_url(raw_text):
            safe, reason = is_safe_public_url(raw_text)
            if not safe:
                raise UnsafeUrlError(reason)

        # 10-minute normalized cache lookup to protect quota & serve trending rumors instantly
        cache_key = CLAIM_VERIFICATION_CACHE.make_key(raw_text, channel_url or "", scope="nlp_rag")
        if use_cache:
            cached_hit = CLAIM_VERIFICATION_CACHE.get(cache_key)
            if cached_hit is not None:
                return cached_hit

        deadline = time.monotonic() + 7.5
        claim_for_analysis = raw_text
        url_headline = ""
        if looks_like_url(raw_text):
            url_budget = max(1.5, min(4.0, deadline - time.monotonic() - 3.5))
            url_info = extract_claim_from_url(raw_text, timeout_budget=url_budget)
            claim_for_analysis = url_info.get("extracted_text") or raw_text
            url_headline = url_info.get("headline") or ""

        source_verification = self.verifier.verify_source(channel_url)
        extracted_query = ""
        live_results = []
        live_error = None
        search_budget = max(1.0, min(3.0, deadline - time.monotonic() - 1.6))
        try:
            extracted_query, live_results = retrieve_claim_evidence(
                claim_for_analysis, headline=url_headline, timeout_budget=search_budget
            )
        except Exception as e:
            live_error = str(e)
            print(f"[ml_model] Live search failed: {e}")

        dates = _get_current_dates()
        claim_sha256 = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()

        if live_results:
            top_articles = live_results[:8]
            rag_budget = max(0.0, deadline - time.monotonic() - 0.15)
            rag_out = self._run_gemini_rag(claim_for_analysis, top_articles, source_verification, timeout_budget=rag_budget)

            if rag_out is not None:
                mode = "rag_live"
                offline_flag = False
                data = rag_out
            else:
                data = self._synthesize_live_evidence_no_llm(claim_for_analysis, top_articles)
                mode = "offline_fallback" if ai_client is not None else "live_evidence_fallback"
                offline_flag = (mode == "offline_fallback")

            supporting_sources = self._format_supporting_sources(top_articles, data["source_stances"])
            from multi_source_verifier import get_last_channel_stats
            payload = {
                "verdict": data["verdict"],
                "prediction": data["verdict"],
                "confidence": int(data["confidence"]),
                "viral_risk": data["viral_risk"],
                "out_of_context_date": bool(data["out_of_context_date"]),
                "whats_true": data["whats_true"],
                "whats_false_or_missing": data["whats_false_or_missing"],
                "summary": data["summary"],
                "fact_check_info": data["summary"],
                "atomic_claims": data["atomic_claims"],
                "source_stances": data["source_stances"],
                "url_info": url_info,
                "extracted_query": extracted_query or self.extract_keywords(claim_for_analysis),
                "claim_sha256": claim_sha256,
                "verified_at_utc": dates["utc_str"],
                "verified_at_ist": dates["ist_str"],
                "channel_stats": get_last_channel_stats(),
                "mode": mode,
                "offline_fallback": offline_flag,
                "cached": False,
                "source_verification": source_verification,
                "supporting_sources": supporting_sources,
            }
            if use_cache:
                CLAIM_VERIFICATION_CACHE.set(cache_key, payload)
            return payload

        reason = live_error if live_error else "no matching live articles found"
        fallback_payload = self._offline_tfidf_fallback(claim_for_analysis, source_verification, reason)
        fallback_payload["url_info"] = url_info
        fallback_payload["extracted_query"] = extracted_query or self.extract_keywords(claim_for_analysis)
        fallback_payload["claim_sha256"] = claim_sha256
        fallback_payload["verified_at_utc"] = dates["utc_str"]
        fallback_payload["verified_at_ist"] = dates["ist_str"]
        fallback_payload["channel_stats"] = {}
        if use_cache:
            CLAIM_VERIFICATION_CACHE.set(cache_key, fallback_payload)
        return fallback_payload


# Singleton instance
nlp_model = FakeNewsModel()
