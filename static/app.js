// --- State ---
let currentFilter = 'all';
let pollInterval = null;
const _processingClips = new Set();

// --- Tab Navigation ---
document.querySelectorAll('.tab').forEach(tab => {
    tab.addEventListener('click', () => {
        document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
        document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
        tab.classList.add('active');
        document.getElementById('tab-' + tab.dataset.tab).classList.add('active');

        if (tab.dataset.tab === 'channels') loadChannels();
        if (tab.dataset.tab === 'queue') loadQueue();
        if (tab.dataset.tab === 'clips') loadClips();
        if (tab.dataset.tab === 'ai-queue') loadAiStatus();
        if (tab.dataset.tab === 'settings') loadSettings();
    });
});

// --- Toast ---
function toast(msg, type = 'info') {
    const el = document.getElementById('toast');
    el.textContent = msg;
    el.className = 'toast ' + type + ' show';
    setTimeout(() => el.classList.remove('show'), 3500);
}

// --- API helpers ---
async function api(path, opts = {}) {
    const res = await fetch(path, {
        headers: { 'Content-Type': 'application/json' },
        ...opts,
        body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Request failed');
    return data;
}

// --- Channels ---
function showAddChannel() {
    document.getElementById('add-channel-form').style.display = 'block';
    document.getElementById('channel-url').focus();
}

function hideAddChannel() {
    document.getElementById('add-channel-form').style.display = 'none';
    document.getElementById('channel-url').value = '';
}

async function addChannel() {
    const url = document.getElementById('channel-url').value.trim();
    if (!url) return;

    try {
        const result = await api('/api/channels', { method: 'POST', body: { url } });
        toast(`Added channel: ${result.name}`, 'success');
        hideAddChannel();
        loadChannels();
    } catch (e) {
        toast(e.message, 'error');
    }
}

// Enter key support for channel input
document.getElementById('channel-url').addEventListener('keydown', e => {
    if (e.key === 'Enter') addChannel();
});

function _channelScanTooltip(ch) {
    const parts = [];
    if (ch.download_backlog) {
        parts.push('Downloads entire channel');
    } else if (ch.auto_download_new) {
        parts.push('New uploads only');
    } else {
        parts.push('Scan for videos');
    }
    if (ch.auto_clip) parts.push('AI clipping');
    if (ch.hey_claude) parts.push('Hey Claude');
    if (ch.include_streams) parts.push('+ streams');
    return parts.join(' | ');
}

async function loadChannels() {
    const list = document.getElementById('channels-list');
    try {
        const channels = await api('/api/channels');
        if (channels.length === 0) {
            list.innerHTML = '<div class="empty-state">No channels added yet. Click "+ Add Channel" to get started.</div>';
            return;
        }

        list.innerHTML = channels.map(ch => `
            <div class="channel-card" data-id="${ch.id}">
                ${ch.thumbnail
                    ? `<img src="${ch.thumbnail}" class="channel-thumb" alt="">`
                    : `<div class="channel-thumb"></div>`
                }
                <div class="channel-info">
                    <div class="channel-name">${esc(ch.name || ch.url)}</div>
                    <div class="channel-meta">
                        ${ch.video_count ? ch.video_count + ' videos' : ''}
                        ${ch.last_checked ? ' &middot; Checked ' + timeAgo(ch.last_checked) : ''}
                    </div>
                    <div class="channel-controls" data-channel-form="${ch.id}">
                        <label title="Automatically download new uploads from this channel">
                            <input type="checkbox" ${ch.auto_download_new ? 'checked' : ''} data-ch="auto_download_new">
                            Auto-download new
                        </label>
                        <label title="Downloads every video currently on this channel. Does NOT auto-download new uploads — check 'Auto-download new' for that.">
                            <input type="checkbox" ${ch.download_backlog ? 'checked' : ''} data-ch="download_backlog">
                            Download all current videos
                        </label>
                        <span class="hint" data-ch-backlog-note style="${ch.download_backlog && !ch.auto_download_new ? '' : 'display:none'}; color: var(--warning)">New uploads won't be downloaded — enable Auto-download new</span>
                        <label title="Also check the channel's /streams tab for livestream recordings">
                            <input type="checkbox" ${ch.include_streams ? 'checked' : ''} data-ch="include_streams">
                            Include streams
                        </label>
                        <div class="channel-quality">
                            <span>Quality:</span>
                            <select data-ch="quality">
                                <option value="" ${!ch.quality ? 'selected' : ''}>Default</option>
                                <option value="best" ${ch.quality === 'best' ? 'selected' : ''}>Best</option>
                                <option value="1080p" ${ch.quality === '1080p' ? 'selected' : ''}>1080p</option>
                                <option value="720p" ${ch.quality === '720p' ? 'selected' : ''}>720p</option>
                                <option value="480p" ${ch.quality === '480p' ? 'selected' : ''}>480p</option>
                                <option value="audio" ${ch.quality === 'audio' ? 'selected' : ''}>Audio</option>
                            </select>
                        </div>
                        <div class="channel-quality">
                            <span>Scan every:</span>
                            <select data-ch="check_interval_hours">
                                <option value="0" ${!ch.check_interval_hours ? 'selected' : ''}>Use global</option>
                                <option value="1" ${ch.check_interval_hours === 1 ? 'selected' : ''}>1 hour</option>
                                <option value="3" ${ch.check_interval_hours === 3 ? 'selected' : ''}>3 hours</option>
                                <option value="6" ${ch.check_interval_hours === 6 ? 'selected' : ''}>6 hours</option>
                                <option value="12" ${ch.check_interval_hours === 12 ? 'selected' : ''}>12 hours</option>
                                <option value="24" ${ch.check_interval_hours === 24 ? 'selected' : ''}>Daily</option>
                                <option value="48" ${ch.check_interval_hours === 48 ? 'selected' : ''}>Every 2 days</option>
                                <option value="168" ${ch.check_interval_hours === 168 ? 'selected' : ''}>Weekly</option>
                            </select>
                        </div>
                        <div class="channel-quality">
                            <span>Auto-delete:</span>
                            <select data-ch="auto_delete_days">
                                <option value="0" ${!ch.auto_delete_days ? 'selected' : ''}>Never</option>
                                <option value="7" ${ch.auto_delete_days === 7 ? 'selected' : ''}>7 days</option>
                                <option value="14" ${ch.auto_delete_days === 14 ? 'selected' : ''}>14 days</option>
                                <option value="30" ${ch.auto_delete_days === 30 ? 'selected' : ''}>30 days</option>
                                <option value="60" ${ch.auto_delete_days === 60 ? 'selected' : ''}>60 days</option>
                                <option value="90" ${ch.auto_delete_days === 90 ? 'selected' : ''}>90 days</option>
                                <option value="180" ${ch.auto_delete_days === 180 ? 'selected' : ''}>180 days</option>
                                <option value="365" ${ch.auto_delete_days === 365 ? 'selected' : ''}>1 year</option>
                            </select>
                            <span class="hint" title="Deletes downloaded video files only. Clips are never auto-deleted.">videos only</span>
                        </div>
                        <div class="channel-quality">
                            <span>Auto-tag:</span>
                            <input type="text" class="tag-input-channel" value="${esc(ch.auto_tags || '')}"
                                placeholder="e.g. HIGHLIGHT" data-ch="auto_tags"
                                title="Comma-separated tags applied to all new downloads from this channel">
                        </div>
                        ${window._aiClippingEnabled ? `
                        <label>
                            <input type="checkbox" ${ch.auto_clip ? 'checked' : ''} data-ch="auto_clip">
                            AI Clip
                        </label>
                        <div class="channel-quality" data-ch-clip-opt style="${ch.auto_clip ? '' : 'display:none'}">
                            <span>Clips:</span>
                            <input type="number" min="1" max="10" value="${ch.clip_count || 3}" class="input-xs" data-ch="clip_count">
                        </div>
                        <div class="channel-quality" data-ch-clip-opt style="${ch.auto_clip ? '' : 'display:none'}">
                            <span>Min sec:</span>
                            <input type="number" min="1" max="300" value="${ch.clip_min_sec || 15}" class="input-xs" data-ch="clip_min_sec">
                        </div>
                        <div class="channel-quality" data-ch-clip-opt style="${ch.auto_clip ? '' : 'display:none'}">
                            <span>Max sec:</span>
                            <input type="number" min="1" max="300" value="${ch.clip_max_sec || 60}" class="input-xs" data-ch="clip_max_sec">
                        </div>
                        <div class="channel-quality" data-ch-clip-opt style="width:100%;margin-top:6px;${ch.auto_clip ? '' : 'display:none'}">
                            <span>Instructions:</span>
                            <input type="text" class="tag-input-channel" style="flex:1;width:auto" value="${esc(ch.clip_instructions || '')}"
                                placeholder="e.g. Focus on funny arguments" data-ch="clip_instructions">
                        </div>
                        <label data-ch-clip-opt style="${ch.auto_clip ? 'display:flex' : 'display:none'};align-items:center;gap:6px;cursor:pointer;width:100%;margin-top:6px">
                            <input type="checkbox" ${ch.hey_claude ? 'checked' : ''} data-ch="hey_claude">
                            Hey Claude mode
                            <span class="hint">Listens for "Hey Claude" commands spoken in videos</span>
                        </label>
                        ` : ''}
                    </div>
                </div>
                <div class="channel-actions">
                    <button class="btn btn-sm" onclick="saveChannel(${ch.id})" title="Save settings without scanning">Save</button>
                    <button class="btn btn-sm" onclick="saveAndScanChannel(${ch.id})" title="${_channelScanTooltip(ch)}">Save &amp; Scan</button>
                    <button class="btn btn-sm btn-danger" onclick="removeChannel(${ch.id})" title="Remove channel">Remove</button>
                </div>
            </div>
        `).join('');

        // Toggle AI Clip options locally (no save)
        list.querySelectorAll('[data-ch="auto_clip"]').forEach(cb => {
            cb.addEventListener('change', () => {
                const form = cb.closest('[data-channel-form]');
                if (!form) return;
                form.querySelectorAll('[data-ch-clip-opt]').forEach(el => {
                    el.style.display = cb.checked ? (el.tagName === 'LABEL' ? 'flex' : '') : 'none';
                });
            });
        });

        // Toggle Latest row and backlog note based on checkbox state
        list.querySelectorAll('[data-ch="auto_download_new"], [data-ch="download_backlog"]').forEach(cb => {
            cb.addEventListener('change', () => {
                const form = cb.closest('[data-channel-form]');
                if (!form) return;
                const autoNew = form.querySelector('[data-ch="auto_download_new"]')?.checked;
                const backlog = form.querySelector('[data-ch="download_backlog"]')?.checked;
                const backlogNote = form.querySelector('[data-ch-backlog-note]');
                if (backlogNote) backlogNote.style.display = (backlog && !autoNew) ? '' : 'none';
            });
        });
    } catch (e) {
        list.innerHTML = `<div class="empty-state">Error loading channels: ${esc(e.message)}</div>`;
    }
}

function _collectChannelForm(id) {
    const form = document.querySelector(`[data-channel-form="${id}"]`);
    if (!form) return {};
    const data = {};
    form.querySelectorAll('[data-ch]').forEach(el => {
        const key = el.dataset.ch;
        if (el.type === 'checkbox') {
            data[key] = el.checked;
        } else {
            data[key] = el.value;
        }
    });
    return data;
}

async function saveChannel(id) {
    const data = _collectChannelForm(id);
    try {
        await api(`/api/channels/${id}`, { method: 'PUT', body: data });
        toast('Channel settings saved', 'success');
        loadChannels();
    } catch (e) {
        toast(e.message, 'error');
    }
}

async function saveAndScanChannel(id) {
    const data = _collectChannelForm(id);
    try {
        await api(`/api/channels/${id}`, { method: 'PUT', body: data });
        toast('Settings saved. Scanning...', 'info');
        const result = await api(`/api/channels/${id}/check`, { method: 'POST' });

        toast(`Found ${result.videos_found} videos, ${result.queued} new queued`, 'success');
        loadChannels();
    } catch (e) {
        toast(e.message, 'error');
        loadChannels();
    }
}

async function removeChannel(id) {
    if (!confirm('Remove this channel? Downloads will not be deleted.')) return;
    try {
        await api(`/api/channels/${id}`, { method: 'DELETE' });
        toast('Channel removed', 'success');
        loadChannels();
    } catch (e) {
        toast(e.message, 'error');
    }
}

// --- Manual Download ---
async function startDownload() {
    const url = document.getElementById('download-url').value.trim();
    const quality = document.getElementById('download-quality').value;
    const priority = document.getElementById('download-priority').checked;
    const tagsRaw = document.getElementById('download-tags').value.trim();
    const tags = tagsRaw ? tagsRaw.split(',').map(t => t.trim()).filter(t => t) : [];

    // Add AI clip tag if checked
    const aiClipEl = document.getElementById('download-ai-clip');
    if (aiClipEl && aiClipEl.checked) {
        const cc = document.getElementById('download-clip-count').value || 3;
        const cmin = document.getElementById('download-clip-min').value || 15;
        const cmax = document.getElementById('download-clip-max').value || 60;
        tags.unshift(`CLIP-${cc}-${cmin}-${cmax}`);
    }

    const clipInstructions = document.getElementById('download-clip-instructions')?.value?.trim() || '';
    const heyClaude = document.getElementById('download-hey-claude')?.checked || false;

    if (!url) {
        toast('Enter a YouTube URL', 'error');
        return;
    }

    try {
        const result = await api('/api/download', { method: 'POST', body: { url, quality, priority, tags, clip_instructions: clipInstructions, hey_claude: heyClaude } });
        toast(`Queued: ${result.title}${result.errors && result.errors.length ? ` (${result.errors.length} failed)` : ''}`, 'success');
        document.getElementById('download-url').value = '';
        document.getElementById('download-tags').value = '';
        if (document.getElementById('download-clip-instructions')) document.getElementById('download-clip-instructions').value = '';
        document.querySelector('[data-tab="queue"]').click();
    } catch (e) {
        toast(e.message, 'error');
    }
}

async function directDownload() {
    const url = document.getElementById('download-url').value.trim();
    const quality = document.getElementById('download-quality').value;
    if (!url) {
        toast('Enter a YouTube URL', 'error');
        return;
    }
    if (url.includes(',')) {
        toast('Direct browser download only works with a single URL', 'error');
        return;
    }

    // Show progress, disable buttons
    const statusEl = document.getElementById('direct-download-status');
    const textEl = document.getElementById('direct-download-text');
    const btnServer = document.getElementById('btn-download-server');
    const btnBrowser = document.getElementById('btn-download-browser');

    statusEl.style.display = '';
    textEl.textContent = 'Connecting to YouTube...';
    btnServer.disabled = true;
    btnBrowser.disabled = true;

    const startTime = Date.now();
    const timer = setInterval(() => {
        const elapsed = Math.floor((Date.now() - startTime) / 1000);
        const mins = Math.floor(elapsed / 60);
        const secs = elapsed % 60;
        textEl.textContent = `Downloading video... ${mins}m ${secs.toString().padStart(2, '0')}s`;
    }, 1000);

    try {
        const res = await fetch('/api/download/direct', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url, quality }),
        });

        clearInterval(timer);

        if (!res.ok) {
            const err = await res.json();
            throw new Error(err.error || 'Download failed');
        }

        textEl.textContent = 'Saving file...';
        const blob = await res.blob();
        const disposition = res.headers.get('Content-Disposition') || '';
        const match = disposition.match(/filename="?(.+?)"?$/);
        const filename = match ? match[1] : 'video.mp4';
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = filename;
        a.click();
        URL.revokeObjectURL(a.href);
        toast('Download complete', 'success');
        document.getElementById('download-url').value = '';
    } catch (e) {
        clearInterval(timer);
        toast(e.message, 'error');
    } finally {
        statusEl.style.display = 'none';
        btnServer.disabled = false;
        btnBrowser.disabled = false;
    }
}

