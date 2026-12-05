# RumorBuster — AI-Powered Digital Content Verification & Forensics Platform

**Live Demo:** [https://rumer-buster.vercel.app/](https://rumer-buster.vercel.app/)  
**Repository:** [https://github.com/Keshav018-miet/RumerBuster](https://github.com/Keshav018-miet/RumerBuster)

RumorBuster is an end-to-end digital content verification and multimedia forensics platform engineered with Python and Flask. It combats misinformation, viral hoaxes, unverified links, and synthetic/tampered media through real-time multi-source Retrieval-Augmented Generation (RAG), provenance tracing, deepfake vision analysis, and cryptographic audit trails.

---

## Key Features

- **Live Multi-Channel News Verification & RAG (`live_search.py`, `multi_source_verifier.py`):**
  - Distills raw headlines, sentences, or paragraphs into 5–8 core keywords/entities (`extract_search_query`) instead of querying raw prose verbatim.
  - Concurrently queries **Google News RSS (India & Global)**, **Fact-Checker Feeds** (`altnews.in`, `boomlive.in`, `factchecker.in`, `snopes.com`, `politifact.com`, `reuters.com`, `bbc.com`, `thehindu.com`), **GDELT 2.0 DOC API**, **PIB Press Releases RSS**, **Google Fact Check Tools API**, **Wikipedia Search API**, plus NewsAPI and Inshorts feeds under strict per-source timeouts and a combined `< 8s` serverless budget.
  - Normalizes, tiers (`Official / Fact-Check`, `Trusted News`, `General Web`), and deduplicates evidence into clickable source cards with stance tags (`Supports`, `Refutes`, `Mentions`).
- **Gemini 2.5 Flash Evidence Reasoning (`ml_model.py`):**
  - Performs structured JSON RAG synthesis over live evidence, returning a verdict (`Verified / Likely Real`, `Likely Fake / Misleading`, or `Unverified / Insufficient Evidence`), `0–100` confidence score, publisher-cited summary, and per-source stances.
  - Weights official fact-checker debunks heavily toward `Likely Fake / Misleading`, and avoids marking claims Fake solely due to missing live matches.
- **Offline TF-IDF Graceful Fallback (`ml_model.py`):**
  - Automatically falls back to the local `scikit-learn` (`TfidfVectorizer` + `LogisticRegression`) model paired with `ChannelVerifier` when Gemini or live network sources are unavailable, surfacing an explicit `mode="offline_fallback"` badge in the UI.
- **MTCNN + EfficientNet Deepfake Detection & Media Forensics (`deepfake_api.py`, `utils.py`):**
  - Computer vision deepfake classification architecture wrapping **MTCNN** face extraction (30% bounding-box margin) and **EfficientNet-B7** (`tf_efficientnet_b7_ns` via `timm`), plus EXIF metadata extraction (`ExifRead` / `Pillow`) and OpenCV keyframe inspection for images and videos.
- **Ground Zero Origin & Provenance Tracer (`source_tracer.py`):**
  - Discovers the earliest web appearance of suspicious URLs or domains via the **Wayback Machine CDX API**, evaluates domain age/burner risk via **ICANN RDAP**, scrapes OpenGraph metadata, checks Google Fact Check ClaimReview history, tracks claim-hash recurrence, and builds a chronological propagation timeline.
- **SHA-256 & Perceptual pHash Chain-of-Custody Forensics (`utils.py`, `database.py`):**
  - Generates bit-level cryptographic **SHA-256** hashes and visual **DCT perceptual hashes (`pHash`)** for media verification and two-file integrity comparisons, logging every investigation with a unique UUID in SQLite (`rumorbuster.db`) and printable PDF forensic case reports (`/report/<record_id>`).

---

## Verification Pipeline Architecture

```mermaid
flowchart LR
    U([User Claim / Headline]) --> Q["extract_search_query()<br/>5-8 Keywords / Entities"]
    Q --> P["Parallel ThreadPool Retrieval<br/>(Strict <= 3.8s Budget)"]
    P --> S1["Google News RSS (IN + Global)"]
    P --> S2["Fact-Checker RSS & Google Fact Check API"]
    P --> S3["PIB RSS · GDELT 2.0 · Wikipedia"]
    S1 & S2 & S3 --> D["Deduplicate, Normalize & Classify Tier<br/>(Official/Fact-Check · Trusted · General Web)"]
    D --> R{"Gemini 2.5 Flash RAG<br/>(Structured JSON)"}
    R -- "Live / Deterministic Consensus" --> O["Verdict Banner + Confidence Bar<br/>Consensus Strip + Clickable Evidence Cards"]
    R -- "Network / LLM Unavailable" --> F["Offline scikit-learn TF-IDF Fallback<br/>(mode='offline_fallback' Badge)"]
    F --> O
    O --> DB[("SQLite Audit Ledger<br/>UUID Chain of Custody")]
```

```text
User Input (Headline / Claim / Paragraph)
   │
   ▼
extract_search_query() ──► 5–8 clean keywords/entities (Gemini or local NER/stopword fallback)
   │
   ▼
Parallel Multi-Channel Retrieval (4s/source timeout, < 8s combined budget)
   ├─ Google News RSS (India + Global)
   ├─ Fact-Check RSS (AltNews, BOOM, Snopes, PolitiFact, PIB, Reuters, BBC, The Hindu)
   ├─ GDELT 2.0 DOC API & Google Fact Check Tools API
   └─ PIB Press Releases RSS & Wikipedia Search API
   │
   ▼
Normalize & Deduplicate (title, url, publisher, published_date, snippet, source_tier)
   │
   ├──► Live Evidence Present ──► Gemini 2.5 Flash RAG Verdict + Per-Source Stances
   │                               (or deterministic tier consensus if unkeyed)
   └──► No Network / LLM Fail  ──► Offline TF-IDF Fallback (mode="offline_fallback" badge)
   │
   ▼
UI Evidence Cards (Publisher, Tier, Stance, Confidence Bar) + SQLite Forensic Report
```

---

## Project Structure

```text
truthscan/
├── api/
│   └── index.py               # Vercel WSGI entrypoint (points to root templates/ & static/)
├── static/
│   ├── css/style.css          # Light & Obsidian Dark themes, 3-step loader, evidence cards
│   ├── js/main.js             # Theme persistence & RumorBusterVerify UI renderer
│   └── docs/                  # Downloadable project slides (.pptx) & PDF manuals
├── templates/                 # Single-source-of-truth Jinja2 templates (14 HTML views)
├── app.py                     # Main Flask routes, auth guards, REST APIs, report controller
├── live_search.py             # Smart query extraction & < 8s Live RAG orchestration
├── multi_source_verifier.py   # Concurrent multi-channel retrieval, normalization & deduplication
├── ml_model.py                # Gemini 2.5 Flash RAG verifier, ChannelVerifier & TF-IDF fallback
├── source_tracer.py           # Wayback CDX, ICANN RDAP, OpenGraph & propagation timelines
├── deepfake_api.py            # MTCNN + EfficientNet-B7 deepfake classifier service
├── utils.py                   # SHA-256, DCT pHash, EXIF extraction & OpenCV frame inspection
├── database.py                # SQLite schema with automatic /tmp/ failover on read-only hosts
├── .env.example               # Environment variable template (never commit real .env)
├── vercel.json                # Vercel Python + static routing configuration
└── requirements.txt           # Python dependencies
```

---

## Local Setup Instructions

1. **Prerequisites:** Python 3.9+ installed.
2. **Clone & Install Dependencies:**
   ```bash
   git clone https://github.com/Keshav018-miet/RumerBuster.git
   cd RumerBuster
   pip install -r requirements.txt
   ```
3. **Configure Environment Variables:**
   Copy `.env.example` to `.env` and fill in your credentials (never commit `.env`):
   ```bash
   cp .env.example .env
   ```
   Variables defined in `.env.example`:
   - `GEMINI_API_KEY`: Google AI Studio key for Gemini 2.5 Flash live RAG & keyword extraction (optional — free live consensus + offline TF-IDF run without it).
   - `GOOGLE_FACT_CHECK_API_KEY`: Optional Google Fact Check Tools API key.
   - `SECRET_KEY`: Random hex secret used to sign Flask sessions.
   - `NEWSAPI_KEY` / `SERPAPI_API_KEY`: Optional extra news search keys.
4. **Run the Server:**
   ```bash
   python app.py
   ```
5. **Open in Browser:** Visit `http://127.0.0.1:5000` (default demo login seeded on init: `admin` / `admin123`, or register a new account at `/register`).

---

## Vercel Deployment Notes

- **Single Entrypoint:** `vercel.json` routes `/static/*` cleanly via `@vercel/static` and all dynamic routes through [`api/index.py`](api/index.py), which bundles root `templates/` and `static/` via `includeFiles`.
- **Environment Variables:** Configure `GEMINI_API_KEY`, `SECRET_KEY`, and optional `GOOGLE_FACT_CHECK_API_KEY` in **Vercel Project Settings -> Environment Variables**.
- **Read-Only Filesystem Handling:** Because Vercel serverless deployments have a read-only deployment bundle, `database.py` automatically detects `VERCEL` / read-only paths and writes SQLite (`rumorbuster.db`) and temporary uploads (`UPLOAD_FOLDER`) into `/tmp/`, transparently re-initializing schema and failing over on `sqlite3.OperationalError` so history and audit logging never 500 in production.
- **Serverless Timeout Safety:** All external news APIs and Gemini calls share a combined `7.5s` deadline (`TOTAL_PIPELINE_BUDGET_SECONDS`) with non-blocking `ThreadPoolExecutor` cancellation to finish cleanly inside Vercel function limits.
