# RumorBuster — Complete Website & Project Summary

**Digital Content Verification, Origin Provenance & Multi-Modal Media Forensics Platform**  
- **GitHub Repository:** `Keshav018-miet/RumerBuster` (`main` branch)  
- **Tech Stack:** Python 3, Flask, Jinja2, SQLite, Scikit-learn, spaCy, Google Gemini 2.5 Flash, PyTorch / timm / MTCNN, OpenCV, Pillow, ImageHash, Cloudflare Tunnel  

---

## 1. What Is RumorBuster?
RumorBuster is a full-stack web application designed to detect **fake news**, verify **live breaking claims**, trace the **"Ground Zero" origin** of rumors and URLs, inspect **images and videos** for deepfake manipulation traces, and prove **cryptographic file integrity** with an auditable Chain of Custody.

### The Problem It Solves
1. **Viral Disinformation:** False claims spread rapidly across messaging apps and social feeds before human fact-checkers can react.
2. **Synthetic & Altered Media:** Compressed screenshots, edited photos, and AI-generated deepfakes fool visual inspection and break standard byte hashes.
3. **Static AI Limitations:** Offline NLP models trained on historical datasets fail on breaking news and hallucinate without real-time evidence.

### The RumorBuster Approach
- **Strict Evidence-First Verification:** News claims are only marked **TRUE / VERIFIED SOURCE** when backed by real-time matching news outlets or verified official sources; unsubstantiated claims strictly default to **FALSE / NO VERIFIED SOURCE**.
- **Real-Time Multi-Source RAG:** Concurrent search across Google News RSS, NewsAPI, Inshorts, and Open-News paired with Google Gemini 2.5 Flash synthesis (plus graceful keyless fallback).
- **Cryptographic & Perceptual Auditability:** Combines SHA-256 bit-level hashing, DCT perceptual hashing (`pHash`), EXIF metadata inspection, and immutable SQLite UUID case ledgers.

---

## 2. Website Pages & Modules Overview

| Route | Module / Page | Core Functionality |
| :--- | :--- | :--- |
| `/` | **Landing Page** | Introduces RumorBuster, live operational status footer, and quick navigation. |
| `/overview`, `/about` | **App Overview & Slide Deck** | Interactive 7-slide architecture presentation, performance benchmarks, and downloadable `.pptx`/`.pdf` docs. |
| `/register`, `/login`, `/logout` | **Authentication** | Salted PBKDF2-HMAC-SHA256 user registration/login and `@login_required` session protection. |
| `/dashboard` | **Forensic Hub** | Unified control panel linking to all verification and forensic tools. |
| `/news` | **News Analysis Module** | Evaluates headline, article body, and optional source/channel URL (`ChannelVerifier` + live news lookup + TF-IDF Logistic Regression fallback). Enforces strict source-backed TRUE/FALSE verdict. |
| `/live_fact_check` (`POST /verify/live`) | **Live Web Fact-Checker (RAG)** | Extracts entities (`spaCy`), runs concurrent multi-source news retrieval, deduplicates articles, and synthesizes a verdict via Gemini 2.5 Flash. |
| `/origin_trace` (`POST /api/origin_trace`) | **Origin & Provenance Tracer** | Queries Wayback Machine CDX API, ICANN RDAP domain age/risk, OpenGraph metadata, chronological news timelines, claim recurrence hash, and submitter IP geolocation. |
| `/image` | **Image Analysis Module** | Computes SHA-256, perceptual `pHash`, extracts camera/software EXIF metadata (`exifread` / `Pillow`), and scores manipulation likelihood. |
| `/video` | **Video Analysis Module** | Computes SHA-256, extracts key video frames via OpenCV (`fps`, resolution, duration), and evaluates temporal deepfake flags. |
| `/integrity` | **File Integrity Checker** | Compares Original File vs. Suspect File using exact SHA-256 cryptographic hashes and visual `pHash`. |
| `/history` | **Investigation History** | Lists all past forensic records stored in SQLite (`rumorbuster.db`). |
| `/report/<record_id>` | **Forensic Case Report** | Displays UUID, timestamp, strict TRUE/FALSE verdict buttons, confidence score, clean `Link 1` / `Link 2` source cards, hashes, media EXIF table, Chain of Custody, and 1-click print/PDF export. |

---

## 3. Core Architecture & Codebase Map

| File | Role |
| :--- | :--- |
| `app.py` | Main Flask WSGI controller, authentication routes, lazy model loading, file upload security (`secure_filename`), API endpoints, and document serving. |
| `ml_model.py` | `ChannelVerifier` (trusted official/news source registry) and `FakeNewsModel` (spaCy NER, keyword extractor, live news priority lookup, TF-IDF + Logistic Regression fallback). |
| `live_search.py` | Entity extraction, URL scraping (`BeautifulSoup4`), Gemini 2.5 Flash RAG claim verification, and direct-article fallback when no API key is active. |
| `multi_source_verifier.py` | Concurrent news aggregator using `ThreadPoolExecutor` across PyGoogleNews RSS, NewsAPI, Inshorts endpoints, and Open-News with article deduplication. |
| `source_tracer.py` | Ground Zero provenance engine: URL normalization, Wayback CDX earliest snapshot, ICANN RDAP domain maturity scoring, Google Fact Check API, and IP geolocation. |
| `deepfake_api.py` | Deep learning computer vision module (`DeepFakeService`) implementing MTCNN face detection (30% margin) and EfficientNet-B7 (`tf_efficientnet_b7_ns` via `timm`). |
| `utils.py` | Cryptographic SHA-256 (`hashlib`), perceptual DCT `pHash` (`imagehash`), EXIF parsing (`exifread`/`Pillow`), OpenCV frame extraction, and lightweight media checks. |
| `database.py` | SQLite schema (`users`, `forensic_records`, `origin_traces`) with parameterized `?` queries, salted password hashing, and Vercel `/tmp` support. |
| `templates/` & `static/` | Responsive Jinja2 templates (14 HTML pages), CSS custom variables with zero-flicker Dark/Light Mode (`localStorage`), and client-side JS helpers. |

---

## 4. Database Schema (`rumorbuster.db`)
1. **`users`**: `id`, `username`, `email`, `password_hash`, `timestamp` (auto-seeds default `admin` account if empty).
2. **`forensic_records`**: `id`, `record_id` (UUID), `analysis_type`, `input_name`, `file_type`, `file_size`, `sha256_hash`, `perceptual_hash`, `result`, `confidence`, `metadata_json`, `fact_check_info`, `timestamp`.
3. **`origin_traces`**: `id`, `trace_id`, `query_text`, `query_type`, `query_hash`, `earliest_date`, `ground_zero_source`, `ground_zero_url`, `domain_age_days`, `submitter_ip`, `submitter_geo`, `summary_json`, `timestamp`.

---

## 5. Performance Benchmarks
- **Offline NLP Text Classification:** `2.4 ms`
- **Multi-Source Live RAG Retrieval:** `1.8 - 2.4 s`
- **GPU Deepfake Inference:** `320 ms`
- **Serverless Cold Boot:** `1.1 s`
- **Cryptographic SHA-256 Hashing:** `< 45 ms`
- **Origin Tracer (Wayback CDX + RDAP):** `850 ms - 1.2 s`
