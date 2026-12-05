document.addEventListener('DOMContentLoaded', () => {
    // Theme Toggle Handler
    const themeToggleBtn = document.getElementById('themeToggleBtn');
    const themeToggleIcon = document.getElementById('themeToggleIcon');

    function updateThemeUI(theme) {
        if (themeToggleIcon) {
            themeToggleIcon.textContent = theme === 'dark' ? '☀️' : '🌙';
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
    fileInputs.forEach(input => {
        input.addEventListener('change', function() {
            const label = this.nextElementSibling;
            if (label && label.classList.contains('file-label')) {
                if (this.files && this.files.length > 1) {
                    label.innerHTML = (this.getAttribute('data-multiple-caption') || '').replace('{count}', this.files.length);
                } else if (this.files && this.files[0]) {
                    label.innerHTML = this.files[0].name;
                }
            }
        });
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

    function bindSampleClaimButtons(options) {
        const buttons = document.querySelectorAll('.rb-sample-btn');
        const textEl = document.getElementById(options.textId);
        const headlineEl = options.headlineId ? document.getElementById(options.headlineId) : null;
        const channelEl = options.channelId ? document.getElementById(options.channelId) : null;
        if (!textEl || !buttons.length) return;

        buttons.forEach(btn => {
            btn.addEventListener('click', () => {
                const claim = btn.getAttribute('data-claim') || '';
                const headline = btn.getAttribute('data-headline') || '';
                textEl.value = claim;
                if (headlineEl) headlineEl.value = headline;
                if (channelEl) channelEl.value = '';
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

    function renderVerificationResult(containerId, data) {
        const container = document.getElementById(containerId);
        if (!container) return;

        const verdict = data.verdict || data.verification_status || 'Unverified / Insufficient Evidence';
        const conf = Math.max(0, Math.min(100, Math.round(Number(data.confidence ?? data.confidence_score ?? 0))));
        const summary = data.summary || data.reasoning || 'Verification complete.';
        const articles = Array.isArray(data.raw_articles) && data.raw_articles.length
            ? data.raw_articles
            : (Array.isArray(data.supporting_sources) ? data.supporting_sources.map(s => typeof s === 'string' ? { title: s, url: s, publisher: 'Web Source', source_tier: 'General Web', stance: 'Mentions', published_date: '', snippet: '' } : s) : []);
        const stances = Array.isArray(data.source_stances) ? data.source_stances : [];
        const stanceByUrl = {};
        stances.forEach(st => { if (st && st.url) stanceByUrl[st.url] = st.stance; });

        const isOffline = Boolean(data.offline_fallback) || data.mode === 'offline_fallback';
        const channelsChecked = Number(data.channels_checked || 9);

        let verdictClass = 'is-unverified';
        let verdictIcon = '⚠️';
        const vLow = verdict.toLowerCase();
        if (vLow.includes('fake') || vLow.includes('misleading') || vLow.includes('false')) {
            verdictClass = 'is-fake';
            verdictIcon = '✖';
        } else if (vLow.includes('real') || vLow.includes('verified') || vLow.includes('true')) {
            verdictClass = 'is-real';
            verdictIcon = '✔';
        }

        let modeLabel = 'Multi-Source Live Consensus';
        if (isOffline) modeLabel = 'Offline Fallback (TF-IDF ML)';
        else if (data.mode === 'rag_live') modeLabel = 'Gemini 2.5 Flash RAG';

        const viralRisk = data.viral_risk || '';
        const outOfContextDate = Boolean(data.out_of_context_date);
        const isCached = Boolean(data.cached);
        const atomicClaims = Array.isArray(data.atomic_claims) ? data.atomic_claims : [];

        // Compute consensus counts
        let supportCount = 0;
        let refuteCount = 0;
        let mentionCount = 0;
        let trustedSupportCount = 0;
        articles.forEach(art => {
            const st = art.stance || stanceByUrl[art.url] || 'Mentions';
            if (st === 'Supports') {
                supportCount++;
                if (art.source_tier === 'Official / Fact-Check' || art.source_tier === 'Trusted News') {
                    trustedSupportCount++;
                }
            } else if (st === 'Refutes') {
                refuteCount++;
            } else {
                mentionCount++;
            }
        });

        const consensusParts = [];
        if (trustedSupportCount > 0) {
            consensusParts.push(`<span style="color:#10b981;">✔ ${trustedSupportCount} Trusted Source${trustedSupportCount > 1 ? 's' : ''} Support</span>`);
        } else if (supportCount > 0) {
            consensusParts.push(`<span style="color:#10b981;">✔ ${supportCount} Source${supportCount > 1 ? 's' : ''} Support</span>`);
        }
        if (refuteCount > 0) {
            consensusParts.push(`<span style="color:#ef4444;">✖ ${refuteCount} Source${refuteCount > 1 ? 's' : ''} Refute</span>`);
        }
        if (mentionCount > 0) {
            consensusParts.push(`<span>• ${mentionCount} General Mention${mentionCount > 1 ? 's' : ''}</span>`);
        }
        if (!articles.length) {
            consensusParts.push(`<span>0 Matching Live Sources Found</span>`);
        }
        consensusParts.push(`<span>🔍 ${channelsChecked} Channels Checked</span>`);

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

        if (outOfContextDate) {
            html += `
                <div class="rb-offline-banner" role="alert" style="border-color: rgba(239, 68, 68, 0.45); background-color: rgba(239, 68, 68, 0.1); color: #dc2626;">
                    <span>⏳</span>
                    <div>
                        <strong>Recycled / Out-of-Context Date Alert:</strong> This claim frames older archived events as breaking today. Compare article publication timestamps carefully.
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

        const riskBadgeColor = viralRisk === 'High' ? '#ef4444' : (viralRisk === 'Moderate' ? '#f59e0b' : '#10b981');

        html += `
            <div class="rb-verdict-banner ${verdictClass}">
                <div class="rb-verdict-top">
                    <div class="rb-verdict-label-wrap">
                        <span class="rb-verdict-pill"><span>${verdictIcon}</span> ${escapeHtml(verdict)}</span>
                        <span class="rb-mode-pill">${escapeHtml(modeLabel)}</span>
                        ${viralRisk ? `<span class="rb-mode-pill" style="color:${riskBadgeColor}; border-color:${riskBadgeColor}40;">Viral Risk: ${escapeHtml(viralRisk)}</span>` : ''}
                        ${isCached ? `<span class="rb-mode-pill">⚡ Cached</span>` : ''}
                    </div>
                    <span class="rb-conf-metric">Confidence: ${conf}%</span>
                </div>
                <div class="rb-confidence-track" aria-label="Confidence Score ${conf}%">
                    <div class="rb-confidence-fill" style="width: 0%;" data-target-width="${conf}%"></div>
                </div>
                <p class="rb-verdict-summary">${escapeHtml(summary)}</p>
            </div>

            <div class="rb-consensus-bar">
                ${consensusParts.join(' &nbsp;·&nbsp; ')}
            </div>
        `;

        if (data.whats_true || data.whats_false_or_missing) {
            html += `
                <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(250px, 1fr)); gap: 0.75rem; margin-bottom: 1.25rem;">
                    ${data.whats_true ? `<div style="padding:0.85rem 1rem; border-radius:8px; border:1px solid rgba(16,185,129,0.35); background:rgba(16,185,129,0.06); font-size:0.86rem;"><strong style="color:#059669; display:block; margin-bottom:0.25rem;">✔ What's True / Verified</strong>${escapeHtml(data.whats_true)}</div>` : ''}
                    ${data.whats_false_or_missing ? `<div style="padding:0.85rem 1rem; border-radius:8px; border:1px solid rgba(239,68,68,0.35); background:rgba(239,68,68,0.06); font-size:0.86rem;"><strong style="color:#dc2626; display:block; margin-bottom:0.25rem;">✖ What's False / Missing</strong>${escapeHtml(data.whats_false_or_missing)}</div>` : ''}
                </div>
            `;
        }

        if (atomicClaims.length > 0) {
            html += `
                <div style="margin-bottom: 1.25rem; padding: 0.9rem 1.1rem; border-radius: 10px; border: 1px solid var(--border-color); background: var(--bg-color);">
                    <div style="font-size:0.82rem; font-weight:700; text-transform:uppercase; color:var(--text-muted); margin-bottom:0.55rem;">🔍 Claim Breakdown</div>
                    <div style="display:flex; flex-direction:column; gap:0.45rem;">
                        ${atomicClaims.map(ac => {
                            const st = ac.status || 'Unverified';
                            const cls = st === 'Supported' ? 'rb-stance-supports' : (st === 'Refuted' ? 'rb-stance-refutes' : 'rb-stance-mentions');
                            return `<div style="display:flex; justify-content:space-between; align-items:center; gap:0.75rem; font-size:0.86rem;"><span>${escapeHtml(ac.claim)}</span><span class="rb-stance-pill ${cls}">${escapeHtml(st)}</span></div>`;
                        }).join('')}
                    </div>
                </div>
            `;
        }

        if (data.source_verification && data.source_verification.provided) {
            const sv = data.source_verification;
            html += `
                <div style="margin-bottom: 1.25rem; padding: 0.9rem 1.1rem; border-radius: 10px; border: 1px solid var(--border-color); background: var(--bg-color); font-size: 0.88rem;">
                    <strong>📡 Submitted Source Check:</strong> ${escapeHtml(sv.channel_name)} —
                    <span style="font-weight:700;">${escapeHtml(sv.status)}</span> (${escapeHtml(sv.trust_score)}/100)
                </div>
            `;
        }

        if (articles.length > 0) {
            html += `
                <div class="rb-evidence-header">
                    <h4>📰 Retrieved Evidence Sources (${articles.length})</h4>
                </div>
                <div class="rb-evidence-grid">
            `;
            articles.forEach(art => {
                const pub = art.publisher || art.source || 'Web Source';
                const tier = art.source_tier || 'General Web';
                const stance = art.stance || stanceByUrl[art.url] || 'Mentions';
                const pubDate = art.published_date || art.published_time || 'Recent';
                const snippet = art.snippet || art.summary || '';
                const url = art.url || '#';

                html += `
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
                            <a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer" class="rb-read-link">
                                Read Source ↗
                            </a>
                        </div>
                    </article>
                `;
            });
            html += `</div>`;
        }

        const reportHref = data.report_url || (data.record_id ? `/report/${data.record_id}` : '#');
        html += `
            <div class="rb-result-actions">
                <a href="${escapeHtml(reportHref)}" class="btn btn-secondary">📄 View Full Forensic Report ↗</a>
            </div>
        `;

        container.innerHTML = html;
        container.style.display = 'block';

        // Trigger smooth progress bar width transition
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
        renderVerificationResult
    };
})();
