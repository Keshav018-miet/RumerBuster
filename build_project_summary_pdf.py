"""
build_project_summary_pdf.py
============================
Generates a clean, comprehensive, up-to-date Project Summary PDF
("RumorBuster_Project_Summary.pdf") explaining the entire RumorBuster website,
all modules, architecture, algorithms, database schema, benchmarks, and files.
"""

import os
import shutil
from fpdf import FPDF
from fpdf.enums import XPos, YPos


class RumorBusterSummaryPDF(FPDF):
    def __init__(self):
        super().__init__(orientation='P', unit='mm', format='A4')
        self.set_auto_page_break(auto=True, margin=18)
        self.set_margins(15, 16, 15)

    def header(self):
        if self.page_no() > 1:
            self.set_font('Helvetica', 'I', 8)
            self.set_text_color(100, 116, 139)
            self.cell(
                0, 6,
                'RumorBuster - Complete Website & Project Summary',
                new_x=XPos.LMARGIN, new_y=YPos.NEXT, align='L'
            )
            self.set_draw_color(203, 213, 225)
            self.set_line_width(0.3)
            self.line(15, 13, 195, 13)
            self.ln(3)

    def footer(self):
        self.set_y(-14)
        self.set_font('Helvetica', 'I', 8)
        self.set_text_color(100, 116, 139)
        self.set_draw_color(203, 213, 225)
        self.set_line_width(0.3)
        self.line(15, 283, 195, 283)
        self.cell(
            0, 8,
            f"Page {self.page_no()} of {{nb}}  |  RumorBuster Digital Forensics & Verification Suite",
            new_x=XPos.RIGHT, new_y=YPos.TOP, align='C'
        )

    def section_banner(self, number, title):
        if self.get_y() > 250:
            self.add_page()
        self.ln(3)
        self.set_fill_color(15, 23, 42)
        self.set_text_color(255, 255, 255)
        self.set_font('Helvetica', 'B', 11.5)
        self.cell(
            0, 8, f"  {number}. {title.upper()}",
            fill=True, new_x=XPos.LMARGIN, new_y=YPos.NEXT, align='L'
        )
        self.set_draw_color(56, 189, 248)
        self.set_line_width(0.7)
        self.line(15, self.get_y(), 195, self.get_y())
        self.set_text_color(15, 23, 42)
        self.ln(3)

    def sub_heading(self, title):
        if self.get_y() > 265:
            self.add_page()
        self.set_font('Helvetica', 'B', 10.5)
        self.set_text_color(30, 41, 59)
        self.cell(0, 6, title, new_x=XPos.LMARGIN, new_y=YPos.NEXT, align='L')
        self.ln(0.5)

    def body_text(self, text):
        self.set_font('Helvetica', '', 9.3)
        self.set_text_color(51, 65, 85)
        self.multi_cell(0, 4.7, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(1.5)

    def bullet(self, prefix, text):
        if self.get_y() > 268:
            self.add_page()
        self.set_x(17)
        self.set_font('Helvetica', 'B', 9.2)
        self.set_text_color(15, 23, 42)
        self.cell(4, 4.6, '-', new_x=XPos.RIGHT, new_y=YPos.TOP)
        if prefix:
            w = min(self.get_string_width(prefix + ' ') + 1, 75)
            self.cell(w, 4.6, prefix + ' ', new_x=XPos.RIGHT, new_y=YPos.TOP)
        self.set_font('Helvetica', '', 9.2)
        self.set_text_color(51, 65, 85)
        rem_w = 195 - self.get_x()
        self.multi_cell(rem_w, 4.6, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        self.ln(1)

    def module_card(self, route, name, summary, details):
        if self.get_y() > 246:
            self.add_page()
        start_y = self.get_y()
        self.set_fill_color(248, 250, 252)
        self.set_draw_color(203, 213, 225)
        self.set_line_width(0.3)

        # Measure approximate box height cleanly by rendering inside padding and drawing left accent bar
        self.set_xy(18, start_y + 2)
        self.set_font('Helvetica', 'B', 10)
        self.set_text_color(15, 23, 42)
        self.cell(110, 5, name, new_x=XPos.RIGHT, new_y=YPos.TOP)

        self.set_font('Helvetica', 'B', 8.5)
        self.set_text_color(14, 116, 144)
        self.cell(64, 5, route, align='R', new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        self.set_x(18)
        self.set_font('Helvetica', 'I', 8.8)
        self.set_text_color(71, 85, 105)
        self.multi_cell(174, 4.3, summary, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        self.set_x(18)
        self.set_font('Helvetica', '', 8.8)
        self.set_text_color(51, 65, 85)
        self.multi_cell(174, 4.4, details, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        end_y = self.get_y() + 2
        # Draw border around card and blue left accent strip
        self.rect(15, start_y, 180, end_y - start_y, style='D')
        self.set_fill_color(59, 130, 246)
        self.rect(15, start_y, 1.8, end_y - start_y, style='F')
        self.set_y(end_y + 2.5)

    def table_row(self, cols, widths, is_header=False):
        if self.get_y() > 266:
            self.add_page()
        if is_header:
            self.set_fill_color(30, 41, 59)
            self.set_text_color(255, 255, 255)
            self.set_font('Helvetica', 'B', 8.8)
        else:
            self.set_fill_color(248, 250, 252)
            self.set_text_color(51, 65, 85)
            self.set_font('Helvetica', '', 8.5)
        self.set_draw_color(203, 213, 225)
        row_h = 6.5 if is_header else 6.0
        for i, text in enumerate(cols):
            self.cell(widths[i], row_h, text, border=1, fill=True,
                      new_x=XPos.RIGHT if i < len(cols) - 1 else XPos.LMARGIN,
                      new_y=YPos.TOP if i < len(cols) - 1 else YPos.NEXT)


def generate_summary_pdf():
    pdf = RumorBusterSummaryPDF()
    pdf.alias_nb_pages()
    pdf.add_page()

    # ==========================================================
    # COVER / EXECUTIVE HEADER
    # ==========================================================
    pdf.set_fill_color(15, 23, 42)
    pdf.rect(15, 15, 180, 42, style='F')

    pdf.set_xy(20, 20)
    pdf.set_font('Helvetica', 'B', 21)
    pdf.set_text_color(56, 189, 248)
    pdf.cell(0, 9, 'RUMORBUSTER', new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_x(20)
    pdf.set_font('Helvetica', 'B', 11.5)
    pdf.set_text_color(248, 250, 252)
    pdf.cell(
        0, 6.5,
        'Project Summary: Digital Content Verification & Multi-Modal Forensics Platform',
        new_x=XPos.LMARGIN, new_y=YPos.NEXT
    )

    pdf.set_x(20)
    pdf.set_font('Helvetica', '', 9)
    pdf.set_text_color(148, 163, 184)
    pdf.cell(
        0, 5.5,
        'Complete Guide to Website Features, Architecture, Verification Logic, Database & Source Files',
        new_x=XPos.LMARGIN, new_y=YPos.NEXT
    )

    # Meta grid box under cover banner
    pdf.set_y(60)
    pdf.set_fill_color(241, 245, 249)
    pdf.set_draw_color(203, 213, 225)
    pdf.rect(15, 60, 180, 15, style='FD')
    pdf.set_xy(18, 62)
    pdf.set_font('Helvetica', 'B', 8.5)
    pdf.set_text_color(30, 41, 59)
    pdf.cell(90, 5, 'GitHub Repo: Keshav018-miet/RumerBuster (main)', new_x=XPos.RIGHT, new_y=YPos.TOP)
    pdf.cell(84, 5, 'Core Stack: Python 3 + Flask + SQLite + Gemini AI', align='R', new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_x(18)
    pdf.set_font('Helvetica', '', 8.5)
    pdf.set_text_color(71, 85, 105)
    pdf.cell(90, 5, 'Capabilities: News, Live RAG, Origin Trace, Image, Video, Integrity', new_x=XPos.RIGHT, new_y=YPos.TOP)
    pdf.cell(84, 5, 'Deployment: Cloudflare HTTPS Tunnel & Vercel Ready', align='R', new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_y(78)

    # ==========================================================
    # SECTION 1: WHAT IS RUMORBUSTER & PROBLEM SOLVED
    # ==========================================================
    pdf.section_banner(1, "Website Overview & Problem Statement")
    pdf.body_text(
        "RumorBuster is an end-to-end web platform engineered to fight digital misinformation, fake breaking news, "
        "manipulated media, and anonymous propaganda links. Unlike traditional fact-checking websites that rely on "
        "slow manual journalism or isolated AI models that hallucinate, RumorBuster combines real-time web retrieval, "
        "origin provenance tracing, computer vision media checks, and cryptographic hashing into one unified audit suite."
    )
    pdf.bullet(
        "Problem 1 - Rapid Rumor Spread:",
        "False headlines circulate across social platforms and messaging groups long before manual checks are published."
    )
    pdf.bullet(
        "Problem 2 - Static AI Blindness:",
        "Standard machine learning classifiers cannot verify brand-new real-world events because their training data is frozen."
    )
    pdf.bullet(
        "Problem 3 - Media Tampering:",
        "Re-compressed screenshots, edited images, and AI deepfakes evade simple visual inspection and break byte-only hashes."
    )
    pdf.bullet(
        "The RumorBuster Solution:",
        "Enforces strict source-verified truth checks, queries live reputable news feeds concurrently, inspects domain/archive "
        "history for Ground Zero origin, and stores permanent SHA-256 + perceptual pHash audit records."
    )

    # ==========================================================
    # SECTION 2: COMPLETE WEBSITE MODULES & USER FLOWS
    # ==========================================================
    pdf.section_banner(2, "All Website Pages & Forensic Modules")
    pdf.body_text(
        "Every feature on the RumorBuster website is exposed through dedicated Flask routes and responsive Jinja2 pages "
        "featuring built-in Light and Obsidian Dark Mode (zero-flicker localStorage theme script):"
    )

    pdf.module_card(
        "Routes: / , /overview , /about",
        "1. Landing Page & Interactive Overview",
        "Public introduction, live operational status dashboard, 7-slide deck & downloads.",
        "Explains the problem statement, architecture, and real-time benchmarks. Hosts direct download links for the "
        "Presentation Slides (.pptx), Presentation Guide PDF, Complete Project Manual PDF, and this Project Summary PDF."
    )

    pdf.module_card(
        "Routes: /login , /register , /logout , /dashboard",
        "2. Authentication & Forensic Dashboard",
        "Protected user workspace backed by salted password security.",
        "Supports open user registration and login using Werkzeug PBKDF2-HMAC-SHA256 password hashing (plus a seeded admin "
        "account). All analysis modules are guarded by the @login_required decorator and accessible from /dashboard."
    )

    pdf.module_card(
        "Route: /news  (ml_model.py + report.html)",
        "3. News Analysis Module (Strict Source-Backed Verdict)",
        "Analyzes headline, article text, and optional source/channel link.",
        "Extracts key entities via spaCy NER (or stop-word keyword fallback) and searches live reputable news feeds first. "
        "ChannelVerifier checks URLs against trusted official registries (PIB, ISRO, DRDO, Reuters, BBC, NDTV, etc.). "
        "Strict Verdict Rule: Only marks TRUE / VERIFIED SOURCE when live matching sources or verified official channels confirm "
        "the claim; otherwise defaults strictly to FALSE / NO VERIFIED SOURCE. Displays clean Link 1, Link 2 source cards."
    )

    pdf.module_card(
        "Routes: /live_fact_check , POST /verify/live",
        "4. Live Web Fact-Checker (Multi-Source RAG + Gemini 2.5 Flash)",
        "Real-time claim verification against live breaking news across five feeds.",
        "Uses ThreadPoolExecutor in multi_source_verifier.py to query Google News RSS, NewsAPI, two Inshorts endpoints, and "
        "Open-News concurrently, deduplicating articles by title/URL. Gemini 2.5 Flash evaluates the claim strictly against "
        "the retrieved context and returns structured JSON. If the Gemini key is absent, it gracefully falls back to live matched news."
    )

    pdf.module_card(
        "Routes: /origin_trace , POST /api/origin_trace",
        "5. Origin & Provenance Tracer ('Ground Zero' Engine)",
        "Traces where a suspicious URL, domain, or rumor claim originated.",
        "Combines Wayback Machine CDX snapshots (earliest crawl timestamp), ICANN RDAP registration age (flags newly created "
        "burner domains), OpenGraph metadata scraping, Google Fact Check API, chronological news timelines, MD5 claim-hash "
        "recurrence counting, and submitter IP geolocation via Cloudflare headers."
    )

    pdf.module_card(
        "Routes: /image , /video  (utils.py & deepfake_api.py)",
        "6. Image & Video Forensics",
        "Inspects uploaded PNG/JPG/JPEG images and MP4/AVI/MOV videos for metadata and tampering.",
        "Sanitizes filenames via secure_filename, computes SHA-256 + DCT perceptual hash (pHash), extracts camera/editor EXIF "
        "tags (exifread & Pillow), samples video keyframes with OpenCV (FPS, resolution, duration), and evaluates manipulation score. "
        "Includes deepfake_api.py (MTCNN face crop + EfficientNet-B7 architecture) and deterministic lightweight serverless checks."
    )

    pdf.module_card(
        "Route: /integrity  (app.py + utils.py)",
        "7. Cryptographic File Integrity Verifier",
        "Compares an Original File against a Suspect File bit-for-bit and visually.",
        "Computes 64-character SHA-256 cryptographic hashes and perceptual pHashes (for images). Instantly flags files as "
        "'Match (Identical)' or 'Mismatch (Altered)' even if a single byte or EXIF tag changed."
    )

    pdf.module_card(
        "Routes: /history , /report/<record_id>",
        "8. Audit History & Forensic Case Report",
        "Permanent UUID-tracked evidence locker and 1-click printable PDF report.",
        "Shows all past investigations stored in SQLite. Each Case Report renders TRUE/FALSE verdict toggle badges, confidence "
        "score, clean Link 1 / Link 2 publisher cards, copyable SHA-256 & pHash values, media EXIF tables, and Chain of Custody logs."
    )

    # ==========================================================
    # SECTION 3: CORE ALGORITHMS & HOW THINGS WORK INSIDE
    # ==========================================================
    pdf.section_banner(3, "Core Algorithms & Technical Principles")

    pdf.sub_heading("A. News Verification Decision Pipeline (ml_model.py & report.html)")
    pdf.bullet(
        "Step 1 - Entity & Keyword Extraction:",
        "spaCy (en_core_web_sm) extracts ORG, GPE, PERSON, and EVENT entities. If fewer than 2 entities exist, punctuation "
        "and stopwords are stripped to form a clean search query."
    )
    pdf.bullet(
        "Step 2 - Live Reputable Source Priority:",
        "Queries multi_source_verifier.live_search_by_keywords(). If reputable outlets (Times of India, Hindustan Times, "
        "The Hindu, India Today, NDTV, Indian Express, Reuters, BBC) match, returns 92% Verified; general live matches yield 85%."
    )
    pdf.bullet(
        "Step 3 - Offline ML + Strict Source Gate:",
        "If live search finds no matches, TF-IDF + Logistic Regression evaluates linguistic patterns alongside ChannelVerifier. "
        "Crucially, without an official verified domain or live matching source, the verdict strictly reports FALSE / No Verified Source."
    )

    pdf.sub_heading("B. Dual-Layer Hashing (SHA-256 + Perceptual pHash)")
    pdf.bullet(
        "SHA-256 (Bit-Level Proof):",
        "Streams files in 4096-byte chunks via hashlib. Changing a single pixel or metadata byte completely alters the 64-char hash."
    )
    pdf.bullet(
        "Perceptual pHash (Visual Similarity):",
        "Uses Discrete Cosine Transform (imagehash.phash) to capture visual structure, matching resized or compressed viral copies."
    )

    pdf.sub_heading("C. Deepfake Vision Architecture (deepfake_api.py)")
    pdf.bullet(
        "MTCNN + EfficientNet-B7:",
        "Wraps the DFDC 1st-place architecture: detects face boxes via MTCNN with 30% margin expansion, normalizes tensors to "
        "ImageNet mean/std (380x380), and evaluates via tf_efficientnet_b7_ns (timm) with thread-safe lazy loading."
    )

    # ==========================================================
    # SECTION 4: SYSTEM ARCHITECTURE & TECH STACK
    # ==========================================================
    pdf.section_banner(4, "Technology Stack & Database Architecture")

    w_stack = [48, 132]
    pdf.table_row(["Layer", "Technologies Used in RumorBuster"], w_stack, is_header=True)
    pdf.table_row(["Web & Templates", "Python 3, Flask, Jinja2, HTML5, CSS Variables (Light/Dark Mode), Vanilla JS"], w_stack)
    pdf.table_row(["NLP & Fact-Checking", "Scikit-learn (TF-IDF + LogisticRegression), spaCy NER, BeautifulSoup4"], w_stack)
    pdf.table_row(["Generative AI & News", "Google Gemini 2.5 Flash (google-genai), PyGoogleNews RSS, NewsAPI, Inshorts"], w_stack)
    pdf.table_row(["Computer Vision", "PyTorch, timm (EfficientNet-B7), Facenet-PyTorch (MTCNN), OpenCV, Pillow, ImageHash"], w_stack)
    pdf.table_row(["Origin Provenance", "Wayback Machine CDX API, ICANN RDAP, Google Fact Check API, IP Geolocation"], w_stack)
    pdf.table_row(["Database & Security", "SQLite (rumorbuster.db), Parameterized Queries, Werkzeug PBKDF2-SHA256, UUID4"], w_stack)
    pdf.table_row(["Hosting & DevOps", "Cloudflare Quick Tunnel (cloudflared QUIC), Vercel Serverless Config, GitHub"], w_stack)
    pdf.ln(3)

    pdf.sub_heading("SQLite Database Tables (database.py)")
    pdf.bullet("users:", "id, username, email, password_hash (PBKDF2 salted), timestamp.")
    pdf.bullet(
        "forensic_records:",
        "id, record_id (UUID), analysis_type, input_name, file_type, file_size, sha256_hash, perceptual_hash, "
        "result, confidence, metadata_json, fact_check_info, timestamp."
    )
    pdf.bullet(
        "origin_traces:",
        "id, trace_id, query_text, query_type, query_hash, earliest_date, ground_zero_source, ground_zero_url, "
        "domain_age_days, submitter_ip, submitter_geo, summary_json, timestamp."
    )

    # ==========================================================
    # SECTION 5: CODEBASE DIRECTORY & BENCHMARKS
    # ==========================================================
    pdf.section_banner(5, "Codebase File Map & Performance Benchmarks")

    w_files = [52, 128]
    pdf.table_row(["File / Folder", "Responsibility"], w_files, is_header=True)
    pdf.table_row(["app.py", "Main Flask router, login auth, all page & API endpoints, document routes"], w_files)
    pdf.table_row(["ml_model.py", "ChannelVerifier registry + FakeNewsModel (live lookup + TF-IDF fallback)"], w_files)
    pdf.table_row(["live_search.py", "Entity extraction, web page scraper, Gemini 2.5 Flash RAG pipeline"], w_files)
    pdf.table_row(["multi_source_verifier.py", "Concurrent ThreadPoolExecutor across 5 live news feeds + deduplication"], w_files)
    pdf.table_row(["source_tracer.py", "Wayback Machine CDX, ICANN RDAP domain risk, IP geo, propagation timeline"], w_files)
    pdf.table_row(["deepfake_api.py", "MTCNN 30%-margin face detector + EfficientNet-B7 DFDC deepfake wrapper"], w_files)
    pdf.table_row(["utils.py", "SHA-256, perceptual pHash, EXIF extraction, OpenCV video frame analyzer"], w_files)
    pdf.table_row(["database.py", "SQLite connection manager, table initializer, CRUD helpers (SQLi-safe)"], w_files)
    pdf.table_row(["templates/ (14 HTML)", "base, index, overview, dashboard, news, live_search, origin_trace, image, video, report, etc."], w_files)
    pdf.ln(3)

    pdf.sub_heading("Verified Performance Benchmarks (Configured in /overview)")
    w_bench = [70, 40, 70]
    pdf.table_row(["Operation", "Latency", "Underlying Engine"], w_bench, is_header=True)
    pdf.table_row(["Text Classification (NLP)", "2.4 ms", "Scikit-learn TF-IDF + Logistic Regression"], w_bench)
    pdf.table_row(["Cryptographic Hashing", "< 45 ms", "Streaming 4KB SHA-256 + DCT pHash"], w_bench)
    pdf.table_row(["GPU Deepfake Inference", "320 ms", "MTCNN + EfficientNet-B7 Classifier"], w_bench)
    pdf.table_row(["Origin & Domain Query", "850 ms - 1.2 s", "Wayback Machine CDX + ICANN RDAP"], w_bench)
    pdf.table_row(["Serverless Cold Boot", "1.1 s", "Lazy-loaded ML models in Flask"], w_bench)
    pdf.table_row(["Live Web RAG Search", "1.8 - 2.4 s", "5-Source ThreadPool + Gemini 2.5 Flash"], w_bench)

    # Save to project root and static/docs directories so it can also be served on the web app
    filename = "RumorBuster_Project_Summary.pdf"
    base_dir = os.path.dirname(os.path.abspath(__file__))
    root_out = os.path.join(base_dir, filename)
    pdf.output(root_out)

    for sub in [
        os.path.join(base_dir, "static", "docs"),
        os.path.join(base_dir, "public", "static", "docs"),
        os.path.join(base_dir, "api", "static", "docs"),
    ]:
        os.makedirs(sub, exist_ok=True)
        shutil.copy2(root_out, os.path.join(sub, filename))

    print(f"SUCCESS: Generated {root_out} ({os.path.getsize(root_out)} bytes) across {pdf.page_no()} pages.")
    return root_out


if __name__ == "__main__":
    generate_summary_pdf()