document.getElementById('download-url').addEventListener('keydown', e => {
    if (e.key === 'Enter') startDownload();
});

// --- Queue ---
function filterQueue(status) {
    currentFilter = status;
    document.querySelectorAll('.queue-filters .btn').forEach(b => {
        b.classList.toggle('active', b.dataset.filter === status);
    });
    loadQueue();
}

async function loadQueue() {
    const list = document.getElementById('queue-list');
    try {
        const sortVal = document.getElementById('queue-sort').value;
        const [sort, order] = sortVal.split(':');
        let params = `?sort=${sort}&order=${order}`;
        if (currentFilter !== 'all') params += `&status=${currentFilter}`;
        const searchVal = document.getElementById('queue-search').value.trim();
        if (searchVal) params += `&search=${encodeURIComponent(searchVal)}`;
        const downloads = await api(`/api/downloads${params}`);

        // Always check delay banner regardless of download list
        try {
            const delay = await api('/api/downloads/delay');
            const delayBanner = document.getElementById('queue-delay-banner');
            if (delay.active) {
                delayBanner.style.display = 'block';
                delayBanner.textContent = `Waiting ${delay.remaining}s (rate limit delay between downloads)`;
            } else {
                delayBanner.style.display = 'none';
            }
        } catch (e) {}

        if (downloads.length === 0) {
            list.innerHTML = '<div class="empty-state">No downloads yet.</div>';
            return;
        }

        list.innerHTML = downloads.map((dl, idx) => {
            const tags = dl.tags ? dl.tags.split(',').filter(t => t) : [];
            return `
            <div class="queue-item" data-dl-idx="${idx}">
                <input type="checkbox" class="queue-item-checkbox" data-dl-id="${dl.id}" onchange="updateSelectedCount()">
                ${dl.thumbnail ? `<img src="${dl.thumbnail}" class="queue-item-thumb" alt="">` : ''}
                <div class="queue-item-info">
                    <div class="queue-item-title">
                        ${esc(dl.title || 'Untitled')}
                        ${dl.has_transcript ? (dl.transcript_source === 'whisper'
                            ? '<span class="transcript-badge whisper-badge">Whisper</span>'
                            : '<span class="transcript-badge">YouTube</span>') : ''}
                        <span class="tag-badges">
                            ${tags.map((t, ti) => `<span class="tag-badge">${esc(t)}<span class="tag-remove" data-dl-tag-rm="${idx}-${ti}">&times;</span></span>`).join('')}
                        </span>
                        <button class="tag-add-btn" data-dl-tag-add="${idx}">+ tag</button>
                    </div>
                    <div class="queue-item-meta">
                        ${esc(dl.channel_name || '')}
                        ${dl.quality ? ' &middot; ' + dl.quality : ''}
                        ${dl.upload_date ? ' &middot; ' + formatDate(dl.upload_date) : ''}
                    </div>
                </div>
                <div class="queue-item-status">
                    <span class="status-badge status-${dl.status}">${dl.status}</span>
                    ${dl.status === 'downloading' ? `
                        <div class="progress-bar">
                            <div class="progress-fill" style="width: ${dl.progress || 0}%"></div>
                        </div>
                        <div class="progress-text">${esc(dl.progress_text || '')}</div>
                    ` : ''}
                    ${dl.status === 'completed' ? `
                        <div style="margin-top:6px;display:flex;gap:4px;flex-wrap:wrap">
                            <a class="btn btn-sm" href="/api/downloads/${dl.id}/file" download>Save video</a>
                            ${dl.has_transcript ? `<a class="btn btn-sm" href="/api/downloads/${dl.id}/transcript" download>Save transcript</a>` : ''}
                            ${window._aiClippingEnabled ? `<button class="btn btn-sm" data-dl-reclip="${idx}" title="Re-add to AI clipping queue for Claude to find new clips">Reclip</button>` : ''}
                        </div>
                    ` : ''}
                    ${dl.status === 'queued' ? `
                        <button class="btn btn-sm" style="margin-top:6px" data-dl-prioritize="${idx}">Move to top</button>
                    ` : ''}
                    ${dl.status === 'failed' ? `
                        <button class="btn btn-sm" style="margin-top:6px" data-dl-retry="${idx}">Retry</button>
                        <div class="progress-text" style="color:var(--danger)">${esc(dl.error || '')}</div>
                    ` : ''}
                </div>
                <button class="btn-delete" data-dl-delete="${idx}" title="Delete">&times;</button>
            </div>
        `}).join('');


        // Bind all queue item handlers via JS (avoids special char issues in inline onclick)
        window._queueData = downloads;
        list.querySelectorAll('[data-dl-delete]').forEach(el => {
            el.addEventListener('click', () => {
                const d = window._queueData[parseInt(el.dataset.dlDelete)];
                deleteDownload(d.id, d.title);
            });
        });
        list.querySelectorAll('[data-dl-tag-add]').forEach(el => {
            el.addEventListener('click', () => {
                const d = window._queueData[parseInt(el.dataset.dlTagAdd)];
                promptAddTag(d.id);
            });
        });
        list.querySelectorAll('[data-dl-tag-rm]').forEach(el => {
            el.addEventListener('click', () => {
                const [dIdx, tIdx] = el.dataset.dlTagRm.split('-').map(Number);
                const d = window._queueData[dIdx];
                const tags = d.tags ? d.tags.split(',').filter(t => t) : [];
                removeTag(d.id, tags[tIdx]);
            });
        });
        list.querySelectorAll('[data-dl-prioritize]').forEach(el => {
            el.addEventListener('click', () => {
                const d = window._queueData[parseInt(el.dataset.dlPrioritize)];
                prioritizeDownload(d.id);
            });
        });
        list.querySelectorAll('[data-dl-retry]').forEach(el => {
            el.addEventListener('click', () => {
                const d = window._queueData[parseInt(el.dataset.dlRetry)];
                retryDownload(d.id);
            });
        });
        list.querySelectorAll('[data-dl-reclip]').forEach(el => {
            el.addEventListener('click', () => {
                const d = window._queueData[parseInt(el.dataset.dlReclip)];
                reclipVideo(d.id, d.title);
            });
        });
    } catch (e) {
        list.innerHTML = `<div class="empty-state">Error: ${esc(e.message)}</div>`;
    }
}

