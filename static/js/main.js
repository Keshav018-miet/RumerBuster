document.addEventListener('DOMContentLoaded', () => {
    // Theme Toggle Handler
    const themeToggleBtn = document.getElementById('themeToggleBtn');
    const themeToggleIcon = document.getElementById('themeToggleIcon');
    const themeModeLabel = document.getElementById('themeModeLabel');

    function updateThemeUI(theme) {
        if (themeToggleIcon) {
            themeToggleIcon.textContent = theme === 'dark' ? '☀️' : '🌙';
        }
        if (themeModeLabel) {
            themeModeLabel.textContent = theme === 'dark' ? 'Dark' : 'Light';
        }
        if (themeToggleBtn) {
            themeToggleBtn.setAttribute('title', theme === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode');
            themeToggleBtn.setAttribute('aria-label', theme === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode');
        }
    }

    const currentTheme = document.documentElement.getAttribute('data-theme') || 'light';
    updateThemeUI(currentTheme);

    if (themeToggleBtn) {
        themeToggleBtn.addEventListener('click', () => {
            const activeTheme = document.documentElement.getAttribute('data-theme') || 'light';
            const newTheme = activeTheme === 'dark' ? 'light' : 'dark';
            document.documentElement.setAttribute('data-theme', newTheme);
            localStorage.setItem('rumorbuster_theme', newTheme);
            updateThemeUI(newTheme);
        });
    }

    // YouTube-Style Account Avatar Dropdown + Mobile Drawer Toggles
    const mobileNavToggle = document.getElementById('mobileNavToggle');
    const primaryNavDrawer = document.getElementById('primaryNavDrawer');
    const accountMenuWrap = document.getElementById('accountMenuWrap');
    const accountMenuBtn = document.getElementById('accountMenuBtn');
    const accountMenuDropdown = document.getElementById('accountMenuDropdown');

    function closeAccountDropdown() {
        if (accountMenuDropdown && accountMenuBtn) {
            accountMenuDropdown.classList.remove('is-open');
            accountMenuBtn.setAttribute('aria-expanded', 'false');
        }
    }

    function closeMobileNavDrawer() {
        if (primaryNavDrawer && mobileNavToggle) {
            primaryNavDrawer.classList.remove('is-open');
            mobileNavToggle.setAttribute('aria-expanded', 'false');
        }
    }

    if (accountMenuBtn && accountMenuDropdown) {
        accountMenuBtn.addEventListener('click', (evt) => {
            evt.stopPropagation();
            const isOpen = accountMenuDropdown.classList.toggle('is-open');
            accountMenuBtn.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
            if (isOpen) closeMobileNavDrawer();
        });
    }

    if (mobileNavToggle && primaryNavDrawer) {
        mobileNavToggle.addEventListener('click', (evt) => {
            evt.stopPropagation();
            const isOpen = primaryNavDrawer.classList.toggle('is-open');
            mobileNavToggle.setAttribute('aria-expanded', isOpen ? 'true' : 'false');
            if (isOpen) closeAccountDropdown();
        });
    }

    document.addEventListener('click', (evt) => {
        if (accountMenuWrap && !accountMenuWrap.contains(evt.target)) {
            closeAccountDropdown();
        }
        if (primaryNavDrawer && mobileNavToggle && !primaryNavDrawer.contains(evt.target) && !mobileNavToggle.contains(evt.target)) {
            closeMobileNavDrawer();
        }
    });

    document.addEventListener('keydown', (evt) => {
        if (evt.key === 'Escape') {
            closeAccountDropdown();
            closeMobileNavDrawer();
        }
    });

    const uploadForms = document.querySelectorAll('form[enctype="multipart/form-data"]');
    uploadForms.forEach(form => {
        form.addEventListener('submit', function() {
            const btn = this.querySelector('button[type="submit"]');
            if (btn) {
                btn.innerHTML = 'Processing... <span class="spinner"></span>';
                btn.disabled = true;
                
                setTimeout(() => {
                    this.submit();
                }, 50);
            }
        });
    });

    const fileInputs = document.querySelectorAll('input[type="file"]');
    function updateDropzoneLabel(input, files) {
        const label = input.nextElementSibling;
        const zone = input.closest('.upload-area');
        if (!label || !label.classList.contains('file-label')) return;

        if (files && files.length > 0) {
            const file = files[0];
            const sizeKb = file.size ? ` (${(file.size / 1024).toFixed(1)} KB)` : '';
            if (zone) zone.classList.add('has-file');
            let fileReadout = label.querySelector('.rb-dropzone-filename');
            if (!fileReadout) {
                fileReadout = document.createElement('div');
                fileReadout.className = 'rb-dropzone-filename';
                label.appendChild(fileReadout);
            }
            fileReadout.textContent = files.length > 1
                ? `${files.length} files selected`
                : `Selected: ${file.name}${sizeKb}`;
        } else {
            if (zone) zone.classList.remove('has-file');
        }
    }

    fileInputs.forEach(input => {
        input.addEventListener('change', function() {
            updateDropzoneLabel(this, this.files);
        });

        const zone = input.closest('.upload-area');
        if (zone) {
            ['dragenter', 'dragover'].forEach(evtName => {
                zone.addEventListener(evtName, (evt) => {
                    evt.preventDefault();
                    evt.stopPropagation();
                    zone.classList.add('is-dragover');
                });
            });
            ['dragleave', 'drop'].forEach(evtName => {
                zone.addEventListener(evtName, (evt) => {
                    evt.preventDefault();
                    evt.stopPropagation();
                    zone.classList.remove('is-dragover');
                });
            });
            zone.addEventListener('drop', (evt) => {
                const droppedFiles = evt.dataTransfer && evt.dataTransfer.files;
                if (droppedFiles && droppedFiles.length > 0) {
                    try {
                        input.files = droppedFiles;
                    } catch (_) {
                        // Fallback for restricted DataTransfer assignment
                    }
                    updateDropzoneLabel(input, droppedFiles);
                }
            });
        }
    });

    // Click-to-copy forensic hash buttons in history and report tables
    document.addEventListener('click', async (evt) => {
        const copyBtn = evt.target.closest('[data-copy-hash]');
        if (!copyBtn) return;
        const fullHash = copyBtn.getAttribute('data-copy-hash');
        if (!fullHash) return;

        try {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                await navigator.clipboard.writeText(fullHash);
            } else {
                const ta = document.createElement('textarea');
                ta.value = fullHash;
                ta.style.position = 'fixed';
                ta.style.opacity = '0';
                document.body.appendChild(ta);
                ta.select();
                document.execCommand('copy');
                document.body.removeChild(ta);
            }
            const labelEl = copyBtn.querySelector('.rb-hash-copy-label');
            const origText = labelEl ? labelEl.textContent : copyBtn.textContent;
            copyBtn.classList.add('is-copied');
            if (labelEl) labelEl.textContent = 'Copied';
            setTimeout(() => {
                copyBtn.classList.remove('is-copied');
                if (labelEl) labelEl.textContent = origText;
            }, 1800);
        } catch (err) {
            console.error('Copy failed:', err);
        }
    });
});

// Shared RumorBuster RAG Verification UI Utilities
window.RumorBusterVerify = (function() {
    function escapeHtml(str) {
        if (str === null || str === undefined) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function safeHttpUrl(rawUrl) {
        if (!rawUrl || typeof rawUrl !== 'string') return '#';
        try {
            const parsed = new URL(rawUrl.trim(), window.location.origin);
            if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
                return parsed.href;
            }
        } catch (_err) {
            return '#';
        }
        return '#';
    }

    function bindSampleClaimButtons(options) {
        const buttons = document.querySelectorAll('.rb-sample-btn');
        const textEl = document.getElementById(options.textId);
        const headlineEl = options.headlineId ? document.getElementById(options.headlineId) : null;
        const channelEl = options.channelId ? document.getElementById(options.channelId) : null;
        const counterEl = options.counterId ? document.getElementById(options.counterId) : null;
        if (!textEl) return;

        function updateCount() {
            if (!counterEl) return;
            const len = textEl.value.length;
            counterEl.textContent = `${len.toLocaleString()} / 3,000 characters`;
            counterEl.style.color = len > 3000 ? '#ef4444' : '';
        }

        textEl.addEventListener('input', updateCount);
        updateCount();

        buttons.forEach(btn => {
            btn.addEventListener('click', () => {
                const claim = btn.getAttribute('data-claim') || '';
                const headline = btn.getAttribute('data-headline') || '';
                textEl.value = claim;
                if (headlineEl) headlineEl.value = headline;
                if (channelEl) channelEl.value = '';
                updateCount();
                textEl.focus();
                textEl.style.borderColor = 'var(--accent)';
                setTimeout(() => { textEl.style.borderColor = ''; }, 700);
            });
        });
    }

    function createLoadingStepper(containerId) {
        const box = document.getElementById(containerId);
        let timers = [];

        function setStepState(stepIdx, state) {
            if (!box) return;
            const steps = box.querySelectorAll('.rb-step-item');
            steps.forEach((el, idx) => {
                const ind = el.querySelector('.rb-step-indicator');
                el.classList.remove('is-active', 'is-done');
                if (state === 'all-done' || idx < stepIdx) {
                    el.classList.add('is-done');
                    if (ind) ind.textContent = '✓';
                } else if (idx === stepIdx) {
                    el.classList.add('is-active');
                    if (ind) ind.textContent = '';
                } else {
                    if (ind) ind.textContent = String(idx + 1);
                }
            });
        }

        return {
            start() {
                timers.forEach(t => clearTimeout(t));
                timers = [];
                if (!box) return;
                box.style.display = 'block';
                setStepState(0, 'progress');
                timers.push(setTimeout(() => setStepState(1, 'progress'), 650));
                timers.push(setTimeout(() => setStepState(2, 'progress'), 1550));
            },
            finish() {
                timers.forEach(t => clearTimeout(t));
                timers = [];
                if (!box) return;
                setStepState(3, 'all-done');
                box.style.display = 'none';
            }
        };
    }

    function showInlineError(containerId, message) {
        const errBox = document.getElementById(containerId);
        if (!errBox) {
            alert(message);
            return;
        }
        errBox.innerHTML = `<div class="rb-inline-error" role="alert"><span>⚠️</span><span>${escapeHtml(message)}</span></div>`;
        errBox.style.display = 'block';
    }

    function clearInlineError(containerId) {
        const errBox = document.getElementById(containerId);
        if (!errBox) return;
        errBox.innerHTML = '';
        errBox.style.display = 'none';
    }

    function showToast(message) {
        let toast = document.getElementById('rb-copy-toast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'rb-copy-toast';
            toast.className = 'rb-toast';
            toast.setAttribute('role', 'status');
            toast.setAttribute('aria-live', 'polite');
            document.body.appendChild(toast);
        }
        toast.innerHTML = `<span style="color:#34d399;">✓</span><span>${escapeHtml(message)}</span>`;
        requestAnimationFrame(() => { toast.classList.add('is-visible'); });
        clearTimeout(toast._hideTimer);
        toast._hideTimer = setTimeout(() => {
            toast.classList.remove('is-visible');
        }, 2600);
    }

    function copyTextToClipboard(text) {
        if (navigator.clipboard && window.isSecureContext) {
            return navigator.clipboard.writeText(text).catch(() => fallbackCopy(text));
        }
        return fallbackCopy(text);
    }

    function fallbackCopy(text) {
        return new Promise((resolve, reject) => {
            try {
                const ta = document.createElement('textarea');
                ta.value = text;
                ta.setAttribute('readonly', '');
                ta.style.position = 'fixed';
                ta.style.left = '-9999px';
                document.body.appendChild(ta);
                ta.select();
                const ok = document.execCommand('copy');
                document.body.removeChild(ta);
                if (ok) resolve();
                else reject(new Error('Copy command failed'));
            } catch (e) {
                reject(e);
            }
        });
    }

    function buildCounterRumorMessage(data, rawList) {
        const verdict = data.verdict || data.verification_status || 'Unverified / Insufficient Evidence';
        const conf = Math.max(0, Math.min(100, Math.round(Number(data.confidence ?? data.confidence_score ?? 0))));
        const fullSummary = (data.summary || data.reasoning || '').trim();
        const firstSentenceMatch = fullSummary.match(/^[^.!?]+[.!?]/);
        const oneSentenceSummary = firstSentenceMatch ? firstSentenceMatch[0].trim() : fullSummary.slice(0, 180);

        // Pick top 2 verified source links (prioritizing Official / Fact-Check & Trusted News)
        const ranked = [...rawList].sort((a, b) => {
            const rankTier = t => (t === 'Official / Fact-Check' ? 3 : (t === 'Trusted News' ? 2 : 1));
            return rankTier(b.source_tier) - rankTier(a.source_tier);
        });
        const topTwo = [];
        for (const item of ranked) {
            const href = safeHttpUrl(item.url);
            if (href !== '#' && !topTwo.some(x => x.href === href)) {
                topTwo.push({ publisher: item.publisher || item.source || 'Source', href });
            }
            if (topTwo.length === 2) break;
        }

        const vLow = verdict.toLowerCase();
        const badge = (vLow.includes('fake') || vLow.includes('misleading') || vLow.includes('false'))
            ? '🛑 FACT-CHECK ALERT'
            : ((vLow.includes('real') || vLow.includes('verified') || vLow.includes('true')) ? '✅ VERIFIED INFO' : '⚠️ UNVERIFIED CLAIM');

        const ts = data.verified_at_ist || data.verified_at_utc || new Date().toISOString();
        const lines = [
            `${badge}: ${verdict} (${conf}% confidence)`,
            oneSentenceSummary,
        ];
        if (topTwo.length > 0) {
            lines.push('Sources:');
            topTwo.forEach((s, idx) => {
                lines.push(`${idx + 1}. ${s.publisher}: ${s.href}`);
            });
        }
        lines.push(`Checked: ${ts}`);
        lines.push('Verified via RumorBuster (https://rumer-buster.vercel.app/)');
        return lines.filter(Boolean).join('\n');
    }

    async function verifyFetchJson(url, options) {
        const controller = new AbortController();
        const timeoutId = setTimeout(() => controller.abort(), 20000);
        try {
            const resp = await fetch(url, { ...options, signal: controller.signal });
            const ctype = (resp.headers.get('content-type') || '').toLowerCase();
            let payload = null;
            if (ctype.includes('application/json')) {
                payload = await resp.json().catch(() => null);
            } else {
                const rawTxt = await resp.text();
                try {
                    payload = JSON.parse(rawTxt);
                } catch (_parseErr) {
                    return {
                        ok: false,
                        status: resp.status,
                        error: resp.status === 429
                            ? 'Rate limit reached. Please wait a few minutes before searching again.'
                            : (resp.status === 504 || resp.status === 502)
                                ? 'Live feed servers took too long to respond. Please retry or switch to Past 7 Days.'
                                : 'Live news service returned a temporary error. Please try again.'
                    };
                }
            }
            if (!resp.ok || !payload || payload.error) {
                return {
                    ok: false,
                    status: resp.status,
                    error: (payload && payload.error) || 'Live request could not be completed. Please try again.'
                };
            }
            return { ok: true, status: resp.status, data: payload };
        } catch (err) {
            if (err && err.name === 'AbortError') {
                return {
                    ok: false,
                    status: 408,
                    error: 'Slow network detected — request timed out. Please check your connection and retry.'
                };
            }
                return {
                    ok: false,
                    status: 408,
                    error: 'Slow network detected — verification timed out after 15 seconds. Please check your connection and retry.'
                };
            }
            return {
                ok: false,
                status: 0,
                error: 'Network connection error while contacting RumorBuster. Please check your internet connection and retry.'
            };
        } finally {
            clearTimeout(timeoutId);
        }
    }

    function tierBadgeClass(tier) {
        if (tier === 'Official / Fact-Check') return 'rb-tier-official';
        if (tier === 'Trusted News') return 'rb-tier-trusted';
        return 'rb-tier-general';
    }

    function stanceBadgeClass(stance) {
        if (stance === 'Supports') return 'rb-stance-supports';
        if (stance === 'Refutes') return 'rb-stance-refutes';
        return 'rb-stance-mentions';
    }

    function buildEvidenceCardsHtml(articles, stanceByUrl, activeFilter) {
        const filtered = articles.filter(art => {
            const tier = art.source_tier || 'General Web';
            const stance = art.stance || stanceByUrl[art.url] || 'Mentions';
            if (activeFilter === 'All') return true;
            if (activeFilter === 'Official / Fact-Check') return tier === 'Official / Fact-Check';
            if (activeFilter === 'Trusted News') return tier === 'Trusted News';
            if (activeFilter === 'Supports') return stance === 'Supports';
            if (activeFilter === 'Refutes') return stance === 'Refutes';
            return true;
        });

        if (!filtered.length) {
            return `<div style="padding:1.1rem; border:1px dashed var(--border-color); border-radius:8px; color:var(--text-secondary); font-size:0.88rem; text-align:center;">No sources match the "<strong>${escapeHtml(activeFilter)}</strong>" filter. Select <strong>All</strong> to view all retrieved links.</div>`;
        }

        return `
            <div class="rb-evidence-grid">
                ${filtered.map(art => {
                    const pub = art.publisher || art.source || 'Web Source';
                    const tier = art.source_tier || 'General Web';
                    const stance = art.stance || stanceByUrl[art.url] || 'Mentions';
                    const pubDate = art.published_date || art.published_time || 'Recent';
                    const snippet = art.snippet || art.summary || '';
                    const href = safeHttpUrl(art.url);
                    const hasValidLink = href !== '#';

                    return `
                        <article class="rb-evidence-card">
                            <div class="rb-card-badges">
                                <span class="rb-publisher-name">${escapeHtml(pub)}</span>
                                <div class="rb-badges-right">
                                    <span class="rb-tier-pill ${tierBadgeClass(tier)}">${escapeHtml(tier)}</span>
                                    <span class="rb-stance-pill ${stanceBadgeClass(stance)}">${escapeHtml(stance)}</span>
                                </div>
                            </div>
                            <h5 class="rb-evidence-title">${escapeHtml(art.title || pub)}</h5>
                            ${snippet ? `<p class="rb-evidence-snippet">${escapeHtml(snippet)}</p>` : ''}
                            <div class="rb-evidence-footer">
                                <span>${escapeHtml(pubDate)}</span>
                                ${hasValidLink
                                    ? `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" class="rb-open-source-btn">Open Source ↗</a>`
                                    : `<span style="color:var(--text-muted); font-size:0.76rem;">Unavailable Link</span>`
                                }
                            </div>
                        </article>
                    `;
                }).join('')}
            </div>
        `;
    }

    function renderVerificationResult(containerId, data) {
        const container = document.getElementById(containerId);
        if (!container) return;

        const verdict = data.verdict || data.verification_status || 'Unverified / Insufficient Evidence';
        const conf = Math.max(0, Math.min(100, Math.round(Number(data.confidence ?? data.confidence_score ?? 0))));
        const summary = data.summary || data.reasoning || 'Verification complete.';
        const rawList = Array.isArray(data.raw_articles) && data.raw_articles.length
            ? data.raw_articles
            : (Array.isArray(data.supporting_sources)
                ? data.supporting_sources.map(s => typeof s === 'string'
                    ? { title: s, url: s, publisher: 'Web Source', source_tier: 'General Web', stance: 'Mentions', published_date: '', snippet: '' }
                    : s)
                : []);
        const stances = Array.isArray(data.source_stances) ? data.source_stances : [];
        const stanceByUrl = {};
        stances.forEach(st => { if (st && st.url) stanceByUrl[st.url] = st.stance; });

        const isOffline = Boolean(data.offline_fallback) || data.mode === 'offline_fallback';
        const viralRisk = data.viral_risk || 'Low';
        const outOfContextDate = Boolean(data.out_of_context_date);
        const isCached = Boolean(data.cached);
        const atomicClaims = Array.isArray(data.atomic_claims) ? data.atomic_claims.slice(0, 3) : [];
        const channelStats = (data.channel_stats && typeof data.channel_stats === 'object') ? data.channel_stats : {};

        let verdictClass = 'is-unverified';
        let verdictIcon = '⚠️';
        let actionMsg = 'Caution — Unverified Claim. Wait for official confirmation before sharing.';
        let actionIcon = '⚠️';
        const vLow = verdict.toLowerCase();
        if (vLow.includes('fake') || vLow.includes('misleading') || vLow.includes('false')) {
            verdictClass = 'is-fake';
            verdictIcon = '✖';
            actionMsg = 'Rumor Alert — Do Not Forward. Contradicted by verified sources.';
            actionIcon = '🛑';
        } else if (vLow.includes('real') || vLow.includes('verified') || vLow.includes('true')) {
            verdictClass = 'is-real';
            verdictIcon = '✔';
            actionMsg = 'Corroborated by trusted sources.';
            actionIcon = '✅';
        }

        let modeLabel = 'Multi-Source Consensus';
        if (isOffline) modeLabel = 'Offline Fallback (TF-IDF ML)';
        else if (data.mode === 'rag_live') modeLabel = 'Gemini 2.5 Flash RAG';

        // Source consensus counts
        let supportCount = 0;
        let refuteCount = 0;
        let mentionCount = 0;
        let officialCount = 0;
        let trustedCount = 0;
        rawList.forEach(art => {
            const st = art.stance || stanceByUrl[art.url] || 'Mentions';
            const tier = art.source_tier || 'General Web';
            if (tier === 'Official / Fact-Check') officialCount++;
            if (tier === 'Trusted News') trustedCount++;
            if (st === 'Supports') supportCount++;
            else if (st === 'Refutes') refuteCount++;
            else mentionCount++;
        });

        const riskClass = viralRisk === 'High' ? 'rb-risk-high' : (viralRisk === 'Moderate' ? 'rb-risk-moderate' : 'rb-risk-low');
        let riskExplain = 'No urgency, forward-bait, or manipulation phrasing detected.';
        if (viralRisk === 'High') {
            riskExplain = 'Strong viral cues detected (urgency bait, sensational claims, or debunked/recycled rumor pattern). Separate from factual accuracy.';
        } else if (viralRisk === 'Moderate') {
            riskExplain = 'Contains mild sensational/breaking cues or disputed signals. Verify context before sharing.';
        }

        const channelOrder = ['Google News', 'Fact-Checkers', 'GDELT', 'PIB', 'Wikipedia'];
        const channelPillsHtml = channelOrder.map(chName => {
            const info = channelStats[chName] || { hits: 0, status: isOffline ? 'offline' : 'checked' };
            const hits = Number(info.hits || 0);
            const hasHits = hits > 0;
            const dot = hasHits ? '●' : (info.status === 'timeout' ? '⏱' : '○');
            return `<span class="rb-channel-pill ${hasHits ? 'has-hits' : ''}">${dot} ${escapeHtml(chName)} (${hits})</span>`;
        }).join('');

        let html = '';

        if (isOffline) {
            html += `
                <div class="rb-offline-banner" role="status">
                    <span>ℹ️</span>
                    <div>
                        <strong>Offline ML Fallback Used:</strong> Live news channels or Gemini RAG were unavailable for this request, so RumorBuster evaluated linguistic patterns locally via scikit-learn TF-IDF. Treat unverified claims cautiously until live corroboration is available.
                    </div>
                </div>
            `;
        }

        if (data.url_info && data.url_info.note) {
            html += `
                <div class="rb-offline-banner" role="status" style="border-color: rgba(56, 189, 248, 0.45); background-color: rgba(56, 189, 248, 0.1); color: var(--text-primary);">
                    <span>🔗</span>
                    <div>${escapeHtml(data.url_info.note)}</div>
                </div>
            `;
        }

        // 1. TOP VERDICT HERO CARD
        html += `
            <section class="rb-verdict-banner ${verdictClass}" aria-label="Verification Verdict">
                <div class="rb-verdict-top">
                    <div class="rb-verdict-label-wrap">
                        <span class="rb-verdict-pill"><span>${verdictIcon}</span> ${escapeHtml(verdict)}</span>
                        <span class="rb-mode-pill">${escapeHtml(modeLabel)}</span>
                        ${outOfContextDate ? `<span class="rb-recycled-badge">⏳ Recycled / Old News Detected</span>` : ''}
                        ${isCached ? `<span class="rb-mode-pill">⚡ Cached</span>` : ''}
                    </div>
                    <span class="rb-conf-metric">Confidence: ${conf}%</span>
                </div>

                <div class="rb-confidence-track" aria-label="Confidence Score ${conf}%">
                    <div class="rb-confidence-fill" style="width: 0%;" data-target-width="${conf}%"></div>
                </div>

                <div class="rb-action-banner" role="status">
                    <span>${actionIcon}</span>
                    <span>${escapeHtml(actionMsg)}</span>
                </div>

                <p class="rb-verdict-summary">${escapeHtml(summary)}</p>

                <div class="rb-hero-actions">
                    <button type="button" class="rb-copy-reply-btn" id="${escapeHtml(containerId)}-copy-reply-btn">
                        <span>📋</span> Copy Counter-Rumor Reply
                    </button>
                    <span style="font-size:0.78rem; color:var(--text-muted);">Ready to share on WhatsApp, X, or Telegram</span>
                </div>

                ${(data.whats_true || data.whats_false_or_missing) ? `
                    <div class="rb-split-summary">
                        <div class="rb-split-col is-verified-col">
                            <span class="rb-split-title">✔ What's Verified</span>
                            ${escapeHtml(data.whats_true || 'No verified supporting elements found.')}
                        </div>
                        <div class="rb-split-col is-false-col">
                            <span class="rb-split-title">✖ What's False / Missing</span>
                            ${escapeHtml(data.whats_false_or_missing || 'No contradictions flagged.')}
                        </div>
                    </div>
                ` : ''}

                ${atomicClaims.length > 0 ? `
                    <div class="rb-checklist-box">
                        <div class="rb-checklist-header">Claim-by-Claim Checklist</div>
                        <div class="rb-check-list">
                            ${atomicClaims.map(ac => {
                                const st = ac.status || 'Unverified';
                                const iconCls = st === 'Supported' ? 'is-supported' : (st === 'Refuted' ? 'is-refuted' : 'is-unverified');
                                const iconChar = st === 'Supported' ? '✓' : (st === 'Refuted' ? '✕' : '?');
                                const pillCls = st === 'Supported' ? 'rb-stance-supports' : (st === 'Refuted' ? 'rb-stance-refutes' : 'rb-stance-mentions');
                                return `
                                    <div class="rb-check-row">
                                        <div class="rb-check-left">
                                            <span class="rb-check-icon ${iconCls}">${iconChar}</span>
                                            <span>${escapeHtml(ac.claim)}</span>
                                        </div>
                                        <span class="rb-stance-pill ${pillCls}">${escapeHtml(st)}</span>
                                    </div>
                                `;
                            }).join('')}
                        </div>
                    </div>
                ` : ''}
            </section>
        `;

        // 2. MIDDLE 3-CARD SIGNAL STRIP
        html += `
            <section class="rb-signal-strip" aria-label="Verification Signal Summary">
                <div class="rb-signal-card">
                    <span class="rb-signal-label">Source Consensus</span>
                    <div class="rb-signal-value">${supportCount} Support · ${refuteCount} Refute · ${mentionCount} Mention</div>
                    <div class="rb-signal-sub">Across ${rawList.length} deduplicated evidence item${rawList.length === 1 ? '' : 's'} retrieved for this check.</div>
                </div>
                <div class="rb-signal-card">
                    <span class="rb-signal-label">Live Channels Checked</span>
                    <div class="rb-channel-pills">${channelPillsHtml}</div>
                </div>
                <div class="rb-signal-card">
                    <span class="rb-signal-label">Viral Rumor Risk</span>
                    <span class="rb-risk-badge ${riskClass}">${escapeHtml(viralRisk)} Risk</span>
                    <div class="rb-signal-sub">${escapeHtml(riskExplain)}</div>
                </div>
            </section>
        `;

        if (data.source_verification && data.source_verification.provided) {
            const sv = data.source_verification;
            html += `
                <div style="margin-bottom: 1.25rem; padding: 0.9rem 1.1rem; border-radius: 10px; border: 1px solid var(--border-color); background: var(--bg-color); font-size: 0.88rem;">
                    <strong>📡 Submitted Source Check:</strong> ${escapeHtml(sv.channel_name)} —
                    <span style="font-weight:700;">${escapeHtml(sv.status)}</span> (${escapeHtml(sv.trust_score)}/100)
                </div>
            `;
        }

        // 3. BOTTOM FILTERABLE EVIDENCE GRID
        if (rawList.length > 0) {
            const filterOptions = [
                { key: 'All', label: `All (${rawList.length})` },
                { key: 'Official / Fact-Check', label: `Official / Fact-Check (${officialCount})` },
                { key: 'Trusted News', label: `Trusted News (${trustedCount})` },
                { key: 'Supports', label: `Supports (${supportCount})` },
                { key: 'Refutes', label: `Refutes (${refuteCount})` },
            ];

            html += `
                <section aria-label="Evidence Sources">
                    <div class="rb-evidence-header">
                        <h4>📰 Verified Evidence &amp; Sources (${rawList.length})</h4>
                    </div>
                    <div class="rb-filter-bar" role="tablist" aria-label="Filter evidence sources">
                        ${filterOptions.map((f, idx) => `
                            <button type="button" class="rb-filter-pill ${idx === 0 ? 'is-active' : ''}" data-filter="${escapeHtml(f.key)}">
                                ${escapeHtml(f.label)}
                            </button>
                        `).join('')}
                    </div>
                    <div id="${escapeHtml(containerId)}-evidence-list">
                        ${buildEvidenceCardsHtml(rawList, stanceByUrl, 'All')}
                    </div>
                </section>
            `;
        }

        // 4. COLLAPSIBLE "HOW RUMORBUSTER VERIFIED THIS" TRANSPARENCY DRAWER
        const engineLabel = isOffline
            ? 'Offline TF-IDF Fallback (scikit-learn)'
            : (data.mode === 'rag_live' ? 'Gemini 2.5 Flash RAG' : 'Live Multi-Source Consensus');
        const cacheLabel = isCached ? 'Cached (within 10-min TTL)' : 'Live Multi-Channel Fetch';
        const extractedKeywords = data.extracted_query || 'N/A (Direct / Fallback)';
        const drawerRows = channelOrder.map(chName => {
            const info = channelStats[chName] || { hits: 0, latency_ms: 0, status: isOffline ? 'offline' : 'checked' };
            const hits = Number(info.hits || 0);
            const latency = Number(info.latency_ms || 0);
            const statusText = info.status || (hits > 0 ? 'ok' : 'checked');
            return `
                <tr>
                    <td><strong>${escapeHtml(chName)}</strong></td>
                    <td>${escapeHtml(statusText)}</td>
                    <td>${latency > 0 ? `${latency} ms` : (isOffline ? 'N/A' : '< 100 ms')}</td>
                    <td>${hits}</td>
                </tr>
            `;
        }).join('');

        html += `
            <details class="rb-how-drawer">
                <summary>🔎 How RumorBuster Verified This</summary>
                <div class="rb-how-body">
                    <div class="rb-how-meta-grid">
                        <div class="rb-how-meta-item">
                            <span class="rb-how-meta-label">Extracted Search Keywords</span>
                            <strong>${escapeHtml(extractedKeywords)}</strong>
                        </div>
                        <div class="rb-how-meta-item">
                            <span class="rb-how-meta-label">Result Freshness</span>
                            <strong>${escapeHtml(cacheLabel)}</strong>
                        </div>
                        <div class="rb-how-meta-item">
                            <span class="rb-how-meta-label">Verification Engine</span>
                            <strong>${escapeHtml(engineLabel)}</strong>
                        </div>
                    </div>
                    <div class="table-container">
                        <table class="rb-how-table">
                            <thead>
                                <tr>
                                    <th>Channel Queried</th>
                                    <th>Status</th>
                                    <th>Latency (ms)</th>
                                    <th>Hits</th>
                                </tr>
                            </thead>
                            <tbody>${drawerRows}</tbody>
                        </table>
                    </div>
                </div>
            </details>
        `;

        // 5. FORENSIC CHAIN-OF-CUSTODY FOOTER & REPORT EXPORT
        const reportHref = safeHttpUrl(data.report_url || (data.record_id ? `/report/${data.record_id}` : '#'));
        const tsIst = data.verified_at_ist || '';
        const tsUtc = data.verified_at_utc || new Date().toISOString();
        const sha256 = data.claim_sha256 || 'Not Computed';
        html += `
            <footer class="rb-custody-footer" aria-label="Forensic Chain of Custody">
                <div class="rb-custody-grid">
                    <div>
                        <span class="rb-how-meta-label">Verification Timestamp</span>
                        <strong>${escapeHtml(tsIst ? `${tsIst}  |  ${tsUtc}` : tsUtc)}</strong>
                    </div>
                    <div>
                        <span class="rb-how-meta-label">Analyzed Claim SHA-256 Hash</span>
                        <code class="rb-custody-hash">${escapeHtml(sha256)}</code>
                    </div>
                </div>
                <div class="rb-custody-actions">
                    <button type="button" class="btn btn-secondary" id="${escapeHtml(containerId)}-print-btn">
                        🖨️ Print / Save Forensic Report
                    </button>
                    <a href="${escapeHtml(reportHref)}" class="btn btn-secondary">
                        📄 Open Full Case Report ↗
                    </a>
                </div>
            </footer>
        `;

        container.innerHTML = html;
        container.style.display = 'block';

        // Wire One-Click Copy Counter-Rumor Reply button
        const copyBtn = document.getElementById(`${containerId}-copy-reply-btn`);
        if (copyBtn) {
            copyBtn.addEventListener('click', () => {
                const replyMsg = buildCounterRumorMessage(data, rawList);
                copyTextToClipboard(replyMsg)
                    .then(() => {
                        showToast('Copied! Counter-rumor reply is ready to paste.');
                        const orig = copyBtn.innerHTML;
                        copyBtn.innerHTML = '<span>✓</span> Copied!';
                        setTimeout(() => { copyBtn.innerHTML = orig; }, 2000);
                    })
                    .catch(() => {
                        showToast('Unable to access clipboard automatically.');
                    });
            });
        }

        // Wire Print / Save Forensic Report button
        const printBtn = document.getElementById(`${containerId}-print-btn`);
        if (printBtn) {
            printBtn.addEventListener('click', () => { window.print(); });
        }

        // Attach interactive filter pills (XSS-safe local re-render)
        const filterButtons = container.querySelectorAll('.rb-filter-pill');
        const evidenceHost = document.getElementById(`${containerId}-evidence-list`);
        filterButtons.forEach(btn => {
            btn.addEventListener('click', () => {
                filterButtons.forEach(b => b.classList.remove('is-active'));
                btn.classList.add('is-active');
                const selectedFilter = btn.getAttribute('data-filter') || 'All';
                if (evidenceHost) {
                    evidenceHost.innerHTML = buildEvidenceCardsHtml(rawList, stanceByUrl, selectedFilter);
                }
            });
        });

        // Trigger smooth confidence progress meter fill
        requestAnimationFrame(() => {
            const fill = container.querySelector('.rb-confidence-fill');
            if (fill) {
                fill.style.width = fill.getAttribute('data-target-width') || '0%';
            }
        });
    }

    return {
        bindSampleClaimButtons,
        createLoadingStepper,
        showInlineError,
        clearInlineError,
        verifyFetchJson,
        renderVerificationResult
    };
})();
