let versionMap = {};        // MC version string → data version int
let reverseVersionMap = {}; // data version int → MC version string
let downloadedVersions = new Set();
let servers = [];           // configured servers, from /api/servers
let running = [];           // live and recently-finished processes, from /api/running (kept fresh over SSE)
let saves = [];             // saves of the server shown in the server page
let currentServer = null;   // the server shown in the server page, or null on the main view
let consoleSessionId = null;
let consolePollTimer = null;
let consoleLineCount = 0;
let sessionsLoaded = false;

const MINECRAFT_PORTS = [25565, 25566, 25567, 25568, 25569];
const LIVE_STATUSES = ['running', 'stopping', 'saving'];

// ── Utilities ──────────────────────────────────────────────────────

function showError(msg) {
    document.getElementById('error-message').textContent = msg;
    document.getElementById('error-banner').classList.add('visible');
}

function clearError() {
    document.getElementById('error-banner').classList.remove('visible');
}

async function apiErrorDetail(r) {
    try { return (await r.json()).detail ?? `Server error (${r.status})`; }
    catch { return `Server error (${r.status})`; }
}

function escapeHtml(s) {
    return String(s)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

// Wrap a JS value for safe embedding inside a double-quoted HTML attribute.
function jsAttr(v) { return escapeHtml(JSON.stringify(v)); }

function postJson(url, body, method = 'POST') {
    return fetch(url, {method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
}

function fmtUptime(s) {
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = Math.floor(s % 60);
    if (h > 0) return `${h}h ${m}m`;
    if (m > 0) return `${m}m ${sec}s`;
    return `${sec}s`;
}

function formatSessionDate(s) {
    const m = s.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2})-(\d{2})-(\d{2})$/);
    if (!m) return s;
    const d = new Date(+m[1], +m[2]-1, +m[3], +m[4], +m[5], +m[6]);
    return d.toLocaleString(undefined, {month:'short', day:'numeric', year:'numeric', hour:'2-digit', minute:'2-digit'});
}

function joinAddress(port) {
    const host = window.location.hostname;
    return port === 25565 ? host : `${host}:${port}`;
}

function versionLabel(s) {
    const v = reverseVersionMap[s.version] || String(s.version);
    const loader = s.mod_loader && s.mod_loader !== 'vanilla' ? ` · ${s.mod_loader} ${s.mod_loader_version}` : '';
    return v + loader;
}

function loaderDisplayName(loader) {
    return loader === 'neoforge' ? 'NeoForge' : loader.charAt(0).toUpperCase() + loader.slice(1);
}

function serverUrl(name, suffix = '') {
    return `/api/servers/${encodeURIComponent(name)}${suffix}`;
}

function filestashUrl(name) {
    const parts = window.location.hostname.split('.');
    return `https://filestash.${parts.slice(1).join('.')}/files/app_data/${parts[0]}/servers/${encodeURIComponent(name)}/`;
}

// The process entry for a server: the live one if any, else a crashed or just-finished one still on display.
function sessionFor(name) {
    return running.find(r => r.server === name && LIVE_STATUSES.includes(r.status))
        || running.find(r => r.server === name);
}

function liveFor(name) {
    return running.find(r => r.server === name && LIVE_STATUSES.includes(r.status));
}

// ── Tabs ───────────────────────────────────────────────────────────

function switchTab(name) {
    document.querySelectorAll('.tab').forEach(t => t.classList.remove('active'));
    document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
    document.querySelector(`.tab[data-tab="${name}"]`).classList.add('active');
    document.getElementById(`tab-${name}`).classList.add('active');
    if (name === 'sessions' && !sessionsLoaded) {
        sessionsLoaded = true;
        loadSessions();
    }
}

// ── Versions ───────────────────────────────────────────────────────

async function loadVersionMap() {
    const r = await fetch('/api/versions/map');
    if (!r.ok) return;
    versionMap = await r.json();
    for (const [str, int] of Object.entries(versionMap)) {
        reverseVersionMap[int] = str;
    }
}

async function loadAvailableVersions() {
    const snapshots = document.getElementById('available-snapshots').checked;
    const r = await fetch(`/api/versions?snapshots=${snapshots}`);
    const container = document.getElementById('available-tags');
    if (!r.ok) {
        showError(await apiErrorDetail(r));
        container.innerHTML = '<span class="tag-empty">Unavailable</span>';
        return;
    }
    const versions = await r.json();
    container.innerHTML = versions.length
        ? versions.map(v => `<span class="tag">${v}</span>`).join('')
        : '<span class="tag-empty">None available</span>';
}