async function deleteDownload(id, title) {
    if (!confirm(`Delete "${title}" and its files?`)) return;
    try {
        await api(`/api/downloads/${id}`, { method: 'DELETE' });
        toast('Deleted', 'success');
        loadQueue();
    } catch (e) {
        toast(e.message, 'error');
    }
}

function getSelectedIds() {
    return [...document.querySelectorAll('.queue-item-checkbox:checked')]
        .map(cb => parseInt(cb.dataset.dlId));
}

async function reclipVideo(id, title) {
    if (!confirm(`Re-clip "${title}"? Claude will analyze the video again and generate new clips.`)) return;
    try {
        await api(`/api/downloads/${id}/reclip`, { method: 'POST' });
        toast('Video queued for re-clipping', 'success');
        loadQueue();
    } catch (e) {
        toast(e.message, 'error');
    }
}

function updateSelectedCount() {
    const count = getSelectedIds().length;
    const el = document.getElementById('queue-selected-count');
    el.textContent = count > 0 ? `${count} selected` : '';
}

function toggleSelectAll() {
    const checked = document.getElementById('queue-select-all').checked;
    document.querySelectorAll('.queue-item-checkbox').forEach(cb => cb.checked = checked);
    updateSelectedCount();
}

async function deleteSelected() {
    const ids = getSelectedIds();
    if (ids.length === 0) { toast('No videos selected', 'error'); return; }
    if (!confirm(`Delete ${ids.length} video(s) and their files?`)) return;
    for (const id of ids) {
        try { await api(`/api/downloads/${id}`, { method: 'DELETE' }); } catch (e) {}
    }
    toast(`Deleted ${ids.length} video(s)`, 'success');
    document.getElementById('queue-select-all').checked = false;
    loadQueue();
}

function saveSelectedVideos() {
    const ids = getSelectedIds();
    if (ids.length === 0) { toast('No videos selected', 'error'); return; }
    const completed = (window._queueData || []).filter(d => ids.includes(d.id) && d.status === 'completed');
    if (completed.length === 0) { toast('No completed videos selected', 'error'); return; }
    completed.forEach(d => {
        const a = document.createElement('a');
        a.href = `/api/downloads/${d.id}/file`;
        a.download = '';
        a.click();
    });
    toast(`Saving ${completed.length} video(s)`, 'success');
}

function saveSelectedTranscripts() {
    const ids = getSelectedIds();
    if (ids.length === 0) { toast('No videos selected', 'error'); return; }
    const withTranscript = (window._queueData || []).filter(d => ids.includes(d.id) && d.has_transcript);
    if (withTranscript.length === 0) { toast('No transcripts available for selected videos', 'error'); return; }
    withTranscript.forEach(d => {
        const a = document.createElement('a');
        a.href = `/api/downloads/${d.id}/transcript`;
        a.download = '';
        a.click();
    });
    toast(`Saving ${withTranscript.length} transcript(s)`, 'success');
}

async function clearQueue() {
    const filterLabel = currentFilter === 'all' ? 'ALL' : currentFilter.toUpperCase();
    if (!confirm(`Delete ${filterLabel} videos and their files?`)) return;
    if (!confirm('Are you sure? This will permanently delete the video files. This cannot be undone.')) return;

    toast('Clearing...', 'info');
    try {
        const body = currentFilter !== 'all' ? { status: currentFilter } : {};
        const result = await api('/api/downloads/clear', { method: 'POST', body });
        toast(`Cleared ${result.deleted} video(s)`, 'success');
    } catch (e) {
        toast(e.message, 'error');
    }
    document.getElementById('queue-select-all').checked = false;
    loadQueue();
}

async function retryDownload(id) {
    try {
        await api(`/api/downloads/${id}/retry`, { method: 'POST' });
        toast('Retrying download', 'success');
        loadQueue();
    } catch (e) {
        toast(e.message, 'error');
    }
}

async function prioritizeDownload(id) {
    try {
        await api(`/api/downloads/${id}/prioritize`, { method: 'POST' });
        toast('Moved to top of queue', 'success');
        loadQueue();
    } catch (e) {
        toast(e.message, 'error');
    }
}

// --- Tags ---
function promptAddTag(downloadId) {
    const tag = prompt('Enter tag name (e.g. CLIP):');
    if (!tag) return;
    addTag(downloadId, tag.trim().toUpperCase());
}

async function addTag(downloadId, newTag) {
    try {
        const dl = await api(`/api/downloads/${downloadId}`);
        const existing = dl.tags ? dl.tags.split(',').filter(t => t) : [];
        if (existing.includes(newTag)) return;
        existing.push(newTag);
        await api(`/api/downloads/${downloadId}/tags`, {
            method: 'PUT',
            body: { tags: existing }
        });
        toast(`Tag [${newTag}] added`, 'success');
        loadQueue();
    } catch (e) {
        toast(e.message, 'error');
    }
}

