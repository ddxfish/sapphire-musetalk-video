// Avatar Video panel (Settings > Plugins > Avatar Video): how she is drawn, and the technical
// side of how her clips are made: the workflows, the words round every action, the AI judge,
// and her clip files. Her picture, her list of animations and making them are the Apps page.
// The five settings at the top ride the global Save. The rest belongs to one persona and is
// saved when it is changed.
import { registerPluginSettings } from '/static/shared/plugin-registry.js';
import pluginsAPI from '/static/shared/plugins-api.js';
import { api, cue, csrf, BASE } from '/plugin-web/vidavatar/viewer.js';

const DEFAULTS = { lips: 'fast', detail: 'medium', persona: '', models_dir: '', port: 5023 };
const LIPS = [['off', 'Off: her clips and her voice, no lip sync, no GPU'], ['fast', 'Fast: tiny decoder, about 2 GB of video memory'], ['sharp', 'Sharp: stock decoder, about 3 GB']];
const DETAIL = [['full', 'Full: her mouth redrawn every frame'], ['medium', 'Medium: every 2nd frame, the ones between blended'], ['light', 'Light: every 3rd frame']];
const BATCH = 12;
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const json = (method, body) => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
const opts = (list, value) => list.map(([v, l]) => `<option value="${esc(v)}"${v === value ? ' selected' : ''}>${esc(l)}</option>`).join('');
const live = new WeakMap();       // container -> its poll, so a second render stops the first

function styles() {
    if (document.getElementById('vav-styles')) return;
    const style = document.createElement('style');
    style.id = 'vav-styles';
    style.textContent = `
        .vav { display:flex; flex-direction:column; gap:14px; }
        .vav label.f { display:flex; flex-direction:column; gap:4px; font-size:13px; font-weight:500; color:var(--text); }
        .vav input[type=text], .vav input[type=number], .vav select, .vav textarea {
            padding:7px 10px; border:1px solid var(--border); border-radius:var(--radius-md,6px);
            background:var(--input-bg,var(--bg-secondary,#1a1a1a)); color:var(--text); font-size:13px; min-width:0; font-family:inherit; }
        .vav select option { background:var(--input-bg,var(--bg-secondary,#1a1a1a)); color:var(--text); }
        .vav-hint { font-size:11px; color:var(--text-muted); line-height:1.5; font-weight:400; }
        .vav-warn { font-size:12px; color:var(--warning,#e0a030); line-height:1.5; }
        .vav-section { border-top:1px solid var(--border); padding-top:14px; display:flex; flex-direction:column; gap:10px; }
        .vav-title { font-size:14px; font-weight:600; color:var(--text); }
        .vav-line { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
        .vav-two { display:grid; grid-template-columns:1fr 1fr; gap:12px; }
        .vav-btn { padding:6px 12px; border:1px solid var(--border); border-radius:var(--radius-md,6px);
            background:var(--bg-tertiary); color:var(--text); cursor:pointer; font-size:13px; white-space:nowrap; }
        .vav-btn:hover { background:var(--bg-hover); }
        .vav-clip { display:flex; gap:8px; align-items:center; padding:5px 8px; border:1px solid var(--border); border-radius:var(--radius-md,6px); }
    `;
    document.head.appendChild(style);
}