async function loadDownloadedVersions() {
    const r = await fetch('/api/versions/downloaded');
    if (!r.ok) return;
    const versions = await r.json();
    downloadedVersions = new Set(versions);
    const container = document.getElementById('downloaded-tags');
    container.innerHTML = versions.length
        ? versions.map(v => `<span class="tag">${v}</span>`).join('')
        : '<span class="tag-empty">None downloaded yet</span>';
}

async function loadDownloadedJavaVersions() {
    const r = await fetch('/api/java/downloaded');
    if (!r.ok) return;
    const versions = await r.json();
    const container = document.getElementById('downloaded-java-tags');
    container.innerHTML = versions.length
        ? versions.map(v => `<span class="tag">Java ${v}</span>`).join('')
        : '<span class="tag-empty">None downloaded yet</span>';
}

// Fill a <select> with Minecraft versions, then (for modded) the matching loader versions.
async function fillVersionSelect(sel, snapshots) {
    const r = await fetch(`/api/versions?snapshots=${snapshots}`);
    if (!r.ok) {
        showError(await apiErrorDetail(r));
        sel.innerHTML = '<option disabled selected>Unavailable</option>';
        return false;
    }
    const versions = await r.json();
    sel.innerHTML = versions.map(v => `<option value="${v}">${v}</option>`).join('');
    return true;
}

async function fillLoaderVersionSelect(sel, loader, mcVersion) {
    if (!mcVersion) {
        sel.innerHTML = '<option disabled selected>Select MC version first</option>';
        return;
    }
    sel.innerHTML = '<option disabled selected>Loading…</option>';
    const r = await fetch(`/api/modloader/versions?loader=${encodeURIComponent(loader)}&mc_version=${encodeURIComponent(mcVersion)}`);
    if (!r.ok) {
        sel.innerHTML = '<option disabled selected>Error loading versions</option>';
        return;
    }
    const versions = await r.json();
    sel.innerHTML = versions.length
        ? versions.map(v => `<option value="${v}">${v}</option>`).join('')
        : '<option disabled selected>Not available for this MC version</option>';
}

function selectHasValue(sel) {
    return Boolean(sel.value) && !sel.options[sel.selectedIndex]?.disabled;
}

// ── Server list ────────────────────────────────────────────────────

async function loadServers() {
    const r = await fetch('/api/servers');
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    servers = await r.json();
    renderServerList();
    if (currentServer) {
        const updated = servers.find(s => s.name === currentServer.name);
        if (updated) { currentServer = updated; renderServerHeader(); }
    }
}

async function refreshRunning() {
    const r = await fetch('/api/running');
    if (!r.ok) return;
    running = await r.json();
    renderServerList();
    updateServerView();
}

function renderServerList() {
    const list = document.getElementById('server-list');
    if (!servers.length) {
        list.innerHTML = '<div class="empty">No servers yet. Create one with “+ New server”.</div>';
        return;
    }
    list.innerHTML = servers.map(renderServerCard).join('');
}

function statusBadge(status) {
    const labels = {running: 'Running', stopping: 'Stopping…', saving: 'Saving…', saved: 'Stopped', crashed: 'Crashed'};
    const cls = status === 'running' ? 'badge running' : status === 'crashed' ? 'badge crashed' : 'badge';
    return `<span class="${cls}">${labels[status] || 'Stopped'}</span>`;
}