async function removeTag(downloadId, tagToRemove) {
    try {
        const dl = await api(`/api/downloads/${downloadId}`);
        const existing = dl.tags ? dl.tags.split(',').filter(t => t) : [];
        const updated = existing.filter(t => t !== tagToRemove);
        await api(`/api/downloads/${downloadId}/tags`, {
            method: 'PUT',
            body: { tags: updated }
        });
        toast(`Tag [${tagToRemove}] removed`, 'success');
        loadQueue();
    } catch (e) {
        toast(e.message, 'error');
    }
}

// --- Clips ---
async function loadClips() {
    const list = document.getElementById('clips-list');
    try {
        const sortVal = document.getElementById('clips-sort').value;
        const [sort, order] = sortVal.split(':');
        const searchVal = document.getElementById('clips-search').value.trim();
        let clipParams = `?sort=${sort}&order=${order}`;
        if (searchVal) clipParams += `&search=${encodeURIComponent(searchVal)}`;
        let allClips = await api(`/api/clips${clipParams}`);

        // Populate channel filter dropdown (preserve current selection)
        const channelFilter = document.getElementById('clips-channel-filter');
        const currentChannel = channelFilter.value;
        const channels = [...new Set(allClips.map(c => c.channel).filter(c => c))].sort();
        channelFilter.innerHTML = '<option value="">All channels</option>' +
            channels.map(ch => `<option value="${esc(ch)}" ${ch === currentChannel ? 'selected' : ''}>${esc(ch)}</option>`).join('');

        // Apply channel filter
        if (currentChannel) {
            allClips = allClips.filter(c => c.channel === currentChannel);
        }

        // Apply type filter (Hey Claude / Regular)
        const typeFilter = document.getElementById('clips-type-filter').value;
        if (typeFilter === 'hey-claude') {
            allClips = allClips.filter(c => c.filename.startsWith('[HC]'));
        } else if (typeFilter === 'regular') {
            allClips = allClips.filter(c => !c.filename.startsWith('[HC]'));
        }

        const clips = allClips;
        if (clips.length === 0) {
            list.innerHTML = '<div class="empty-state">No clips found.</div>';
            return;
        }

        list.innerHTML = clips.map((clip, idx) => {
            const isProcessing = _processingClips.has(clip.path);
            return `
            <div class="clip-card${isProcessing ? ' clip-processing' : ''}">
                <input type="checkbox" class="clip-item-checkbox" data-clip-idx-cb="${idx}" onclick="event.stopPropagation(); updateClipSelectedCount()" ${isProcessing ? 'disabled' : ''}>
                <div class="clip-card-thumb"${!isProcessing ? ` data-clip-idx="${idx}"` : ''}>
                    ${isProcessing ? '<div class="clip-processing-overlay">Processing...</div>' : `
                    <img src="/api/clips/thumbnail?path=${encodeURIComponent(clip.path)}" alt="" class="clip-thumb-img" onerror="this.style.display='none'">
                    <div class="clip-play-overlay">
                        <svg width="40" height="40" viewBox="0 0 40 40" fill="none">
                            <circle cx="20" cy="20" r="20" fill="rgba(0,0,0,0.5)"/>
                            <polygon points="16,12 16,28 30,20" fill="white"/>
                        </svg>
                    </div>`}
                </div>
                <div class="clip-card-info">
                    <div class="clip-card-title">${clip.filename.startsWith('[HC]') ? '<span class="hey-claude-badge">Hey Claude</span> ' : ''}${esc(clip.title)}</div>
                    <div class="clip-card-meta">
                        ${esc(clip.channel)}${clip.video_title ? ' &middot; ' + esc(clip.video_title) : ''}
                    </div>
                    <div class="clip-card-meta">
                        ${isProcessing ? '<span style="color:var(--warning)">Re-cutting clip...</span>' : `${formatFileSize(clip.size)} &middot; ${timeAgo(clip.created)}`}
                    </div>
                    ${isProcessing ? '' : `<div class="clip-card-actions">
                        ${clip.has_source ? `<button class="btn btn-sm" data-clip-adjust-idx="${idx}">Adjust</button>` : `<span class="clip-no-adjust" title="The original source video was deleted or moved. Adjust requires the full video to re-cut from.">?</span>`}
                        <button class="btn btn-sm" data-clip-share="${idx}" title="Create a public share link anyone can open">Share</button>
                        <a class="btn btn-sm" href="/api/clips/play?path=${encodeURIComponent(clip.path)}" download="${esc(clip.filename)}">Save</a>
                        <button class="btn btn-sm btn-danger" data-clip-del-idx="${idx}">Delete</button>
                    </div>`}
                </div>
            </div>
        `}).join('');

        // Bind click handlers via JS instead of inline onclick (handles special chars in paths)
        window._clipData = clips;
        list.querySelectorAll('[data-clip-idx]').forEach(el => {
            el.addEventListener('click', () => {
                const c = window._clipData[parseInt(el.dataset.clipIdx)];
                playClip(c.path, c.title);
            });
        });
        list.querySelectorAll('[data-clip-del-idx]').forEach(el => {
            el.addEventListener('click', (e) => {
                e.stopPropagation();
                const c = window._clipData[parseInt(el.dataset.clipDelIdx)];
                deleteClip(c.path, c.title);
            });
        });
        list.querySelectorAll('[data-clip-adjust-idx]').forEach(el => {
            el.addEventListener('click', (e) => {
                e.stopPropagation();
                const c = window._clipData[parseInt(el.dataset.clipAdjustIdx)];
                openClipAdjuster(c.path, c.title);
            });
        });
        list.querySelectorAll('[data-clip-share]').forEach(el => {
            el.addEventListener('click', (e) => {
                e.stopPropagation();
                const c = window._clipData[parseInt(el.dataset.clipShare)];
                openShareDialog(c.path, c.title);
            });
        });
    } catch (e) {
        list.innerHTML = `<div class="empty-state">Error: ${esc(e.message)}</div>`;
    }

    // Load shared links
    loadShares();
}

async function loadShares() {
    try {
        const shares = await api('/api/clips/shares');
        const container = document.getElementById('shares-container');
        const sharesList = document.getElementById('shares-list');
        const countEl = document.getElementById('shares-count');
        if (shares.length === 0) {
            container.style.display = 'none';
            return;
        }
        container.style.display = '';
        countEl.textContent = `(${shares.length})`;
        sharesList.innerHTML = shares.map(s => {
            const clipName = s.clip_path.split('/').pop();
            const expires = s.expires_at ? `Expires ${timeAgo(s.expires_at)}` : 'Never expires';
            const shareUrl = `${location.origin}${s.url}`;
            return `
            <div class="share-list-item">
                <div class="share-list-info">
                    <div class="share-list-title">${esc(s.title)}</div>
                    <div class="share-list-meta">
                        ${s.views} view${s.views !== 1 ? 's' : ''} &middot; ${expires} &middot; Created ${timeAgo(s.created_at)}
                    </div>
                    <div class="share-list-url" title="${esc(shareUrl)}">${esc(shareUrl)}</div>
                </div>
                <div class="share-list-actions">
                    <button class="btn btn-sm" data-share-copy="${esc(shareUrl)}">Copy</button>
                    <button class="btn btn-sm btn-danger" data-share-delete="${s.id}">Delete</button>
                </div>
            </div>`;
        }).join('');

        sharesList.querySelectorAll('[data-share-copy]').forEach(btn => {
            btn.addEventListener('click', () => {
                navigator.clipboard.writeText(btn.dataset.shareCopy)
                    .then(() => toast('Link copied!', 'success'))
                    .catch(() => toast('Copy failed', 'error'));
            });
        });
        sharesList.querySelectorAll('[data-share-delete]').forEach(btn => {
            btn.addEventListener('click', async () => {
                await api(`/api/clips/shares/${btn.dataset.shareDelete}`, { method: 'DELETE' });
                toast('Share link deleted', 'success');
                loadShares();
            });
        });
    } catch (e) {}
}

function updateClipSelectedCount() {
    const count = document.querySelectorAll('.clip-item-checkbox:checked').length;
    document.getElementById('clips-selected-count').textContent = count > 0 ? `${count} selected` : '';
}

function toggleSelectAllClips() {
    const checked = document.getElementById('clips-select-all').checked;
    document.querySelectorAll('.clip-item-checkbox').forEach(cb => cb.checked = checked);
    updateClipSelectedCount();
}

function saveSelectedClips() {
    const checked = document.querySelectorAll('.clip-item-checkbox:checked');
    if (checked.length === 0) { toast('No clips selected', 'error'); return; }
    const clips = window._clipData;
    checked.forEach(cb => {
        const idx = parseInt(cb.dataset.clipIdxCb);
        const a = document.createElement('a');
        a.href = `/api/clips/play?path=${encodeURIComponent(clips[idx].path)}`;
        a.download = clips[idx].filename;
        a.click();
    });
    toast(`Saving ${checked.length} clip(s)`, 'success');
}