function render(container, settings) {
    const s = { ...DEFAULTS, ...(settings || {}) };
    live.get(container)?.();
    container.innerHTML = `
        <div class="vav">
            <div class="vav-two">
                <label class="f">Lips <select id="vav-lips">${opts(LIPS, s.lips)}</select>
                    <span class="vav-hint">Her mouth is painted onto each clip as she speaks. Fast and Sharp look alike at a full-body face size; Sharp takes about three times the GPU. Saving restarts the service.</span></label>
                <label class="f">Lip detail <select id="vav-detail">${opts(DETAIL, s.detail)}</select>
                    <span class="vav-hint">How often her mouth is redrawn. Her body always plays at the clip's full frame rate.</span></label>
            </div>
            <div class="vav-two">
                <label class="f">Persona <input type="text" id="vav-persona" value="${esc(s.persona)}" placeholder="follow the chat">
                    <span class="vav-hint">Empty: the clips of the persona in the chat she speaks in. A persona's name pins that one.</span></label>
                <details><summary class="vav-hint" style="cursor:pointer;">Advanced</summary>
                    <label class="f">Models folder <input type="text" id="vav-models" value="${esc(s.models_dir)}" placeholder="user/models/vidavatar"></label>
                    <label class="f">Service port <input type="number" id="vav-port" value="${esc(s.port)}"></label>
                </details>
            </div>

            <div class="vav-section">
                <div class="vav-line">
                    <span class="vav-title">Making her clips</span>
                    <label>whose: <select class="vav-who"></select></label>
                    <button type="button" class="vav-btn vav-open">Open Apps &gt; Avatar Video</button>
                </div>
                <div class="vav-hint">Her picture, her list of animations, Generate and the thumbs are on the Apps page. Below is what it works with, per persona, saved as you change it. None of it has to be set first: the Apps page uses the first workflow that fits.</div>
                <div class="vav-warn vav-say"></div>
            </div>

            <div class="vav-section">
                <div class="vav-title">Workflows</div>
                <div class="vav-two">
                    <label class="f">Her clips <select class="vav-flow"></select><span class="vav-hint vav-flow-words"></span></label>
                    <label class="f">The picture of her in a new position <select class="vav-flow-still"></select>
                        <span class="vav-hint">An image workflow that edits a picture. For an animation with a loop inside (sitting, say) it makes the still of her there, from her own picture; her clips are then pinned to it, which is what keeps her face hers.</span></label>
                </div>
                <label class="f">With no such image workflow: the clip that takes her there <select class="vav-flow-one"></select>
                    <span class="vav-hint">A video workflow that takes one picture. Its end is pinned to nothing, so her face can drift and the camera can move in; the checks say so when it does.</span></label>
                <div class="vav-hint">These come from the ComfyUI plugin (Settings &gt; Plugins &gt; ComfyUI): upload a video workflow there, or run it once in ComfyUI and import the last run. None ships with this plugin.</div>
            </div>

            <div class="vav-section">
                <div class="vav-title">The words round every action</div>
                <label class="f">Every animation (<code>{action}</code> is the row's own words)<textarea class="vav-frame" rows="3"></textarea></label>
                <label class="f">A clip that takes her into a position, or out of it (it does not come back to where it began)<textarea class="vav-frame-to" rows="3"></textarea></label>
                <label class="f">The picture of her in a new position (for the image workflow)<textarea class="vav-frame-still" rows="3"></textarea></label>
            </div>

            <div class="vav-section">
                <div class="vav-title">AI judge</div>
                <label class="f"><select class="vav-judge"></select>
                    <span class="vav-hint">Used when "Let the AI rate them first" is on, on the Apps page: after the measured checks, this model looks at eight stills of each clip. The stills are sent to it, so pick a local model to keep them on this computer.</span></label>
            </div>

            <div class="vav-section">
                <div class="vav-line">
                    <span class="vav-title">Her clip files</span>
                    <button type="button" class="vav-btn vav-add">Add clips of your own</button>
                    <input class="vav-files" type="file" accept="video/mp4,video/webm,video/quicktime,.mkv" multiple hidden>
                    <span class="vav-hint vav-lib-note"></span>
                </div>
                <div class="vav-hint">What she has, accepted on the Apps page or added here by hand. A file's name is the animation's name: <code>wave.mp4</code> is hers to call as <code>&lt;&lt;avatar: wave&gt;&gt;</code>. <code>wave_2.mp4</code> is another take. <code>idle.mp4</code>, <code>idle_2.mp4</code> are what she does when nothing is called.</div>
                <div class="vav-clips" style="display:flex;flex-direction:column;gap:5px;"></div>
            </div>
        </div>`;
    const $ = q => container.querySelector(q);
    const say = e => { $('.vav-say').textContent = e?.message || String(e || ''); };
    let who = '', st = null, judges = [], drawn = {}, busy = false;

    const focused = el => el.contains(document.activeElement) && /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    async function send(path, o) {
        say('');
        try { show(await api(path, o)); return true; } catch (e) { say(e); return false; }
    }

    function show(v) {
        st = v;
        const setup = JSON.stringify([v.workflow, v.workflow_one, v.workflow_still, v.frame, v.frame_to, v.frame_still, v.judge, v.workflows, v.stills, v.using, judges]);
        if (setup !== drawn.setup && !focused(container)) {
            drawn.setup = setup;
            const flows = v.workflows || [];
            const pick = (list, value, none) => `<option value="">${none}</option>` + list.map(w =>
                `<option value="${esc(w.name)}"${w.name === value ? ' selected' : ''}${w.usable ? '' : ' disabled'}>${esc(w.name)}</option>`).join('');
            const auto = name => flows.length ? (name ? `automatic: ${name}` : 'none that fits is installed') : 'none installed';
            $('.vav-flow').innerHTML = pick(flows, v.workflow, auto(v.using?.[0]));
            $('.vav-flow-one').innerHTML = pick(flows.filter(w => w.slots === 1), v.workflow_one, auto(v.using?.[1]));
            $('.vav-flow-still').innerHTML = pick(v.stills || [], v.workflow_still, (v.stills || []).length ? `automatic: ${v.using?.[2] || ''}` : 'none installed');
            $('.vav-frame-still').value = v.frame_still;
            $('.vav-flow-words').textContent = flows.find(w => w.name === (v.workflow || v.using?.[0]))?.words || '';
            $('.vav-frame').value = v.frame;
            $('.vav-frame-to').value = v.frame_to;
            $('.vav-judge').innerHTML = `<option value="">none: the measured checks alone</option>` + judges.map(([k, n]) =>
                `<option value="${esc(k)}"${k === v.judge ? ' selected' : ''}>${esc(n)}</option>`).join('')
                + (v.judge && !judges.some(([k]) => k === v.judge) ? `<option value="${esc(v.judge)}" selected>${esc(v.judge)} (not enabled)</option>` : '');
        }
    }

    async function library() {
        let lib;
        try { lib = await api(`library?persona=${encodeURIComponent(who)}`); } catch (e) { return; }
        const prep = lib.prep || {};
        if (!busy) {
            $('.vav-lib-note').textContent = lib.offline ? 'The service is not running: clips are listed, not checked.'
                : prep.waiting ? `Learning clips is ${prep.waiting}.`
                : prep.left ? `Learning ${prep.left} clip${prep.left > 1 ? 's' : ''}${prep.clip ? ` (${prep.clip} now)` : ''}...`
                : lib.clips.length ? `${lib.clips.length} clips, ${lib.names.length} animations she can call${lib.idle ? '' : ' · no idle clip yet'}` : 'No clips yet.';
        }
        const key = JSON.stringify([lib.clips, lib.offline]);
        if (key === drawn.lib) return;
        drawn.lib = key;
        $('.vav-clips').innerHTML = lib.clips.map(c => `
            <div class="vav-clip">
                <button type="button" class="vav-btn vav-play" data-name="${esc(c.group || c.name)}" title="Play it now" ${c.idle ? 'disabled' : ''}>&#9654;</button>
                <div style="flex:1;min-width:0;">
                    <div><b>${esc(c.name)}</b>${c.idle ? ' <span class="vav-hint">her rest</span>' : c.group && c.group !== c.name ? ` <span class="vav-hint">a take of ${esc(c.group)}</span>` : ''}
                        <span class="vav-hint">${c.from && c.to && (c.from !== 'home' || c.to !== 'home') ? `${esc(c.from)} &rarr; ${esc(c.to)} · ` : ''}${c.seconds ? `${c.seconds} s` : ''}${c.prepped ? '' : lib.offline ? '' : ' · not learned yet'}${c.talkable != null ? ` · lips on ${Math.round(c.talkable * 100)}% of it` : ''}</span></div>
                    ${(c.badges || []).map(b => `<div class="vav-warn">${esc(b)}</div>`).join('')}
                </div>
                <button type="button" class="vav-btn vav-del" data-name="${esc(c.name)}" title="Remove this clip">&#10005;</button>
            </div>`).join('');
    }

    async function refresh() {
        if (!who || !container.isConnected || container.offsetParent === null) return;
        try { show(await api(`maker?persona=${encodeURIComponent(who)}`)); } catch (e) { say(e); }
        library();
    }

    $('.vav-who').onchange = e => { who = e.target.value; drawn = {}; refresh(); };
    $('.vav-open').onclick = () => { window.location.hash = '#apps/vidavatar'; };
    const setup = change => { document.activeElement?.blur?.(); drawn.setup = ''; return send('maker', json('PUT', { persona: who, ...change })); };
    $('.vav-flow').onchange = e => setup({ workflow: e.target.value });
    $('.vav-flow-one').onchange = e => setup({ workflow_one: e.target.value });
    $('.vav-flow-still').onchange = e => setup({ workflow_still: e.target.value });
    $('.vav-frame-still').onchange = e => setup({ frame_still: e.target.value });
    $('.vav-frame').onchange = e => setup({ frame: e.target.value });
    $('.vav-frame-to').onchange = e => setup({ frame_to: e.target.value });
    $('.vav-judge').onchange = e => setup({ judge: e.target.value });
    $('.vav-clips').onclick = async e => {
        const play = e.target.closest('.vav-play'), del = e.target.closest('.vav-del');
        if (play) cue(play.dataset.name).catch(say);
        if (del && confirm(`Remove the clip "${del.dataset.name}" from her library?`)) {
            await api(`clips/${encodeURIComponent(who)}/${encodeURIComponent(del.dataset.name)}`, { method: 'DELETE' }).catch(say);
            drawn.lib = '';
            library();
        }
    };
    $('.vav-add').onclick = () => $('.vav-files').click();
    $('.vav-files').onchange = async e => {
        const files = [...e.target.files], note = $('.vav-lib-note');
        e.target.value = '';
        if (!files.length || !who) return;
        busy = true;
        let added = 0, skipped = [];
        try {
            for (let i = 0; i < files.length; i += BATCH) {
                note.textContent = `Sending ${Math.min(i + BATCH, files.length)} of ${files.length}...`;
                const form = new FormData();
                form.append('persona', who);
                files.slice(i, i + BATCH).forEach(f => form.append('files', f, f.name));
                const r = await fetch(`${BASE}/upload`, { method: 'POST', headers: { 'X-CSRF-Token': csrf() }, body: form });
                const j = await r.json().catch(() => ({}));
                if (!r.ok) throw new Error(j.error || j.detail || `HTTP ${r.status}`);
                added += (j.added || []).length;
                skipped = skipped.concat(j.skipped || []);
            }
            note.textContent = `${added} added` + (skipped.length ? `, ${skipped.length} left out (${skipped.slice(0, 3).map(x => `${x.name}: ${x.why}`).join('; ')})` : '');
        } catch (err) { note.textContent = `Upload stopped: ${err.message}`; }
        setTimeout(() => { busy = false; }, 6000);
        library();
    };

    api('status').then(s2 => {
        const all = s2.personas || [];
        who = (s2.chat_persona && all.find(p => p.toLowerCase() === s2.chat_persona)) || all[0] || '';
        $('.vav-who').innerHTML = all.map(p => `<option${p === who ? ' selected' : ''}>${esc(p)}</option>`).join('');
        refresh();
    }).catch(say);
    fetch('/api/llm/providers').then(r => r.ok ? r.json() : {}).then(d => {
        judges = (d.providers || []).filter(p => p.enabled).map(p => [p.key, (p.display_name || p.key) + (p.supports_images ? ' \u{1F441}' : '')]);
        if (st) show(st);
    }).catch(() => {});
    const poll = setInterval(refresh, 4000);
    live.set(container, () => clearInterval(poll));
}

function getSettings(container) {
    const out = {}, q = id => container.querySelector(id);       // only what is on the page: the host's Save is live before this paints
    if (q('#vav-lips')) out.lips = q('#vav-lips').value;
    if (q('#vav-detail')) out.detail = q('#vav-detail').value;
    if (q('#vav-persona')) out.persona = q('#vav-persona').value.trim();
    if (q('#vav-models')) out.models_dir = q('#vav-models').value.trim();
    const port = q('#vav-port') ? parseInt(q('#vav-port').value, 10) : NaN;
    if (Number.isFinite(port) && port > 0) out.port = port;
    return out;
}

export default {
    name: 'vidavatar',
    init() {
        styles();
        registerPluginSettings({
            id: 'vidavatar',
            name: 'Avatar Video',
            icon: '\u{1F39E}\u{FE0F}',
            helpText: 'Her video avatar: how her lips are painted, and the workflows, wording, AI judge and clip files behind Apps > Avatar Video.',
            render,
            load: () => pluginsAPI.getSettings('vidavatar'),
            save: settings => pluginsAPI.saveSettings('vidavatar', settings),
            getSettings,
        });
    },
    destroy() {},
};
