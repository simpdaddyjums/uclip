// --- State ---
let currentFilter = 'all';
let pollInterval = null;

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
                    <div class="channel-controls">
                        <label>
                            <input type="checkbox" ${ch.auto_download_new ? 'checked' : ''}
                                onchange="updateChannel(${ch.id}, 'auto_download_new', this.checked)">
                            Auto-download new
                        </label>
                        <label>
                            <input type="checkbox" ${ch.download_backlog ? 'checked' : ''}
                                onchange="updateChannel(${ch.id}, 'download_backlog', this.checked)">
                            Download all videos
                        </label>
                        <label>
                            <input type="checkbox" ${ch.include_streams ? 'checked' : ''}
                                onchange="updateChannel(${ch.id}, 'include_streams', this.checked)">
                            Include streams
                        </label>
                        <div class="channel-quality">
                            <span>Quality:</span>
                            <select onchange="updateChannel(${ch.id}, 'quality', this.value)">
                                <option value="" ${!ch.quality ? 'selected' : ''}>Default</option>
                                <option value="best" ${ch.quality === 'best' ? 'selected' : ''}>Best</option>
                                <option value="1080p" ${ch.quality === '1080p' ? 'selected' : ''}>1080p</option>
                                <option value="720p" ${ch.quality === '720p' ? 'selected' : ''}>720p</option>
                                <option value="480p" ${ch.quality === '480p' ? 'selected' : ''}>480p</option>
                                <option value="audio" ${ch.quality === 'audio' ? 'selected' : ''}>Audio</option>
                            </select>
                        </div>
                        <div class="channel-quality">
                            <span>Auto-delete:</span>
                            <select onchange="updateChannel(${ch.id}, 'auto_delete_days', this.value)">
                                <option value="0" ${!ch.auto_delete_days ? 'selected' : ''}>Never</option>
                                <option value="7" ${ch.auto_delete_days === 7 ? 'selected' : ''}>7 days</option>
                                <option value="14" ${ch.auto_delete_days === 14 ? 'selected' : ''}>14 days</option>
                                <option value="30" ${ch.auto_delete_days === 30 ? 'selected' : ''}>30 days</option>
                                <option value="60" ${ch.auto_delete_days === 60 ? 'selected' : ''}>60 days</option>
                                <option value="90" ${ch.auto_delete_days === 90 ? 'selected' : ''}>90 days</option>
                                <option value="180" ${ch.auto_delete_days === 180 ? 'selected' : ''}>180 days</option>
                                <option value="365" ${ch.auto_delete_days === 365 ? 'selected' : ''}>1 year</option>
                            </select>
                        </div>
                        <div class="channel-quality">
                            <span>Auto-tag:</span>
                            <input type="text" class="tag-input-channel" value="${esc(ch.auto_tags || '')}"
                                placeholder="e.g. HIGHLIGHT"
                                onchange="updateChannel(${ch.id}, 'auto_tags', this.value)"
                                title="Comma-separated tags applied to all new downloads from this channel">
                        </div>
                        ${window._aiClippingEnabled ? `
                        <div class="channel-clip-controls">
                            <label>
                                <input type="checkbox" ${ch.auto_clip ? 'checked' : ''}
                                    onchange="updateChannel(${ch.id}, 'auto_clip', this.checked)">
                                AI Clip
                            </label>
                            ${ch.auto_clip ? `
                            <div class="channel-quality">
                                <span>Clips:</span>
                                <input type="number" min="1" max="10" value="${ch.clip_count || 3}" class="input-xs"
                                    onchange="updateChannel(${ch.id}, 'clip_count', this.value)">
                            </div>
                            <div class="channel-quality">
                                <span>Min sec:</span>
                                <input type="number" min="1" max="300" value="${ch.clip_min_sec || 15}" class="input-xs"
                                    onchange="updateChannel(${ch.id}, 'clip_min_sec', this.value)">
                            </div>
                            <div class="channel-quality">
                                <span>Max sec:</span>
                                <input type="number" min="1" max="300" value="${ch.clip_max_sec || 60}" class="input-xs"
                                    onchange="updateChannel(${ch.id}, 'clip_max_sec', this.value)">
                            </div>
                            ` : ''}
                        </div>
                        ` : ''}
                    </div>
                </div>
                <div class="channel-actions">
                    <button class="btn btn-sm" onclick="checkChannel(${ch.id})" title="Check for new videos">Scan</button>
                    <button class="btn btn-sm btn-danger" onclick="removeChannel(${ch.id})" title="Remove channel">Remove</button>
                </div>
            </div>
        `).join('');
    } catch (e) {
        list.innerHTML = `<div class="empty-state">Error loading channels: ${esc(e.message)}</div>`;
    }
}

async function updateChannel(id, field, value) {
    try {
        await api(`/api/channels/${id}`, { method: 'PUT', body: { [field]: value } });
        // Reload channels when toggling auto_clip so the options appear/disappear
        if (field === 'auto_clip') loadChannels();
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

async function checkChannel(id) {
    toast('Scanning channel for videos...', 'info');
    try {
        const result = await api(`/api/channels/${id}/check`, { method: 'POST' });
        toast(`Found ${result.videos_found} videos, ${result.queued} new queued`, 'success');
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

    if (!url) {
        toast('Enter a YouTube URL', 'error');
        return;
    }

    try {
        const result = await api('/api/download', { method: 'POST', body: { url, quality, priority, tags } });
        toast(`Queued: ${result.title}${result.errors && result.errors.length ? ` (${result.errors.length} failed)` : ''}`, 'success');
        document.getElementById('download-url').value = '';
        document.getElementById('download-tags').value = '';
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

    toast('Downloading to browser... this may take a moment', 'info');
    try {
        const res = await fetch('/api/download/direct', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ url, quality }),
        });
        if (!res.ok) {
            const err = await res.json();
            throw new Error(err.error || 'Download failed');
        }
        // Trigger browser download from the response
        const blob = await res.blob();
        const disposition = res.headers.get('Content-Disposition') || '';
        const match = disposition.match(/filename="?(.+?)"?$/);
        const filename = match ? match[1] : 'video.mp4';
        const a = document.createElement('a');
        a.href = URL.createObjectURL(blob);
        a.download = filename;
        a.click();
        URL.revokeObjectURL(a.href);
        toast('Download started', 'success');
        document.getElementById('download-url').value = '';
    } catch (e) {
        toast(e.message, 'error');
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
        const downloads = await api(`/api/downloads${params}`);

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
                        ${dl.has_transcript ? '<span class="transcript-badge">Transcript</span>' : ''}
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
                        <div style="margin-top:6px;display:flex;gap:4px">
                            <a class="btn btn-sm" href="/api/downloads/${dl.id}/file" download>Save video</a>
                            ${dl.has_transcript ? `<a class="btn btn-sm" href="/api/downloads/${dl.id}/transcript" download>Save transcript</a>` : ''}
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
        const clips = await api(`/api/clips?sort=${sort}&order=${order}`);
        if (clips.length === 0) {
            list.innerHTML = '<div class="empty-state">No clips yet. Tag videos with [CLIP] and the Claude integration will generate them.</div>';
            return;
        }

        list.innerHTML = clips.map((clip, idx) => `
            <div class="clip-card">
                <div class="clip-card-thumb" data-clip-idx="${idx}">
                    <img src="/api/clips/thumbnail?path=${encodeURIComponent(clip.path)}" alt="" class="clip-thumb-img" onerror="this.style.display='none'">
                    <div class="clip-play-overlay">
                        <svg width="40" height="40" viewBox="0 0 40 40" fill="none">
                            <circle cx="20" cy="20" r="20" fill="rgba(0,0,0,0.5)"/>
                            <polygon points="16,12 16,28 30,20" fill="white"/>
                        </svg>
                    </div>
                </div>
                <div class="clip-card-info">
                    <div class="clip-card-title">${esc(clip.title)}</div>
                    <div class="clip-card-meta">
                        ${esc(clip.channel)}${clip.video_title ? ' &middot; ' + esc(clip.video_title) : ''}
                    </div>
                    <div class="clip-card-meta">
                        ${formatFileSize(clip.size)} &middot; ${timeAgo(clip.created)}
                    </div>
                    <div class="clip-card-actions">
                        <a class="btn btn-sm" href="/api/clips/play?path=${encodeURIComponent(clip.path)}" download="${esc(clip.filename)}">Save</a>
                        <button class="btn btn-sm btn-danger" data-clip-del-idx="${idx}">Delete</button>
                    </div>
                </div>
            </div>
        `).join('');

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
    } catch (e) {
        list.innerHTML = `<div class="empty-state">Error: ${esc(e.message)}</div>`;
    }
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
    if (e.key === 'Escape') closeClipPlayer();
});

function formatFileSize(bytes) {
    if (bytes < 1024) return bytes + ' B';
    if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
    return (bytes / 1048576).toFixed(1) + ' MB';
}

// --- Settings ---
function toggleClipsTab(show) {
    document.getElementById('clips-tab').style.display = show ? '' : 'none';
}

function toggleAiClipping() {
    const enabled = document.getElementById('settings-ai-clipping').checked;
    document.getElementById('ai-clipping-defaults').style.display = enabled ? '' : 'none';
    // Show/hide AI clip controls on download tab and channel cards
    document.getElementById('download-ai-clip-group').style.display = enabled ? '' : 'none';
    // Reload channels to show/hide clip controls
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
        document.getElementById('settings-sleep-randomize').checked = settings.sleep_randomize === '1';
        document.getElementById('settings-show-clips').checked = settings.show_clips === '1';
        document.getElementById('settings-ai-clipping').checked = settings.ai_clipping_enabled === '1';
        document.getElementById('settings-clip-count').value = settings.default_clip_count || 3;
        document.getElementById('settings-clip-min').value = settings.default_clip_min || 15;
        document.getElementById('settings-clip-max').value = settings.default_clip_max || 60;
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
                default_clip_count: parseInt(document.getElementById('settings-clip-count').value) || 3,
                default_clip_min: parseInt(document.getElementById('settings-clip-min').value) || 15,
                default_clip_max: parseInt(document.getElementById('settings-clip-max').value) || 60,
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
        if (queueTab.classList.contains('active')) {
            loadQueue();
        }
    }, 3000);
}

// --- Init ---
loadChannels();
startPolling();
// Load settings on init to show/hide clips tab and AI clipping
api('/api/settings').then(s => {
    toggleClipsTab(s.show_clips === '1');
    const aiEnabled = s.ai_clipping_enabled === '1';
    document.getElementById('download-ai-clip-group').style.display = aiEnabled ? '' : 'none';
    // Prefill download clip options from global defaults
    document.getElementById('download-clip-count').value = s.default_clip_count || 3;
    document.getElementById('download-clip-min').value = s.default_clip_min || 15;
    document.getElementById('download-clip-max').value = s.default_clip_max || 60;
    window._aiClippingEnabled = aiEnabled;
}).catch(() => {});