async function deleteSelectedClips() {
    const checked = document.querySelectorAll('.clip-item-checkbox:checked');
    if (checked.length === 0) { toast('No clips selected', 'error'); return; }
    if (!confirm(`Delete ${checked.length} clip(s)?`)) return;
    const clips = window._clipData;
    // Collect paths first (DOM will change during deletion)
    const paths = [];
    checked.forEach(cb => {
        const idx = parseInt(cb.dataset.clipIdxCb);
        if (clips[idx]) paths.push(clips[idx].path);
    });
    let deleted = 0;
    for (const path of paths) {
        try {
            await api('/api/clips/delete', { method: 'POST', body: { path } });
            deleted++;
        } catch (e) {
            console.error('Failed to delete clip:', path, e);
        }
    }
    toast(`Deleted ${deleted} of ${paths.length} clip(s)`, 'success');
    document.getElementById('clips-select-all').checked = false;
    loadClips();
}

function openShareDialog(path, title) {
    const modal = document.getElementById('share-dialog-modal');
    document.getElementById('share-dialog-title').textContent = title;
    document.getElementById('share-dialog-expires').value = '7';
    document.getElementById('share-dialog-result').style.display = 'none';
    document.getElementById('share-dialog-form').style.display = '';
    modal.dataset.clipPath = path;
    modal.dataset.clipTitle = title;
    modal.style.display = 'flex';
}

function closeShareDialog() {
    document.getElementById('share-dialog-modal').style.display = 'none';
}

async function confirmShare() {
    const modal = document.getElementById('share-dialog-modal');
    const path = modal.dataset.clipPath;
    const title = modal.dataset.clipTitle;
    const expires = document.getElementById('share-dialog-expires').value;
    const btn = document.getElementById('share-dialog-create-btn');
    btn.disabled = true; btn.textContent = 'Creating...';
    try {
        const result = await api('/api/clips/share', {
            method: 'POST',
            body: { path, title, expires_days: parseInt(expires) }
        });
        const shareUrl = `${location.origin}${result.url}`;
        const resultDiv = document.getElementById('share-dialog-result');
        const urlInput = document.getElementById('share-dialog-url');
        urlInput.value = shareUrl;
        document.getElementById('share-dialog-form').style.display = 'none';
        resultDiv.style.display = '';
    } catch (e) {
        toast('Failed to create share link: ' + e.message, 'error');
    } finally {
        btn.disabled = false; btn.textContent = 'Create share link';
    }
}

function copyShareUrl() {
    const url = document.getElementById('share-dialog-url').value;
    navigator.clipboard.writeText(url).then(() => toast('Link copied!', 'success')).catch(() => {
        document.getElementById('share-dialog-url').select();
        document.execCommand('copy');
        toast('Link copied!', 'success');
    });
}

async function repairClips() {
    const btn = document.getElementById('repair-clips-btn');
    btn.disabled = true;
    btn.textContent = 'Repairing...';
    try {
        const result = await api('/api/clips/repair', { method: 'POST' });
        toast(`Repaired ${result.fixed} clip(s)${result.errors ? `, ${result.errors} error(s)` : ''}`, 'success');
        loadClips();
    } catch (e) {
        toast('Repair failed: ' + e.message, 'error');
    } finally {
        btn.disabled = false;
        btn.textContent = 'Repair clips';
    }
}

async function clearAllClips() {
    if (!confirm('Delete ALL clips?')) return;
    if (!confirm('Are you sure? This will permanently delete all clip files. This cannot be undone.')) return;
    const clips = window._clipData || [];
    for (const clip of clips) {
        try { await api('/api/clips/delete', { method: 'POST', body: { path: clip.path } }); } catch (e) {}
    }
    toast(`Cleared ${clips.length} clip(s)`, 'success');
    document.getElementById('clips-select-all').checked = false;
    loadClips();
}

async function deleteClip(path, title) {
    if (!confirm(`Delete clip "${title}"?`)) return;
    try {
        await api('/api/clips/delete', { method: 'POST', body: { path } });
        toast('Clip deleted', 'success');
        loadClips();
    } catch (e) {
        toast(e.message, 'error');
    }
}

function playClip(path, title) {
    const modal = document.getElementById('clip-player-modal');
    const video = document.getElementById('clip-player-video');
    const titleEl = document.getElementById('clip-player-title');
    titleEl.textContent = title;
    video.src = `/api/clips/play?path=${encodeURIComponent(path)}`;
    video.load();
    modal.style.display = 'flex';
}

function closeClipPlayer() {
    const modal = document.getElementById('clip-player-modal');
    const video = document.getElementById('clip-player-video');
    video.pause();
    video.removeAttribute('src');
    video.load();
    modal.style.display = 'none';
}

document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
        closeClipPlayer();
        closeClipAdjuster();
        closeShareDialog();
    }
});

// --- Clip Adjuster ---
let _adjusterState = {
    clipPath: '',
    sourceDuration: 0,
    dragging: null,  // 'start', 'end', or null
};

async function openClipAdjuster(clipPath, title) {
    const modal = document.getElementById('clip-adjuster-modal');
    const video = document.getElementById('adjuster-video');
    const titleEl = document.getElementById('adjuster-title');

    titleEl.textContent = `Adjust: ${title}`;
    _adjusterState.clipPath = clipPath;

    // Get source video info (duration)
    let info;
    try {
        info = await api(`/api/clips/source-info?path=${encodeURIComponent(clipPath)}`);
        _adjusterState.sourceDuration = info.duration;
    } catch (e) {
        toast('Could not find source video: ' + e.message, 'error');
        return;
    }

    // Load source video
    video.src = `/api/clips/source?path=${encodeURIComponent(clipPath)}`;
    video.load();

    // Set start/end from saved metadata, or fall back to clip duration
    const startInput = document.getElementById('adjuster-start');
    const endInput = document.getElementById('adjuster-end');
    startInput.max = _adjusterState.sourceDuration;
    endInput.max = _adjusterState.sourceDuration;

    if (info.clip_start != null && info.clip_end != null) {
        // Use exact original timestamps from metadata
        startInput.value = info.clip_start.toFixed(1);
        endInput.value = info.clip_end.toFixed(1);
        _adjusterUpdateUI();
        // Seek to clip start for immediate preview
        video.addEventListener('loadedmetadata', () => {
            video.currentTime = info.clip_start;
        }, { once: true });
    } else {
        // No metadata — load clip to get duration and default to 0-clipDur
        const tempVideo = document.createElement('video');
        tempVideo.src = `/api/clips/play?path=${encodeURIComponent(clipPath)}`;
        tempVideo.addEventListener('loadedmetadata', () => {
            startInput.value = '0';
            endInput.value = (tempVideo.duration || 30).toFixed(1);
            _adjusterUpdateUI();
            tempVideo.remove();
        });
        tempVideo.addEventListener('error', () => {
            startInput.value = '0';
            endInput.value = '30';
            _adjusterUpdateUI();
            tempVideo.remove();
        });
    }

    // Set up video time update for playhead
    video.ontimeupdate = _adjusterUpdatePlayhead;

    modal.style.display = 'flex';

    // Set up drag handlers on the track
    _adjusterInitDrag();
}

function closeClipAdjuster() {
    const modal = document.getElementById('clip-adjuster-modal');
    const video = document.getElementById('adjuster-video');
    video.pause();
    video.removeAttribute('src');
    video.load();
    modal.style.display = 'none';
    _adjusterState.clipPath = '';
}

function _adjusterUpdateUI() {
    const start = parseFloat(document.getElementById('adjuster-start').value) || 0;
    const end = parseFloat(document.getElementById('adjuster-end').value) || 0;
    const dur = _adjusterState.sourceDuration || 1;

    const range = document.getElementById('adjuster-range');
    const handleStart = document.getElementById('adjuster-handle-start');
    const handleEnd = document.getElementById('adjuster-handle-end');
    const durLabel = document.getElementById('adjuster-duration-label');

    const startPct = (start / dur) * 100;
    const endPct = (end / dur) * 100;

    range.style.left = startPct + '%';
    range.style.width = (endPct - startPct) + '%';
    handleStart.style.left = startPct + '%';
    handleEnd.style.left = endPct + '%';

    const clipLen = end - start;
    durLabel.textContent = `Duration: ${_fmtTime(clipLen)} (source: ${_fmtTime(dur)})`;
}

function _adjusterUpdatePlayhead() {
    const video = document.getElementById('adjuster-video');
    const playhead = document.getElementById('adjuster-playhead');
    const dur = _adjusterState.sourceDuration || 1;
    if (video.currentTime && dur) {
        playhead.style.left = ((video.currentTime / dur) * 100) + '%';
    }
}

function _fmtTime(secs) {
    if (!secs || secs < 0) return '0:00';
    const m = Math.floor(secs / 60);
    const s = Math.floor(secs % 60);
    return `${m}:${s.toString().padStart(2, '0')}`;
}

function adjusterSetStart() {
    const video = document.getElementById('adjuster-video');
    document.getElementById('adjuster-start').value = video.currentTime.toFixed(1);
    _adjusterUpdateUI();
}

function adjusterSetEnd() {
    const video = document.getElementById('adjuster-video');
    document.getElementById('adjuster-end').value = video.currentTime.toFixed(1);
    _adjusterUpdateUI();
}

function adjusterPreview() {
    const video = document.getElementById('adjuster-video');
    const start = parseFloat(document.getElementById('adjuster-start').value) || 0;
    const end = parseFloat(document.getElementById('adjuster-end').value) || 0;
    video.currentTime = start;
    video.play();
    // Stop at end time
    const stopHandler = () => {
        if (video.currentTime >= end) {
            video.pause();
            video.removeEventListener('timeupdate', stopHandler);
        }
    };
    video.addEventListener('timeupdate', stopHandler);
}