function renderServerCard(s) {
    const r = sessionFor(s.name);
    const status = r ? r.status : 'stopped';
    const cardClass = status === 'running' ? ' running' : status === 'crashed' ? ' crashed' : '';
    const n = jsAttr(s.name);
    let detail = `${escapeHtml(versionLabel(s))} &middot; port ${s.port}`;
    if (r) detail += ` &middot; save <b>${escapeHtml(r.save)}</b> &middot; session #${r.session_id}`;
    const join = status === 'running' ? `
        <div style="display:flex;align-items:center;gap:6px">
            <span class="server-join">join at: ${escapeHtml(joinAddress(s.port))}</span>
            <button onclick="event.stopPropagation(); copyAddress(this, ${s.port})" style="padding:2px 7px;font-size:0.75rem">Copy</button>
        </div>` : '';
    let actions = '';
    if (status === 'running') actions = `<button class="btn-stop" onclick="event.stopPropagation(); stopSession(${r.session_id})">Stop</button>`;
    else if (status === 'crashed') actions = `<button onclick="event.stopPropagation(); dismissSession(${r.session_id})">Dismiss</button>`;
    else if (LIVE_STATUSES.includes(status)) actions = '<span class="spinner"></span>';
    return `
    <div class="server-card clickable${cardClass}" onclick="openServer(${n})">
        <div class="server-meta">
            <div class="server-title">${escapeHtml(s.name)}</div>
            <div class="server-detail">${detail}</div>
            ${join}
        </div>
        <div style="display:flex;align-items:center;gap:8px">
            ${statusBadge(status)}
            ${actions}
            <button onclick="event.stopPropagation(); openServer(${n})">Open</button>
        </div>
    </div>`;
}

function _fallbackCopy(text) {
    const el = document.createElement('textarea');
    el.value = text;
    el.style.cssText = 'position:fixed;top:0;left:0;opacity:0;pointer-events:none';
    document.body.appendChild(el);
    el.select();
    try { document.execCommand('copy'); } catch {}
    document.body.removeChild(el);
}

function copyAddress(btn, port) {
    const text = joinAddress(port);
    const done = () => {
        btn.textContent = 'Copied!';
        setTimeout(() => { btn.textContent = 'Copy'; }, 1500);
    };
    if (navigator.clipboard) {
        navigator.clipboard.writeText(text).then(done).catch(() => { _fallbackCopy(text); done(); });
    } else {
        _fallbackCopy(text);
        done();
    }
}

async function stopSession(sessionId) {
    clearError();
    const r = await fetch(`/api/running/${sessionId}/stop`, {method: 'POST'});
    // 404 means the process is already gone — nothing to do.
    if (!r.ok && r.status !== 404) showError(await apiErrorDetail(r));
    // SSE delivers the status transitions.
}

async function dismissSession(sessionId) {
    clearError();
    const r = await fetch(`/api/running/${sessionId}/dismiss`, {method: 'POST'});
    if (!r.ok) showError(await apiErrorDetail(r));
}

// ── New server form ────────────────────────────────────────────────

async function loadNewServerVersions() {
    const ok = await fillVersionSelect(
        document.getElementById('new-server-version'), document.getElementById('new-server-snapshots').checked);
    if (ok && document.getElementById('new-server-loader').value !== 'vanilla') await loadLoaderVersions();
    updateCreateBtn();
}

function onMcVersionChange() {
    if (document.getElementById('new-server-loader').value !== 'vanilla') loadLoaderVersions();
}

async function onLoaderChange() {
    const loader = document.getElementById('new-server-loader').value;
    document.getElementById('loader-version-row').style.display = loader === 'vanilla' ? 'none' : '';
    if (loader !== 'vanilla') await loadLoaderVersions();
    updateCreateBtn();
}

async function loadLoaderVersions() {
    const loader = document.getElementById('new-server-loader').value;
    const mcSel = document.getElementById('new-server-version');
    updateCreateBtn();
    await fillLoaderVersionSelect(
        document.getElementById('new-server-loader-version'), loader, selectHasValue(mcSel) ? mcSel.value : '');
    updateCreateBtn();
}

function populatePortSelect() {
    const usedPorts = new Set(servers.map(s => s.port));
    const available = MINECRAFT_PORTS.filter(p => !usedPorts.has(p));
    const sel = document.getElementById('new-server-port');
    sel.innerHTML = available.length
        ? available.map(p => `<option value="${p}">${p}</option>`).join('')
        : '<option disabled selected value="">No ports available</option>';
    updateCreateBtn();
}

function updateCreateBtn() {
    const loader = document.getElementById('new-server-loader').value;
    const loaderOk = loader === 'vanilla' || selectHasValue(document.getElementById('new-server-loader-version'));
    document.getElementById('create-btn').disabled =
        !document.getElementById('eula-accept').checked
        || !document.getElementById('new-server-port').value
        || !selectHasValue(document.getElementById('new-server-version'))
        || !loaderOk;
}

