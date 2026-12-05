import os
import re
import time
import json
from concurrent.futures import ThreadPoolExecutor, wait
from dotenv import load_dotenv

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
        Respects remaining serverless deadline budget; returns None on timeout/failure.
        """
        if not ai_client or not types or not articles:
            return None
        wait_limit = max(0.0, min(3.5, float(timeout_budget)))
        if wait_limit < 0.8:
            print(f"[ml_model] Skipping Gemini RAG call (remaining budget {wait_limit:.2f}s < 0.8s).")
            return None

        evidence_lines = []
        for idx, art in enumerate(articles[:8], 1):
            pub = art.get("publisher") or art.get("source") or "Unknown"
            tier = art.get("source_tier", "General Web")
            title = art.get("title", "")
            snippet = art.get("snippet") or art.get("summary") or ""
            url = art.get("url", "")
            evidence_lines.append(
                f"[{idx}] Publisher: {pub} | Tier: {tier}\n"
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
2. IMPORTANT: Do NOT mark a claim as "{VERDICT_FAKE}" merely because evidence is sparse or inconclusive — use "{VERDICT_UNVERIFIED}" whenever retrieved sources do not clearly confirm or refute the claim.
3. FACT-CHECK DEBUNK WEIGHTING: If a Google Fact Check or any Fact-Checker / Trusted News article explicitly debunks the claim (e.g., Rating: False, Fake, Misleading, Hoax, Fact Check proving it untrue, or stating the event did NOT happen), weight that heavily and classify as "{VERDICT_FAKE}" with high confidence.
4. confidence must be an integer 0-100 reflecting publisher tier ("Official / Fact-Check" > "Trusted News" > "General Web") and source consensus.
5. summary must be a concise 2-3 sentence forensic explanation explicitly referencing the specific publishers/fact-checkers found in the evidence.
6. source_stances must map EVERY retrieved source URL above to one of: "Supports", "Refutes", or "Mentions"."""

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
                            "summary": {"type": "STRING"},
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
                        "required": ["verdict", "confidence", "summary", "source_stances"],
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
            stances = self._normalize_stances(parsed.get("source_stances"), articles[:8])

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

            return {
                "verdict": verdict,
                "confidence": conf,
                "summary": summary,
                "source_stances": stances,
            }
        except Exception as e:
            print(f"[ml_model] Gemini RAG error: {e}")
            return None
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def _synthesize_live_evidence_no_llm(self, articles: list) -> dict:
        """
        Deterministic multi-source evidence consensus used when live search succeeded
        but Gemini API is unavailable or timed out (heavily weights Fact-Check debunks).
        """
        top_articles = articles[:8]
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
            return {
                "verdict": VERDICT_FAKE,
                "confidence": 90 if first_debunk.get("source_tier") == "Official / Fact-Check" else 84,
                "summary": (
                    f"Fact-checking and reputable news sources ({pub_str}) explicitly refute or flag this claim "
                    f"as false or misleading. Top debunking report from {first_debunk.get('publisher')}: "
                    f"\"{first_debunk.get('title')}\"."
                ),
                "source_stances": stances,
            }

        if len(official_hits) >= 1 or len(trusted_hits) >= 2:
            conf = 90 if official_hits else 85
            return {
                "verdict": VERDICT_REAL,
                "confidence": conf,
                "summary": (
                    f"Multiple credible news and official publishers ({pub_str}) report matching coverage "
                    f"corroborating key details of this claim. Top matched article: \"{top_articles[0].get('title')}\"."
                ),
                "source_stances": stances,
            }

        if len(trusted_hits) == 1:
            return {
                "verdict": VERDICT_REAL,
                "confidence": 75,
                "summary": (
                    f"Credible news coverage from {trusted_hits[0].get('publisher')} aligns with elements of the claim "
                    f"(alongside {pub_str}). Additional independent corroboration is recommended."
                ),
                "source_stances": stances,
            }

        return {
            "verdict": VERDICT_UNVERIFIED,
            "confidence": 45,
            "summary": (
                f"Retrieved general web references ({pub_str}), but no authoritative fact-checker or multiple "
                f"trusted news outlets conclusively confirm or refute the specific claim."
            ),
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

        # Never label a claim Fake simply because no live news matched.
        # Reserve Likely Fake in offline mode for strong known hoax patterns only;
        # otherwise use "Unverified / Insufficient Evidence".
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
        elif any(p in text_lower for p in known_hoax_phrases) or fake_prob >= 0.72:
            verdict = VERDICT_FAKE
            confidence = int(round(max(fake_prob, 0.75) * 100))
            summary = (
                f"Offline fallback mode: linguistic pattern matches known misinformation indicators "
                f"({reason_note}). Independent live source verification is recommended."
            )
        else:
            verdict = VERDICT_UNVERIFIED
            confidence = int(round(min(max(combined_real_prob, fake_prob) * 100, 60)))
            summary = (
                f"Insufficient live evidence was retrieved to confirm or refute this claim ({reason_note}). "
                f"Evaluated in offline TF-IDF fallback mode without external corroboration."
            )

        return {
            "verdict": verdict,
            "prediction": verdict,
            "confidence": confidence,
            "summary": summary,
            "fact_check_info": summary,
            "source_stances": [],
            "mode": "offline_fallback",
            "offline_fallback": True,
            "source_verification": source_verification,
            "supporting_sources": [],
        }

    def predict(self, text, channel_url=None):
        deadline = time.monotonic() + 7.5
        source_verification = self.verifier.verify_source(channel_url)
        q_budget = max(0.0, min(1.4, deadline - time.monotonic() - 5.2))
        query = self.extract_keywords(text, timeout_budget=q_budget)

        live_results = []
        live_error = None
        search_budget = max(1.0, min(3.8, deadline - time.monotonic() - 2.0))
        try:
            from multi_source_verifier import live_search_by_keywords
            live_results = live_search_by_keywords(query or text, timeout_budget=search_budget)
        except Exception as e:
            live_error = str(e)
            print(f"[ml_model] Live search failed: {e}")

        if live_results:
            top_articles = live_results[:8]
            rag_budget = max(0.0, deadline - time.monotonic() - 0.15)
            rag_out = self._run_gemini_rag(text, top_articles, source_verification, timeout_budget=rag_budget)

            if rag_out is not None:
                mode = "rag_live"
                offline_flag = False
                verdict = rag_out["verdict"]
                confidence = rag_out["confidence"]
                summary = rag_out["summary"]
                stances = rag_out["source_stances"]
            else:
                # Gemini unavailable/failed, but real live evidence exists:
                # synthesize verdict deterministically without guessing with TF-IDF.
                synth = self._synthesize_live_evidence_no_llm(top_articles)
                mode = "offline_fallback" if ai_client is not None else "live_evidence_fallback"
                offline_flag = (mode == "offline_fallback")
                verdict = synth["verdict"]
                confidence = synth["confidence"]
                summary = synth["summary"]
                stances = synth["source_stances"]

            supporting_sources = self._format_supporting_sources(top_articles, stances)
            return {
                "verdict": verdict,
                "prediction": verdict,
                "confidence": int(confidence),
                "summary": summary,
                "fact_check_info": summary,
                "source_stances": stances,
                "mode": mode,
                "offline_fallback": offline_flag,
                "source_verification": source_verification,
                "supporting_sources": supporting_sources,
            }

        reason = live_error if live_error else "no matching live articles found"
        return self._offline_tfidf_fallback(text, source_verification, reason)


# Singleton instance
nlp_model = FakeNewsModel()