function adjusterPlayFull() {
    const video = document.getElementById('adjuster-video');
    video.currentTime = 0;
    video.play();
}

function _adjusterInitDrag() {
    const track = document.getElementById('adjuster-track');
    const handleStart = document.getElementById('adjuster-handle-start');
    const handleEnd = document.getElementById('adjuster-handle-end');

    const onMouseDown = (which) => (e) => {
        e.preventDefault();
        _adjusterState.dragging = which;
        document.addEventListener('mousemove', onMouseMove);
        document.addEventListener('mouseup', onMouseUp);
    };

    const onMouseMove = (e) => {
        if (!_adjusterState.dragging) return;
        const rect = track.getBoundingClientRect();
        let pct = (e.clientX - rect.left) / rect.width;
        pct = Math.max(0, Math.min(1, pct));
        const time = pct * _adjusterState.sourceDuration;

        if (_adjusterState.dragging === 'start') {
            const end = parseFloat(document.getElementById('adjuster-end').value) || 0;
            if (time < end) {
                document.getElementById('adjuster-start').value = time.toFixed(1);
            }
        } else {
            const start = parseFloat(document.getElementById('adjuster-start').value) || 0;
            if (time > start) {
                document.getElementById('adjuster-end').value = time.toFixed(1);
            }
        }
        _adjusterUpdateUI();
    };

    const onMouseUp = () => {
        _adjusterState.dragging = null;
        document.removeEventListener('mousemove', onMouseMove);
        document.removeEventListener('mouseup', onMouseUp);
        // Seek video to the handle position for visual feedback
        const video = document.getElementById('adjuster-video');
        const time = parseFloat(document.getElementById(
            _adjusterState.dragging === 'start' ? 'adjuster-start' : 'adjuster-end'
        )?.value || video.currentTime);
        video.currentTime = parseFloat(document.getElementById('adjuster-start').value) || 0;
    };

    // Remove old listeners and re-add
    const newHandleStart = handleStart.cloneNode(true);
    const newHandleEnd = handleEnd.cloneNode(true);
    handleStart.parentNode.replaceChild(newHandleStart, handleStart);
    handleEnd.parentNode.replaceChild(newHandleEnd, handleEnd);
    newHandleStart.addEventListener('mousedown', onMouseDown('start'));
    newHandleEnd.addEventListener('mousedown', onMouseDown('end'));

    // Click on track to seek video
    track.addEventListener('click', (e) => {
        if (_adjusterState.dragging) return;
        const rect = track.getBoundingClientRect();
        let pct = (e.clientX - rect.left) / rect.width;
        pct = Math.max(0, Math.min(1, pct));
        const video = document.getElementById('adjuster-video');
        video.currentTime = pct * _adjusterState.sourceDuration;
    });

    // Also listen for input changes on the number fields
    document.getElementById('adjuster-start').addEventListener('input', _adjusterUpdateUI);
    document.getElementById('adjuster-end').addEventListener('input', _adjusterUpdateUI);
}

// Track clips currently being re-cut
async function adjusterSave() {
    const start = parseFloat(document.getElementById('adjuster-start').value);
    const end = parseFloat(document.getElementById('adjuster-end').value);
    if (isNaN(start) || isNaN(end) || end <= start) {
        toast('Invalid start/end times', 'error');
        return;
    }
    const clipPath = _adjusterState.clipPath;

    // Close immediately and mark as processing
    closeClipAdjuster();
    _processingClips.add(clipPath);
    loadClips();

    // Fire re-cut in background
    try {
        await api('/api/clips/recut', {
            method: 'POST',
            body: { clip_path: clipPath, start, end }
        });
        toast('Clip adjusted successfully', 'success');
    } catch (e) {
        toast('Failed to save: ' + e.message, 'error');
    } finally {
        _processingClips.delete(clipPath);
        loadClips();
    }
}

function formatFileSize(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / 1048576).toFixed(1) + ' MB';
}