function toggleNewServer() {
    const form = document.getElementById('new-server-form');
    const open = form.classList.toggle('open');
    if (open) {
        populatePortSelect();
        document.getElementById('new-server-name').focus();
    } else {
        document.getElementById('new-server-name').value = '';
        document.getElementById('eula-accept').checked = false;
        document.getElementById('new-server-loader').value = 'vanilla';
        document.getElementById('loader-version-row').style.display = 'none';
        updateCreateBtn();
    }
}

async function createServer() {
    const name = document.getElementById('new-server-name').value.trim();
    const version = document.getElementById('new-server-version').value;
    const port = parseInt(document.getElementById('new-server-port').value);
    const loader = document.getElementById('new-server-loader').value;
    const loaderVersion = loader !== 'vanilla' ? document.getElementById('new-server-loader-version').value : '';
    if (!name || !version || !port || !document.getElementById('eula-accept').checked) return;
    if (loader !== 'vanilla' && !loaderVersion) return;
    clearError();

    const versionInt = versionMap[version];
    if (versionInt === undefined) { showError(`Version "${version}" is not in the supported version map.`); return; }

    const downloadParts = [];
    if (!downloadedVersions.has(version)) downloadParts.push(version);
    const javaR = await fetch(`/api/java/required?mc_version=${encodeURIComponent(version)}`);
    if (javaR.ok) {
        const j = await javaR.json();
        if (!j.downloaded) downloadParts.push(`Java ${j.java_version}`);
    }
    if (loader !== 'vanilla') downloadParts.push(`${loaderDisplayName(loader)} ${loaderVersion}`);

    const indicator = document.getElementById('download-indicator');
    const createBtn = document.getElementById('create-btn');
    const cancelBtn = document.getElementById('cancel-btn');
    indicator.classList.add('visible');
    document.getElementById('download-status-text').textContent = downloadParts.length
        ? `Downloading ${downloadParts.join(', ')}… (this may take a few minutes)`
        : 'Creating server…';
    createBtn.disabled = true;
    cancelBtn.disabled = true;

    const r = await postJson('/api/servers', {name, version: versionInt, port, mod_loader: loader, mod_loader_version: loaderVersion});

    indicator.classList.remove('visible');
    createBtn.disabled = false;
    cancelBtn.disabled = false;

    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    toggleNewServer();
    await Promise.all([loadServers(), loadDownloadedVersions(), loadDownloadedJavaVersions()]);
    openServer(name);
}

// ── Server page ────────────────────────────────────────────────────

async function openServer(name) {
    const s = servers.find(x => x.name === name);
    if (!s) return;
    clearError();
    currentServer = s;
    saves = [];
    document.getElementById('saves-list').innerHTML = '<div class="empty">Loading…</div>';
    document.getElementById('import-save-form').classList.remove('open');
    document.getElementById('change-jar-form').classList.remove('open');
    document.getElementById('main-view').style.display = 'none';
    document.getElementById('server-view').style.display = '';
    window.scrollTo(0, 0);
    renderServerHeader();
    updateConsole();
    await Promise.all([loadSaves(), loadLaunchSettings(), loadServerSettings()]);
}

function closeServer() {
    clearError();
    detachConsole();
    currentServer = null;
    document.getElementById('server-view').style.display = 'none';
    document.getElementById('main-view').style.display = '';
    renderServerList();
}

// Re-render the parts of the server page that depend on process state (called on every SSE update).
function updateServerView() {
    if (!currentServer) return;
    renderServerHeader();
    renderSaves();
    updateConsole();
}

function renderServerHeader() {
    const s = currentServer;
    const r = sessionFor(s.name);
    const status = r ? r.status : 'stopped';
    document.getElementById('server-title').textContent = s.name;
    document.getElementById('server-meta').textContent = `${versionLabel(s)} · port ${s.port}`;
    document.getElementById('server-badge').outerHTML = statusBadge(status).replace('<span', '<span id="server-badge"');
    document.getElementById('server-stop-btn').style.display = status === 'running' ? '' : 'none';
    document.getElementById('server-dismiss-btn').style.display = status === 'crashed' ? '' : 'none';
    document.getElementById('delete-server-btn').disabled = Boolean(liveFor(s.name));

    document.getElementById('current-jar-label').textContent = versionLabel(s);
    document.getElementById('file-browser-link').href = filestashUrl(s.name);
    const modsLink = document.getElementById('mods-folder-link');
    modsLink.href = `${filestashUrl(s.name)}mods/`;
    modsLink.style.display = s.mod_loader && s.mod_loader !== 'vanilla' ? '' : 'none';
}

