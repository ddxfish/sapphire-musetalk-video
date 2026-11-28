// Her video avatar in a page: one module behind the sidebar panel and the app page.
// Her picture and voice come through core's avatar feed door (shared/face-player.js);
// this is the frame round it: Watch, the status line, a tap on her face to stop her,
// and her tags when no voice carries them.
import { createFacePlayer } from '/static/shared/face-player.js';
import * as eventBus from '/static/core/event-bus.js';

export const BASE = '/api/plugin/vidavatar';
export const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || '';
const TEXT_TAG_HOLD_MS = 600;   // a tag read off her text waits this long for her voice to claim the turn
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

export async function api(path, opts = {}) {
    const r = await fetch(`${BASE}/${path}`, { ...opts, headers: { 'X-CSRF-Token': csrf(), ...(opts.headers || {}) } });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.error || j.detail || `HTTP ${r.status}`);
    return j;
}

export function cue(track, mode = 'once') {
    return api('cue', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ track, mode }) });
}

export function words(s) {
    if (s.status === 'offline' || s.status === 'error') return s.error || s.status;
    if (s.status !== 'ready') return `${s.status}${s.phase ? `: ${s.phase}` : ''}`;
    if (s.seat) return s.seat;
    if (!s.chat_persona) return 'This chat has no persona, so there are no clips to show.';
    if (!(s.names || []).length && !s.readers) return `No clips for ${s.chat_persona} yet. Make some under Apps > Avatar Video.`;
    const prep = s.prep?.waiting ? ` · prep ${s.prep.waiting}` : s.prep?.left ? ` · learning ${s.prep.left} clip${s.prep.left > 1 ? 's' : ''}` : '';
    const lips = s.lips === 'off' ? 'lips off' : s.lips_ready === false ? 'her lips wait for free video memory' : `lips ${s.lips}`;
    const speed = s.speed ? ` · last reply ${s.speed.x_realtime}x real time` : '';
    return `${s.chat_persona} · ${lips}${prep}${speed}`;
}

export function mount(root, { big = false } = {}) {
    root.innerHTML = `
        <div style="display:flex;flex-direction:column;gap:var(--space-sm,8px);align-items:center;">
            <div class="va-stage" style="position:relative;${big ? 'height:min(78vh,900px);' : 'width:100%;'}aspect-ratio:9/16;background:#000;border-radius:var(--radius-md,8px);overflow:hidden;">
                <canvas class="va-canvas" style="position:absolute;inset:0;width:100%;height:100%;"></canvas>
                <div class="va-hush" hidden style="position:absolute;top:3%;right:5%;width:1.6em;height:1.6em;border-radius:4px;background:rgba(0,0,0,.55);color:#fff;font-size:${big ? '20px' : '12px'};line-height:1.6em;text-align:center;pointer-events:none;">&#9632;</div>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;justify-content:center;">
                <button class="va-watch btn">&#9654; Watch</button>
                <button class="va-retry btn" hidden title="Start the service again: a failed download resumes where it stopped">&#8635; Retry</button>
            </div>
            <div class="va-status" style="font-size:var(--font-sm,12px);color:var(--text-muted);text-align:center;"></div>
        </div>`;
    const $ = s => root.querySelector(s);
    const canvas = $('.va-canvas'), stage = $('.va-stage'), btn = $('.va-watch'), status = $('.va-status');
    let watching = false, line = '', talking = false, gone = '';
    const show = () => { status.textContent = talking ? 'speaking: tap her to stop her' : gone || line; };
    const player = createFacePlayer(canvas, {
        onTalk: t => {
            talking = t;
            $('.va-hush').hidden = !t;
            canvas.style.cursor = t ? 'pointer' : '';
            show();
        },
        onShape: (w, h) => { stage.style.aspectRatio = `${w}/${h}`; },
        onGone: why => { gone = why ? `Her picture stopped: ${why}.` : ''; show(); },
    });
    canvas.onclick = () => { if (talking) player.hush(); };

    async function tick() {
        if (document.hidden || !root.isConnected || !canvas.offsetParent) return;
        try {
            const s = await api('status');
            $('.va-retry').hidden = !['error', 'offline'].includes(s.status);
            line = words(s);
            if (s.readers) gone = '';
        } catch { line = 'status unavailable'; }
        show();
    }
    tick();
    const poll = setInterval(tick, 3000);

    async function watch() {
        watching = true;
        gone = '';
        btn.innerHTML = '&#9632; Stop watching';
        try { await player.start(); }
        catch (e) { if (e.name !== 'AbortError') { gone = `stream error: ${esc(e.message)}`; show(); } }
        unwatch();
    }
    function unwatch() {
        if (!watching) return;
        watching = false;
        player.stop();
        btn.innerHTML = '&#9654; Watch';
        canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height);
    }
    btn.onclick = () => (watching ? unwatch() : watch());
    $('.va-retry').onclick = async () => {
        $('.va-retry').hidden = true;
        status.textContent = 'starting again...';
        await api('restart', { method: 'POST' }).catch(() => {});
        tick();
    };

    // Her tags with no voice to carry them: a reply with her voice off, or a tag the user typed
    // (core fires those when its own switch allows). With a voice, the service gets the same tag
    // with her words and plays it as she says it; `avatar_voice` says a voice has this turn.
    let turnAt = 0, voiceAt = -1;
    const unsubs = [
        eventBus.on(eventBus.Events.AI_TYPING_START, d => { if (!d?.foreign) turnAt = performance.now(); }),
        eventBus.on('avatar_voice', () => { voiceAt = performance.now(); }),
        eventBus.on('avatar_animate', d => {
            const { track, mode, source } = d || {};
            if (!track || !watching) return;                  // the tab that shows her is the one that asks
            if (source !== 'text') return void cue(track, mode).catch(() => {});
            setTimeout(() => { if (watching && voiceAt < turnAt) cue(track, mode).catch(() => {}); }, TEXT_TAG_HOLD_MS);
        }),
    ];

    // Only while seen: a collapsed panel or a scrolled-away picture lets the service rest.
    const seen = new IntersectionObserver(([e]) => { if (!e.isIntersecting) unwatch(); });
    seen.observe(canvas);

    return () => { unwatch(); clearInterval(poll); seen.disconnect(); unsubs.forEach(u => { try { u?.(); } catch {} }); };
}