// --- AI Queue ---
async function loadAiStatus() {
    try {
        const [status, log, queue, removed, aiCompleted] = await Promise.all([
            api('/api/ai/status'),
            api('/api/ai/log'),
            api('/api/ai/queue'),
            api('/api/ai/removed'),
            api('/api/ai/completed').catch(() => []),
        ]);

        // Status cards
        const runEl = document.getElementById('ai-status-running');
        runEl.textContent = status.running ? 'Running' : 'Stopped';
        runEl.className = 'ai-status-value ' + (status.running ? 'running' : 'stopped');
        document.getElementById('ai-status-last-scan').textContent = status.last_scan_ago || '--';
        const nextSecs = status.next_scan_seconds || 0;
        document.getElementById('ai-status-next-scan').textContent = nextSecs > 0 ? `${Math.floor(nextSecs/60)}m ${nextSecs%60}s` : '--';
        document.getElementById('ai-status-interval').textContent = `${status.scan_interval_min} min`;
        document.getElementById('ai-status-tagged').textContent = status.tagged_count || 0;
        document.getElementById('ai-status-queue').textContent = status.queue_count || 0;
        document.getElementById('ai-status-pending').textContent = status.pending_count || 0;
        document.getElementById('ai-status-completed').textContent = status.completed_today || 0;

        // Whisper section
        const whisperSection = document.getElementById('whisper-section');
        const whisperContainer = document.getElementById('whisper-progress-container');
        const pending = status.whisper_pending || [];
        const completed = status.whisper_completed || [];
        const failed = status.whisper_failed || [];
        const hasWhisperContent = status.whisper_active || pending.length || completed.length || failed.length;

        whisperSection.style.display = hasWhisperContent ? 'block' : 'none';

        if (status.whisper_active) {
            whisperContainer.style.display = 'block';
            document.getElementById('whisper-progress-bar').style.width = status.whisper_progress + '%';
            document.getElementById('whisper-progress-pct').textContent = status.whisper_progress + '%';
            const dur = status.whisper_duration || 0;
            const durText = dur > 3600 ? `${(dur/3600).toFixed(1)}h` : `${Math.round(dur/60)}m`;
            document.getElementById('whisper-progress-file').textContent = (status.whisper_file || '') + (dur ? ` (${durText} video)` : '');
            // Cancel button
            const cancelBtn = document.getElementById('whisper-cancel-btn');
            cancelBtn.style.display = 'inline-block';
            cancelBtn.dataset.cancelPath = status.whisper_file_path || '';
        } else {
            whisperContainer.style.display = 'none';
        }

        const pendingContainer = document.getElementById('whisper-pending-container');
        if (pending.length) {
            pendingContainer.style.display = 'block';
            document.getElementById('whisper-pending-list').innerHTML = pending.map((p, i) => {
                const dur = p.duration > 3600 ? `${(p.duration/3600).toFixed(1)}h` : `${Math.round(p.duration/60)}m`;
                return `<div class="whisper-list-item pending">${esc(p.file)} <span class="whisper-dur">${dur}</span>
                    <span class="whisper-list-actions">
                        ${i > 0 ? `<button class="btn btn-small" data-pending-top="${esc(p.path || '')}" style="padding:2px 8px;font-size:11px">Top</button>` : ''}
                        <button class="btn btn-small" data-pending-remove="${esc(p.path || '')}" style="padding:2px 8px;font-size:11px">Remove</button>
                    </span></div>`;
            }).join('');
            document.querySelectorAll('[data-pending-top]').forEach(btn => {
                btn.onclick = async () => {
                    btn.disabled = true; btn.textContent = '...';
                    await api('/api/ai/whisper/move-top', { method: 'POST', body: { path: btn.dataset.pendingTop } });
                    toast('Moved to top', 'success');
                    setTimeout(loadAiStatus, 1000);
                };
            });
            document.querySelectorAll('[data-pending-remove]').forEach(btn => {
                btn.onclick = async () => {
                    btn.disabled = true; btn.textContent = '...';
                    await api('/api/ai/queue/remove', { method: 'POST', body: { path: btn.dataset.pendingRemove } });
                    toast('Removed from AI queue', 'success');
                    setTimeout(loadAiStatus, 1000);
                };
            });
        } else {
            pendingContainer.style.display = 'none';
        }

        const failedContainer = document.getElementById('whisper-failed-container');
        if (failed.length) {
            failedContainer.style.display = 'block';
            const categoryLabels = {
                audio_extract: 'Audio Extract',
                whisper: 'Transcription',
                model: 'Model Load',
                no_transcript: 'No Transcript',
            };
            document.getElementById('whisper-failed-list').innerHTML = failed.map(f => {
                const cat = categoryLabels[f.category] || f.category || 'Unknown';
                return `<div class="whisper-list-item failed">
                    <span class="whisper-fail-cat">${esc(cat)}</span>
                    <span class="whisper-fail-file">${esc(f.file)}</span>
                    <span class="whisper-dur">${esc(f.error)}</span>
                    <button class="btn btn-small" data-retry-whisper="${esc(f.path)}" style="margin-left:8px;padding:2px 8px;font-size:11px">Retry</button>
                </div>`;
            }).join('');
            document.querySelectorAll('[data-retry-whisper]').forEach(btn => {
                btn.onclick = async () => {
                    btn.disabled = true;
                    btn.textContent = '...';
                    await api('/api/ai/whisper-retry', { method: 'POST', body: { path: btn.dataset.retryWhisper } });
                    toast('Retrying transcription', 'success');
                };
            });
        } else {
            failedContainer.style.display = 'none';
        }

        const completedContainer = document.getElementById('whisper-completed-container');
        if (completed.length) {
            completedContainer.style.display = 'block';
            document.getElementById('whisper-completed-list').innerHTML = completed.map(c => {
                const dur = c.duration > 3600 ? `${(c.duration/3600).toFixed(1)}h` : `${Math.round(c.duration/60)}m`;
                return `<div class="whisper-list-item completed">${esc(c.file)} <span class="whisper-dur">${dur} &mdash; ${c.elapsed > 60 ? (c.elapsed/60).toFixed(1) + 'm' : c.elapsed.toFixed(0) + 's'} @ ${c.time}</span></div>`;
            }).join('');
        } else {
            completedContainer.style.display = 'none';
        }

        // Activity log — color-coded by video filename
        const logContainer = document.getElementById('ai-log-container');
        if (log.length === 0) {
            logContainer.innerHTML = '<div class="empty-state" style="padding:20px">No activity yet</div>';
        } else {
            logContainer.innerHTML = log.map(entry => {
                const color = _logEntryColor(entry);
                const style = color ? `border-left:3px solid ${color};padding-left:8px` : '';
                return `<div class="ai-log-entry" style="${style}">${esc(entry)}</div>`;
            }).join('');
            logContainer.scrollTop = logContainer.scrollHeight;
        }

        // Queue entries
        const queueList = document.getElementById('ai-queue-list');
        if (queue.length === 0) {
            queueList.innerHTML = '<div class="empty-state">Queue is empty</div>';
        } else {
            queueList.innerHTML = queue.map((q, i) => `
                <div class="ai-queue-entry">
                    <div class="ai-queue-entry-info">
                        <div class="ai-queue-entry-name">${esc(q.filename || q.file || '')}</div>
                        <div class="ai-queue-entry-meta">
                            ${q.tag ? 'Tag: ' + esc(q.tag) : ''}
                            &middot; ${q.clips_requested || '?'} clips
                            &middot; ${q.clip_duration_min || '?'}-${q.clip_duration_max || '?'}s
                            ${q.transcript
                                ? ' &middot; <span style="color:var(--success)">Transcript: yes</span>'
                                : ' &middot; <span style="color:var(--error)">Transcript: no</span>'}
                        </div>
                    </div>
                    <div class="ai-queue-entry-actions">
                        ${!q.transcript ? `<button class="btn btn-small" data-force-whisper="${esc(q.file || '')}">Retry Transcript</button>` : ''}
                        ${i > 0 ? `<button class="btn btn-small" data-ai-move-top="${esc(q.file || '')}">Top</button>` : ''}
                        <button class="btn btn-small btn-danger" data-ai-remove="${esc(q.file || '')}">Remove</button>
                    </div>
                </div>
            `).join('');
            document.querySelectorAll('[data-force-whisper]').forEach(btn => {
                btn.onclick = async () => {
                    btn.disabled = true; btn.textContent = '...';
                    await api('/api/ai/whisper-retry', { method: 'POST', body: { path: btn.dataset.forceWhisper } });
                    toast('Whisper transcription triggered', 'success');
                    setTimeout(loadAiStatus, 3000);
                };
            });
            document.querySelectorAll('[data-ai-move-top]').forEach(btn => {
                btn.onclick = async () => {
                    btn.disabled = true; btn.textContent = '...';
                    await api('/api/ai/queue/move-top', { method: 'POST', body: { path: btn.dataset.aiMoveTop } });
                    toast('Moved to top', 'success');
                    setTimeout(loadAiStatus, 1000);
                };
            });
            document.querySelectorAll('[data-ai-remove]').forEach(btn => {
                btn.onclick = async () => {
                    btn.disabled = true; btn.textContent = '...';
                    await api('/api/ai/queue/remove', { method: 'POST', body: { path: btn.dataset.aiRemove } });
                    toast('Removed from AI queue', 'success');
                    setTimeout(loadAiStatus, 1000);
                };
            });
        }

        // Completed (already clipped) list
        const aiCompletedContainer = document.getElementById('ai-completed-container');
        if (aiCompleted.length) {
            aiCompletedContainer.style.display = 'block';
            document.getElementById('ai-completed-list').innerHTML = aiCompleted.map(v => `
                <div class="ai-queue-entry">
                    <div class="ai-queue-entry-info">
                        <div class="ai-queue-entry-name">${esc(v.title)}</div>
                        <div class="ai-queue-entry-meta">${esc(v.channel || '')}</div>
                    </div>
                    <button class="btn btn-small" data-ai-reclip="${v.id}" title="Re-add to AI queue for Claude to generate new clips">Reclip</button>
                </div>
            `).join('');
            document.querySelectorAll('[data-ai-reclip]').forEach(btn => {
                btn.onclick = async () => {
                    btn.disabled = true; btn.textContent = '...';
                    try {
                        await api(`/api/downloads/${btn.dataset.aiReclip}/reclip`, { method: 'POST' });
                        toast('Video queued for re-clipping', 'success');
                    } catch (e) { toast(e.message, 'error'); }
                    setTimeout(loadAiStatus, 2000);
                };
            });
        } else {
            aiCompletedContainer.style.display = 'none';
        }

        // Removed from AI list
        const removedContainer = document.getElementById('ai-removed-container');
        if (removed.length) {
            removedContainer.style.display = 'block';
            document.getElementById('ai-removed-list').innerHTML = removed.map(path => {
                const fname = path.split('/').pop();
                return `<div class="ai-queue-entry ai-removed-entry">
                    <div class="ai-queue-entry-info">
                        <div class="ai-queue-entry-name">${esc(fname)}</div>
                        <div class="ai-queue-entry-meta" style="color:var(--error)">Removed from AI processing</div>
                    </div>
                    <button class="btn btn-small" data-ai-readd="${esc(path)}">Re-add</button>
                </div>`;
            }).join('');
            document.querySelectorAll('[data-ai-readd]').forEach(btn => {
                btn.onclick = async () => {
                    btn.disabled = true; btn.textContent = '...';
                    await api('/api/ai/queue/readd', { method: 'POST', body: { path: btn.dataset.aiReadd } });
                    toast('Re-added to AI queue', 'success');
                    setTimeout(loadAiStatus, 2000);
                };
            });
        } else {
            removedContainer.style.display = 'none';
        }
    } catch (e) {
        console.error('AI status error:', e);
    }
}

async function triggerAiScan() {
    try {
        await api('/api/ai/scan', { method: 'POST' });
        toast('Scan triggered', 'success');
        setTimeout(loadAiStatus, 2000);
    } catch (e) {
        toast(e.message, 'error');
    }
}

document.getElementById('whisper-cancel-btn').onclick = async function() {
    const path = this.dataset.cancelPath;
    if (!path) return;
    this.disabled = true; this.textContent = '...';
    await api('/api/ai/whisper-cancel', { method: 'POST', body: { path } });
    toast('Cancelling transcription', 'success');
    setTimeout(loadAiStatus, 2000);
};

async function clearAiLog() {
    try {
        await api('/api/ai/clear-log', { method: 'POST' });
        loadAiStatus();
    } catch (e) {
        toast(e.message, 'error');
    }
}

async function clearAiQueue() {
    if (!confirm('Clear the AI clip queue?')) return;
    try {
        await api('/api/ai/clear-queue', { method: 'POST' });
        toast('Queue cleared', 'success');
        loadAiStatus();
    } catch (e) {
        toast(e.message, 'error');
    }
}

function toggleAiQueueTab(show) {
    document.getElementById('ai-queue-tab').style.display = show ? '' : 'none';
}

// --- Settings ---
function toggleClipsTab(show) {
    document.getElementById('clips-tab').style.display = show ? '' : 'none';
}

function toggleAiClipping() {
    const enabled = document.getElementById('settings-ai-clipping').checked;
    document.getElementById('ai-clipping-defaults').style.display = enabled ? '' : 'none';
    document.getElementById('download-ai-clip-group').style.display = enabled ? '' : 'none';
    toggleAiQueueTab(enabled);
    loadChannels();
}

function toggleDownloadClipOptions() {
    const el = document.getElementById('download-ai-clip');
    const opts = document.getElementById('download-clip-options');
    if (el && opts) {
        opts.style.display = el.checked ? '' : 'none';
        // Prefill from global defaults if empty
        if (el.checked) {
            const cc = document.getElementById('download-clip-count');
            const cmin = document.getElementById('download-clip-min');
            const cmax = document.getElementById('download-clip-max');
            if (cc && (!cc.value || cc.value === '0')) cc.value = document.getElementById('settings-clip-count')?.value || 3;
            if (cmin && (!cmin.value || cmin.value === '0')) cmin.value = document.getElementById('settings-clip-min')?.value || 15;
            if (cmax && (!cmax.value || cmax.value === '0')) cmax.value = document.getElementById('settings-clip-max')?.value || 60;
        }
    }
}