async function stopCurrentServer() {
    const r = liveFor(currentServer.name);
    if (r) await stopSession(r.session_id);
}

async function dismissCurrentServer() {
    const r = sessionFor(currentServer.name);
    if (r && r.status === 'crashed') await dismissSession(r.session_id);
}

async function deleteCurrentServer() {
    const name = currentServer.name;
    if (!confirm(`Delete server “${name}” and all of its saves? This cannot be undone.`)) return;
    clearError();
    const r = await fetch(serverUrl(name), {method: 'DELETE'});
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    closeServer();
    await loadServers();
}

// ── Console (live session on the server page) ──────────────────────

function updateConsole() {
    const section = document.getElementById('console-section');
    const r = sessionFor(currentServer.name);
    if (!r) {
        detachConsole();
        section.style.display = 'none';
        return;
    }
    section.style.display = '';
    if (consoleSessionId !== r.session_id) attachConsole(r);
    const accepting = r.status === 'running';
    document.getElementById('cmd-input').disabled = !accepting;
    document.getElementById('cmd-send-btn').disabled = !accepting;
    if (!accepting && consolePollTimer !== null) {
        clearInterval(consolePollTimer);
        consolePollTimer = null;
        pollConsoleLogs(); // pick up the last lines, eg the crash or the save-on-stop
    }
}

function attachConsole(r) {
    detachConsole();
    consoleSessionId = r.session_id;
    consoleLineCount = 0;
    document.getElementById('terminal').textContent = '';
    document.getElementById('stat-save').textContent = r.save;
    document.getElementById('stat-address').textContent = joinAddress(r.port);
    for (const id of ['stat-cpu', 'stat-ram', 'stat-uptime']) document.getElementById(id).textContent = '—';
    pollConsoleOnce();
    consolePollTimer = setInterval(pollConsoleOnce, 1000);
}

function detachConsole() {
    consoleSessionId = null;
    if (consolePollTimer !== null) clearInterval(consolePollTimer);
    consolePollTimer = null;
}

async function pollConsoleOnce() {
    if (consoleSessionId === null) return;
    await Promise.all([pollConsoleLogs(), pollConsoleStats()]);
}

async function pollConsoleLogs() {
    const sid = consoleSessionId;
    if (sid === null) return;
    const r = await fetch(`/api/running/${sid}/logs`);
    if (consoleSessionId !== sid || !r.ok) return;
    const lines = await r.json();
    const terminal = document.getElementById('terminal');
    if (lines.length < consoleLineCount) {
        // Server-side buffer wrapped — re-render from scratch.
        terminal.textContent = lines.join('\n');
        consoleLineCount = lines.length;
        terminal.scrollTop = terminal.scrollHeight;
        return;
    }
    if (lines.length === consoleLineCount) return;
    const atBottom = terminal.scrollTop + terminal.clientHeight >= terminal.scrollHeight - 4;
    terminal.appendChild(document.createTextNode((consoleLineCount > 0 ? '\n' : '') + lines.slice(consoleLineCount).join('\n')));
    consoleLineCount = lines.length;
    if (atBottom) terminal.scrollTop = terminal.scrollHeight;
}

async function pollConsoleStats() {
    const sid = consoleSessionId;
    if (sid === null) return;
    const r = await fetch(`/api/running/${sid}/stats`);
    if (consoleSessionId !== sid) return;
    if (r.status === 404) { refreshRunning(); return; }
    if (!r.ok || r.status === 204) return; // present but no psutil data yet
    const s = await r.json();
    document.getElementById('stat-cpu').textContent = `${s.cpu_percent.toFixed(1)}%`;
    document.getElementById('stat-ram').textContent = `${s.memory_mb.toFixed(0)} MB`;
    document.getElementById('stat-uptime').textContent = fmtUptime(s.uptime_seconds);
}

async function sendCommand() {
    const input = document.getElementById('cmd-input');
    const cmd = input.value.trim();
    if (!cmd || consoleSessionId === null) return;
    input.value = '';
    const r = await postJson(`/api/running/${consoleSessionId}/command`, {command: cmd});
    if (!r.ok) showError(await apiErrorDetail(r));
    else await pollConsoleLogs();
}

// ── Saves ──────────────────────────────────────────────────────────

async function loadSaves() {
    const r = await fetch(serverUrl(currentServer.name, '/saves'));
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    saves = await r.json();
    renderSaves();
}

function renderSaves() {
    const list = document.getElementById('saves-list');
    if (!saves.length) {
        list.innerHTML = '<div class="empty">No saves yet. Add one below, then start it.</div>';
        return;
    }
    const live = liveFor(currentServer.name);
    const n = jsAttr(currentServer.name);
    list.innerHTML = saves.map(s => {
        const isLive = live && live.save === s.name;
        const notes = [];
        if (isLive) notes.push(statusBadge(live.status));
        else if (s.name === currentServer.last_save) notes.push('<span class="badge">last started</span>');
        if (!s.generated) notes.push('<span class="save-note">new — the world is generated on first start</span>');
        return `
        <div class="save-row${isLive ? ' running' : ''}">
            <div><span class="save-name">${escapeHtml(s.name)}</span> ${notes.join(' ')}</div>
            <div style="display:flex;gap:8px">
                <button class="btn-primary" onclick="startSave(${jsAttr(s.name)})" ${live ? 'disabled' : ''}>Start</button>
                <button onclick="deleteSave(${jsAttr(s.name)})" ${live ? 'disabled' : ''}>Delete</button>
            </div>
        </div>`;
    }).join('');
}

async function startSave(save) {
    clearError();
    document.querySelectorAll('#saves-list button').forEach(b => { b.disabled = true; });
    const r = await postJson(serverUrl(currentServer.name, '/start'), {save});
    if (!r.ok) { showError(await apiErrorDetail(r)); renderSaves(); return; }
    currentServer.last_save = save;
    await refreshRunning();
    window.scrollTo(0, 0);
}

async function addSave() {
    const input = document.getElementById('new-save-name');
    const name = input.value.trim();
    if (!name) return;
    clearError();
    const r = await postJson(serverUrl(currentServer.name, '/saves'), {name});
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    input.value = '';
    await loadSaves();
}

async function deleteSave(save) {
    if (!confirm(`Delete save “${save}”? This permanently removes that world's files.`)) return;
    clearError();
    const r = await fetch(serverUrl(currentServer.name, `/saves/${encodeURIComponent(save)}`), {method: 'DELETE'});
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    await loadSaves();
}

function toggleImportSave() {
    const form = document.getElementById('import-save-form');
    const open = form.classList.toggle('open');
    if (open) {
        document.getElementById('import-save-name').focus();
    } else {
        document.getElementById('import-save-name').value = '';
        document.getElementById('import-save-file').value = '';
    }
    updateImportBtn();
}

function updateImportBtn() {
    const name = document.getElementById('import-save-name').value.trim();
    const file = document.getElementById('import-save-file').files[0];
    document.getElementById('import-btn').disabled = !name || !file;
}

async function importSave() {
    const name = document.getElementById('import-save-name').value.trim();
    const file = document.getElementById('import-save-file').files[0];
    if (!name || !file) return;
    clearError();
    const formData = new FormData();
    formData.append('file', file);
    formData.append('name', name);

    const indicator = document.getElementById('import-indicator');
    const importBtn = document.getElementById('import-btn');
    indicator.classList.add('visible');
    document.getElementById('import-status-text').textContent = `Importing ${file.name}…`;
    importBtn.disabled = true;

    const r = await fetch(serverUrl(currentServer.name, '/saves/import'), {method: 'POST', body: formData});
    indicator.classList.remove('visible');
    importBtn.disabled = false;
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    toggleImportSave();
    await loadSaves();
}

// ── Launch settings ────────────────────────────────────────────────

async function loadLaunchSettings() {
    const r = await fetch(serverUrl(currentServer.name, '/launch-settings'));
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    const ls = await r.json();
    document.getElementById('ls-mem').value = ls.memory_mb;
    document.getElementById('ls-preset').value = ls.flags_preset;
    document.getElementById('ls-jvm').value = ls.jvm_args;
    onPresetChange();
}

function onPresetChange() {
    const custom = document.getElementById('ls-preset').value === 'custom';
    document.getElementById('ls-custom-row').style.display = custom ? '' : 'none';
}