function toggleScheduleMode() {
    const mode = document.getElementById('settings-check-schedule').value;
    document.getElementById('schedule-interval-group').style.display = mode === 'interval' ? '' : 'none';
    document.getElementById('schedule-time-group').style.display = mode === 'schedule' ? '' : 'none';
}



async function uploadCookieFile(input) {
    const file = input.files[0];
    if (!file) return;
    const formData = new FormData();
    formData.append('file', file);
    try {
        const resp = await fetch('/api/settings/cookies', { method: 'POST', body: formData });
        const result = await resp.json();
        if (result.ok) { toast('Cookies uploaded', 'success'); loadSettings(); }
        else { toast(result.error || 'Upload failed', 'error'); }
    } catch (e) { toast('Upload failed: ' + e.message, 'error'); }
    input.value = '';
}

async function removeCookies() {
    if (!confirm('Remove YouTube cookies?')) return;
    try {
        await api('/api/settings/cookies', { method: 'DELETE' });
        toast('Cookies removed', 'success');
        loadSettings();
    } catch (e) { toast(e.message, 'error'); }
}

async function loadSettings() {
    try {
        const settings = await api('/api/settings');
        document.getElementById('settings-quality').value = settings.default_quality || 'best';
        document.getElementById('settings-check-schedule').value = settings.check_schedule || 'interval';
        document.getElementById('settings-interval').value = settings.check_interval_hours || 6;
        document.getElementById('settings-check-frequency').value = settings.check_frequency || 'daily';
        document.getElementById('settings-check-time').value = settings.check_time || '03:00';
        document.getElementById('settings-download-dir').textContent = settings.download_dir || '/downloads';
        document.getElementById('settings-throttled-rate').value = settings.throttled_rate || 0;
        document.getElementById('settings-max-speed').value = settings.max_download_speed || 0;
        document.getElementById('settings-sleep').value = settings.sleep_between_downloads || 0;
        window._sleepBetweenDownloads = parseFloat(settings.sleep_between_downloads) || 0;
        document.getElementById('settings-sleep-randomize').checked = settings.sleep_randomize === '1';
        document.getElementById('settings-show-clips').checked = settings.show_clips === '1';
        document.getElementById('settings-ai-clipping').checked = settings.ai_clipping_enabled === '1';
        document.getElementById('settings-clip-count').value = settings.default_clip_count || 3;
        document.getElementById('settings-clip-min').value = settings.default_clip_min || 15;
        document.getElementById('settings-clip-max').value = settings.default_clip_max || 60;
        document.getElementById('settings-scanner-interval').value = settings.scanner_interval_min || 5;
        document.getElementById('settings-ffmpeg-threads').value = settings.ffmpeg_threads || 1;
                document.getElementById('settings-whisper-only').checked = settings.whisper_only === '1';
        document.getElementById('settings-whisper-threshold').value = settings.whisper_priority_threshold || 120;
        document.getElementById('settings-clip-buffer').value = settings.clip_end_buffer || 2;
        const cookieStatus = document.getElementById('cookies-status');
        const cookieRemoveBtn = document.getElementById('cookies-remove-btn');
        if (settings.cookies_configured) {
            cookieStatus.innerHTML = '<span style="color:var(--success)">Cookies configured</span>';
            cookieRemoveBtn.style.display = '';
        } else {
            cookieStatus.innerHTML = '<span style="color:var(--text-dim)">No cookies configured</span>';
            cookieRemoveBtn.style.display = 'none';
        }
        toggleScheduleMode();
        toggleClipsTab(settings.show_clips === '1');
        toggleAiClipping();
    } catch (e) {
        toast(e.message, 'error');
    }
}

async function saveSettings() {
    try {
        await api('/api/settings', {
            method: 'PUT',
            body: {
                default_quality: document.getElementById('settings-quality').value,
                check_schedule: document.getElementById('settings-check-schedule').value,
                check_interval_hours: parseFloat(document.getElementById('settings-interval').value),
                check_frequency: document.getElementById('settings-check-frequency').value,
                check_time: document.getElementById('settings-check-time').value,
                throttled_rate: parseInt(document.getElementById('settings-throttled-rate').value) || 0,
                max_download_speed: parseFloat(document.getElementById('settings-max-speed').value) || 0,
                sleep_between_downloads: parseFloat(document.getElementById('settings-sleep').value) || 0,
                sleep_randomize: document.getElementById('settings-sleep-randomize').checked,
                show_clips: document.getElementById('settings-show-clips').checked,
                ai_clipping_enabled: document.getElementById('settings-ai-clipping').checked,
                scanner_interval_min: parseInt(document.getElementById('settings-scanner-interval').value) || 5,
                ffmpeg_threads: parseInt(document.getElementById('settings-ffmpeg-threads').value) || 1,
                whisper_only: document.getElementById('settings-whisper-only').checked,
                whisper_priority_threshold: parseInt(document.getElementById('settings-whisper-threshold').value) || 120,
                default_clip_count: parseInt(document.getElementById('settings-clip-count').value) || 3,
                default_clip_min: parseInt(document.getElementById('settings-clip-min').value) || 15,
                default_clip_max: parseInt(document.getElementById('settings-clip-max').value) || 60,
                clip_end_buffer: parseFloat(document.getElementById('settings-clip-buffer').value) || 2,
            }
        });
        toggleClipsTab(document.getElementById('settings-show-clips').checked);
        toast('Settings saved', 'success');
    } catch (e) {
        toast(e.message, 'error');
    }
}

// --- Helpers ---
function esc(str) {
    const d = document.createElement('div');
    d.textContent = str;
    return d.innerHTML;
}

// Color-code log entries by video filename
const _logColorCache = {};
const _logColorPalette = [
    '#00d4ff', '#ff6b9d', '#00ff88', '#ff8800', '#b388ff',
    '#ffcc00', '#ff4444', '#44ffcc', '#ff66ff', '#88ccff',
    '#ff9966', '#66ff99', '#cc88ff', '#ffdd44', '#44ddff',
];
let _logColorIdx = 0;

function _logEntryColor(entry) {
    // Extract filename from log entry (look for .mp4/.mkv/.webm/.vtt patterns)
    const match = entry.match(/[\w\s\-\[\]()'.]+\.(?:mp4|mkv|webm|mp3|m4a|vtt)/i);
    if (!match) return '';
    // Normalize: strip tags and extension to group related files
    const name = match[0].replace(/\s*\[[A-Z0-9_-]+\]/g, '').replace(/\.whisper/i, '').replace(/\.\w+$/, '').trim();
    if (!name) return '';
    if (!_logColorCache[name]) {
        _logColorCache[name] = _logColorPalette[_logColorIdx % _logColorPalette.length];
        _logColorIdx++;
    }
    return _logColorCache[name];
}

function timeAgo(dateStr) {
    if (!dateStr) return '';
    const date = new Date(dateStr);
    const now = new Date();
    const diff = (now - date) / 1000;
    if (diff < 60) return 'just now';
    if (diff < 3600) return Math.floor(diff / 60) + 'm ago';
    if (diff < 86400) return Math.floor(diff / 3600) + 'h ago';
    return Math.floor(diff / 86400) + 'd ago';
}

function formatDate(dateStr) {
    if (!dateStr) return '';
    if (dateStr.length === 8) {
        // YYYYMMDD format
        return dateStr.substring(0, 4) + '-' + dateStr.substring(4, 6) + '-' + dateStr.substring(6, 8);
    }
    return dateStr;
}

// --- Polling for active downloads ---
function startPolling() {
    if (pollInterval) return;
    pollInterval = setInterval(() => {
        const queueTab = document.getElementById('tab-queue');
        // Don't reload if user has checkboxes selected
        const anyChecked = document.querySelectorAll('.queue-item-checkbox:checked').length > 0;
        if (queueTab.classList.contains('active') && !anyChecked) {
            loadQueue();
        }
    }, 3000);
}

// --- Init ---
startPolling();
// Load settings FIRST (sets _aiClippingEnabled), then channels
api('/api/settings').then(s => {
    toggleClipsTab(s.show_clips === '1');
    const aiEnabled = s.ai_clipping_enabled === '1';
    document.getElementById('download-ai-clip-group').style.display = aiEnabled ? '' : 'none';
    toggleAiQueueTab(aiEnabled);
    document.getElementById('download-clip-count').value = s.default_clip_count || 3;
    document.getElementById('download-clip-min').value = s.default_clip_min || 15;
    document.getElementById('download-clip-max').value = s.default_clip_max || 60;
    window._aiClippingEnabled = aiEnabled;
    window._sleepBetweenDownloads = parseFloat(s.sleep_between_downloads) || 0;
    loadChannels();
}).catch(() => { loadChannels(); });

// Poll AI Queue tab when visible
setInterval(() => {
    const aiTab = document.getElementById('tab-ai-queue');
    if (aiTab && aiTab.classList.contains('active')) {
        loadAiStatus();
    }
}, 5000);