async function saveLaunchSettings() {
    clearError();
    const body = {
        memory_mb: parseInt(document.getElementById('ls-mem').value),
        flags_preset: document.getElementById('ls-preset').value,
        jvm_args: document.getElementById('ls-jvm').value,
    };
    if (!(body.memory_mb > 0)) { showError('Memory must be a positive number of MB'); return; }
    const btn = document.getElementById('ls-save-btn');
    btn.disabled = true;
    const r = await postJson(serverUrl(currentServer.name, '/launch-settings'), body);
    btn.disabled = false;
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    Object.assign(currentServer, body);
    btn.textContent = 'Saved!';
    setTimeout(() => { btn.textContent = 'Save launch settings'; }, 2000);
}

// ── Server settings (server.properties) ────────────────────────────

async function loadServerSettings() {
    const r = await fetch(serverUrl(currentServer.name, '/config'));
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    const cfg = await r.json();
    document.getElementById('cfg-motd').value = cfg['motd'] ?? '';
    document.getElementById('cfg-max-players').value = cfg['max-players'] ?? '20';
    document.getElementById('cfg-difficulty').value = cfg['difficulty'] ?? 'easy';
    document.getElementById('cfg-gamemode').value = cfg['gamemode'] ?? 'survival';
    document.getElementById('cfg-view-distance').value = cfg['view-distance'] ?? '10';
    document.getElementById('cfg-sim-distance').value = cfg['simulation-distance'] ?? '10';
    document.getElementById('cfg-spawn-protection').value = cfg['spawn-protection'] ?? '16';
    document.getElementById('cfg-pvp').checked = cfg['pvp'] !== 'false';
    document.getElementById('cfg-allow-flight').checked = cfg['allow-flight'] === 'true';
    document.getElementById('cfg-allow-nether').checked = cfg['allow-nether'] !== 'false';
}

async function saveServerSettings() {
    clearError();
    const cfg = {
        'motd': document.getElementById('cfg-motd').value,
        'max-players': document.getElementById('cfg-max-players').value,
        'difficulty': document.getElementById('cfg-difficulty').value,
        'gamemode': document.getElementById('cfg-gamemode').value,
        'view-distance': document.getElementById('cfg-view-distance').value,
        'simulation-distance': document.getElementById('cfg-sim-distance').value,
        'spawn-protection': document.getElementById('cfg-spawn-protection').value,
        'pvp': document.getElementById('cfg-pvp').checked ? 'true' : 'false',
        'allow-flight': document.getElementById('cfg-allow-flight').checked ? 'true' : 'false',
        'allow-nether': document.getElementById('cfg-allow-nether').checked ? 'true' : 'false',
    };
    const btn = document.getElementById('cfg-save-btn');
    btn.disabled = true;
    const r = await postJson(serverUrl(currentServer.name, '/config'), cfg);
    btn.disabled = false;
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    btn.textContent = 'Saved!';
    setTimeout(() => { btn.textContent = 'Save server settings'; }, 2000);
}

// ── Version and mod loader ─────────────────────────────────────────

function toggleJarForm() {
    const form = document.getElementById('change-jar-form');
    if (form.classList.toggle('open')) loadJarVersions();
}

async function loadJarVersions() {
    const ok = await fillVersionSelect(document.getElementById('jar-version'), document.getElementById('jar-snapshots').checked);
    if (ok && document.getElementById('jar-loader').value !== 'vanilla') await loadJarLoaderVersions();
    updateJarApplyBtn();
}

function onJarMcVersionChange() {
    if (document.getElementById('jar-loader').value !== 'vanilla') loadJarLoaderVersions();
    updateJarApplyBtn();
}

async function onJarLoaderChange() {
    const loader = document.getElementById('jar-loader').value;
    document.getElementById('jar-loader-version-row').style.display = loader === 'vanilla' ? 'none' : '';
    if (loader !== 'vanilla') await loadJarLoaderVersions();
    updateJarApplyBtn();
}

async function loadJarLoaderVersions() {
    const mcSel = document.getElementById('jar-version');
    updateJarApplyBtn();
    await fillLoaderVersionSelect(
        document.getElementById('jar-loader-version'), document.getElementById('jar-loader').value,
        selectHasValue(mcSel) ? mcSel.value : '');
    updateJarApplyBtn();
}

function updateJarApplyBtn() {
    const loader = document.getElementById('jar-loader').value;
    const loaderOk = loader === 'vanilla' || selectHasValue(document.getElementById('jar-loader-version'));
    document.getElementById('jar-apply-btn').disabled = !selectHasValue(document.getElementById('jar-version')) || !loaderOk;
}

async function applyJarChange() {
    const mcVersion = document.getElementById('jar-version').value;
    const loader = document.getElementById('jar-loader').value;
    const loaderVersion = loader !== 'vanilla' ? document.getElementById('jar-loader-version').value : '';
    if (!mcVersion || (loader !== 'vanilla' && !loaderVersion)) return;
    const versionInt = versionMap[mcVersion];
    if (versionInt === undefined) { showError(`Version "${mcVersion}" not in version map.`); return; }
    clearError();

    const indicator = document.getElementById('jar-download-indicator');
    const applyBtn = document.getElementById('jar-apply-btn');
    const loaderLabel = loader === 'vanilla' ? '' : ` + ${loaderDisplayName(loader)} ${loaderVersion}`;
    indicator.classList.add('visible');
    document.getElementById('jar-download-status-text').textContent =
        `Updating to ${mcVersion}${loaderLabel}… (this may take a few minutes)`;
    applyBtn.disabled = true;

    const r = await postJson(serverUrl(currentServer.name, '/jar'),
        {version: versionInt, mod_loader: loader, mod_loader_version: loaderVersion});
    indicator.classList.remove('visible');
    applyBtn.disabled = false;
    if (!r.ok) { showError(await apiErrorDetail(r)); return; }
    document.getElementById('change-jar-form').classList.remove('open');
    await Promise.all([loadServers(), loadDownloadedVersions(), loadDownloadedJavaVersions()]);
}

// ── Past sessions ──────────────────────────────────────────────────

async function loadSessions() {
    const r = await fetch('/api/sessions');
    if (!r.ok) return;
    const groups = await r.json();
    const container = document.getElementById('sessions-list');
    if (!groups.length) {
        container.innerHTML = '<div class="empty">No past sessions.</div>';
        return;
    }
    container.innerHTML = groups.map(g => `
        <div class="sessions-world">
            <div class="sessions-world-name">${escapeHtml(g.server)}</div>
            ${g.sessions.map(s => `
                <div class="session-row">
                    <span class="session-label">
                        #${s.session_id} &nbsp;·&nbsp; ${escapeHtml(formatSessionDate(s.started_at))}
                    </span>
                    <button onclick="openSessionLog(${jsAttr(g.server)}, ${s.session_id}, ${jsAttr(s.started_at)})">View</button>
                </div>
            `).join('')}
        </div>
    `).join('');
}

async function openSessionLog(server, sessionId, startedAt) {
    document.getElementById('session-server-name').textContent = server;
    document.getElementById('session-server-display').textContent = server;
    document.getElementById('session-num').textContent = sessionId;
    document.getElementById('session-date').textContent = formatSessionDate(startedAt);
    document.getElementById('session-terminal').textContent = 'Loading…';
    document.getElementById('main-view').style.display = 'none';
    document.getElementById('session-view').style.display = '';

    const r = await fetch(`/api/sessions/log?server=${encodeURIComponent(server)}&session_id=${sessionId}`);
    const t = document.getElementById('session-terminal');
    if (!r.ok) {
        t.textContent = await apiErrorDetail(r);
        return;
    }
    const lines = await r.json();
    t.textContent = lines.join('\n');
    t.scrollTop = t.scrollHeight;
}

function closeSession() {
    document.getElementById('session-view').style.display = 'none';
    document.getElementById('main-view').style.display = '';
    loadSessions();
}

// ── Init ───────────────────────────────────────────────────────────

loadVersionMap().then(() => Promise.all([loadServers(), refreshRunning()]));
loadNewServerVersions();
loadAvailableVersions();
loadDownloadedVersions();
loadDownloadedJavaVersions();

const _runningEvents = new EventSource('/api/running/events');
_runningEvents.onmessage = (e) => {
    running = JSON.parse(e.data);
    renderServerList();
    updateServerView();
    // A server that just finished saving no longer shows a process; refresh last_save and friends.
};
_runningEvents.onerror = (e) => console.warn('[SSE] connection error', e);
