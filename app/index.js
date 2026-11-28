// Avatar Video (Apps): make a persona's animations.
//   pick the persona -> her full-body picture (or the ask to upload one)
//   -> the list of her animations, each with its status -> Generate all
//   -> the left pane shows the earliest clip nobody has rated: thumbs up accepts it, thumbs
//      down makes it again -> its row in the list turns to Accepted.
// Click any made clip's name to watch it on the left out of turn, and rate it from there.
// An animation with "loop inside" ticked is three clips, shown in a second row beneath it:
// the way in (the row itself), the loop she stays in, and the way out.
// maker.py does the work and keeps the state; this page shows it and sends the thumbs.
// The workflows, the words round every action, the AI judge and her clip files are in
// Settings > Plugins > Avatar Video; none of them has to be touched first.
import { api, csrf, BASE } from '/plugin-web/vidavatar/viewer.js';
import { switchView } from '/static/core/router.js';

const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const json = (method, body) => ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
const muted = 'color:var(--text-muted);font-size:var(--font-sm,12px);';
const warn = 'color:var(--warning,#e0a030);font-size:var(--font-sm,12px);';
const box = 'border:1px solid var(--border,#333);border-radius:var(--radius-md,8px);';
const GREEN = 'var(--success,#4caf50)', AMBER = 'var(--warning,#e0a030)', RED = 'var(--error,#ef5350)', GREY = 'var(--text-muted,#888)';

// A row's status, in the words of the list: [word, colour, what it means]
function status(r) {
    if (r.state === 'kept') return r.seen === false ? ['Accepted by AI', GREEN, 'In her library. It waits for your look on the left.'] : ['Accepted', GREEN, 'In her library.'];
    if (r.state === 'review') return ['Pending', AMBER, 'Made. It waits for your thumb on the left.'];
    if (r.state === 'review' && r.still) return ['Picture: rate it', AMBER, 'The picture of her in this position is made. It waits for your thumb on the left.'];
    if (r.state === 'rendering') return ['Generating', AMBER, `Being made now${r.tries > 1 ? ` (take ${r.tries})` : ''}.`];
    if (r.state === 'checking') return ['Checking', AMBER, 'Made. Being measured.'];
    if (r.state === 'queued') return ['Queued', AMBER, r.last ? `Being made again: ${r.last}` : 'Waiting its turn.'];
    if (r.state === 'failed') return ['Failed', RED, r.error || 'It could not be made.'];
    if (r.state === 'dropped') return ['Skipped', GREY, 'You skipped this one: it is not made, and Generate all leaves it out. The arrow makes it after all.'];
    if (r.has) return ['Accepted', GREEN, 'A clip of this name is already in her library.'];
    if (r.needs) return [`After ${r.needs}`, r.asked ? AMBER : GREY, `It starts where "${r.needs}" ends: it is made as soon as "${r.needs}" is accepted.`];
    return ['Missing', GREY, 'Not made yet.'];
}

export function render(container) {
    container.innerHTML = `
        <style>@keyframes av-pulse { 0%, 100% { opacity: 1; } 50% { opacity: .55; } } .av-banner.on { animation: av-pulse 1.6s ease-in-out infinite; }</style>
        <div style="padding:20px 24px;display:flex;flex-direction:column;gap:14px;">
            <div style="display:flex;gap:12px;align-items:baseline;flex-wrap:wrap;">
                <b style="font-size:1.4em;">Avatar Video</b>
                <label>Persona <select class="av-persona"></select></label>
                <span class="av-note" style="${warn}"></span>
            </div>
            <div style="display:flex;gap:24px;align-items:flex-start;flex-wrap:wrap;">
                <div style="width:min(400px,100%);position:sticky;top:12px;display:flex;flex-direction:column;gap:8px;">
                    <div class="av-banner" style="display:none;padding:8px 12px;border-radius:var(--radius-md,8px);background:var(--warning,#e0a030);color:#111;font-weight:700;"></div>
                    <div class="av-left"></div>
                </div>
                <div style="flex:1;min-width:360px;max-width:1040px;display:flex;flex-direction:column;gap:10px;">
                    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                        <button class="btn av-go" style="font-weight:700;">Generate all</button>
                        <button class="btn av-stop">Stop</button>
                        <label title="The measured checks decide, then the AI judge picked in the plugin's settings looks at stills of the clip. What they accept goes into her library at once and still waits on the left for your look."><input type="checkbox" class="av-auto"> Let the AI rate them first</label>
                        <label title="How long each clip is. Empty: the workflow's own length. A row's own box, in the list, wins for that row.">Seconds per clip <input type="number" class="av-secs" step="1" style="width:70px;"></label>
                        <span class="av-secs-words" style="${muted}"></span>
                    </div>
                    <div class="av-starter" style="display:none;padding:8px 12px;${box}"></div>
                    <div class="av-status" style="${muted}"></div>
                    <div class="av-counts"></div>
                    <div style="${muted}">Click a made clip's name to watch it on the left. Tick "loop inside" for an animation she should stay in (sitting): it becomes three clips, shown beneath it.</div>
                    <div class="av-rows" style="display:flex;flex-direction:column;gap:3px;"></div>
                    <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
                        <input class="av-new-name" placeholder="add one: name (moon_walk)" style="width:180px;">
                        <input class="av-new-action" placeholder="what she does: slides backward smoothly" style="flex:1;min-width:200px;">
                        <button class="btn av-add">Add</button>
                    </div>
                    <div style="${muted}">
                        <span class="av-using"></span>
                        <button class="btn av-settings" style="margin-left:6px;">Workflows, wording, AI judge, her clip files</button>
                    </div>
                </div>
            </div>
            <input class="av-file" type="file" accept="image/*" hidden>
        </div>`;
    const $ = s => container.querySelector(s);
    const left = $('.av-left'), rows = $('.av-rows'), note = $('.av-note');
    let persona = '', st = null, drawn = { left: '', rows: '' }, busy = false, at = 0;
    let saving = Promise.resolve();      // a row's words on their way to the server: a thumb waits for them
    let through = null;      // a position being played through
    let picked = null;       // a clip a person clicked to watch out of turn
    let waited = null;       // the clips that were waiting for a thumb at the last look (null: no look yet)
    const wanted = new Set(); // clips a person asked for one at a time: each is shown when it is made
    let installed = null;     // the shipped workflow, once it was installed from this page: {name, models}

    const say = e => { note.textContent = e?.message || String(e || ''); };
    const focused = el => el.contains(document.activeElement) && /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName);
    async function send(path, opts) {
        say('');
        try { show(await api(path, opts)); return true; } catch (e) { say(e); return false; }
    }
    const byName = (s, name) => s.rows.find(r => r.name === name);
    const makeable = r => ['new', 'failed', 'dropped'].includes(r.state) && !r.has;

    // One row of the list. `role` names a clip's part in an animation with a loop inside.
    function rowHtml(s, r, role, top) {
        const [word, colour, means] = status(r);
        const can = ['new', 'failed', 'dropped'].includes(r.state) && !r.needs;
        const redo = r.state === 'kept';
        const looped = r.from === 'home' && r.to !== 'home';
        const open = r.url ? 'class="av-open" style="cursor:pointer;' : 'style="';
        return `<div data-name="${esc(r.name)}" style="display:flex;gap:8px;align-items:center;padding:3px 8px;${box}${picked === r.name ? 'border-color:var(--accent-blue,#4a9eff);' : ''}">
            <span ${open}width:118px;font-size:var(--font-sm,12px);font-weight:600;color:${colour};white-space:nowrap;" title="${esc(means)}${r.url ? ' Click to watch it.' : ''}">${esc(word)}</span>
            <b ${open}width:130px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;${r.url ? 'text-decoration:underline dotted;' : ''}" title="${r.url ? 'Click to watch it on the left' : esc(r.name)}">${esc(r.name)}</b>
            ${role ? `<span style="${muted}width:74px;white-space:nowrap;">${esc(role)}</span>` : ''}
            <input class="av-action" value="${esc(r.action)}" title="What she does in it. Change it and the next take uses the new words." style="flex:1;min-width:120px;">
            <input class="av-row-secs" type="number" value="${esc(r.seconds || '')}" placeholder="${esc(s.seconds || s.length?.value || '')}" ${s.length ? '' : 'disabled'} title="Seconds, for this one only. Empty: the page's." style="width:56px;">
            ${top ? `<label style="${muted}white-space:nowrap;" title="Tick it for an animation she should STAY in until asked out (sitting, kneeling). It becomes three clips: the way in, the loop she stays in, and the way out."><input type="checkbox" class="av-loop" ${looped ? 'checked' : ''}> loop inside</label>` : ''}
            <button class="btn ${redo ? 'av-redo' : 'av-make'}" title="${redo ? 'Make it again. She keeps the clip she has until you accept a new one.' : 'Generate just this one'}" ${can || redo ? '' : 'disabled'}>${redo ? '&#8635;' : '&#9654;'}</button>
            ${top && looped || role === 'the loop' || role === 'the way out'
                ? `<button class="btn" disabled title="Part of a loop: untick 'loop inside' to take it apart">&#10005;</button>`
                : `<button class="btn av-del" title="Take this one off the list">&#10005;</button>`}
        </div>` + (r.state === 'failed' && r.error ? `<div style="${warn}padding:0 8px 4px 134px;">${esc(r.error)}</div>` : '');
    }

    // The second row beneath an animation with a loop inside: its other clips, and the buttons for all three.
    function subHtml(s, parent) {
        const pos = parent.to, mine = s.rows.filter(r => r.from === pos);
        const todo = [parent, ...mine].filter(makeable).length;
        const ready = partsOf(s, pos);
        const waiting = parent.state === 'review';          // the way in is made and needs a thumb before anything else can be
        const flight = ['queued', 'rendering', 'checking'].includes(parent.state);
        const next = waiting && parent.still ? `Next: thumbs up the picture of her in "${pos}". Her three clips are made to and from it, straight after.`
            : waiting ? `Next: thumbs up "${parent.name}". These are made from its last frame, straight after.`
            : flight ? `"${parent.name}" is being made. It comes up on the left for your thumb; these follow once you accept it.` : '';
        return `<div style="margin:0 0 6px 30px;padding:4px 0 4px 10px;border-left:2px solid var(--border,#333);display:flex;flex-direction:column;gap:3px;">
            ${mine.map(r => rowHtml(s, r, r.to === pos ? (/^idle/.test(r.name) ? 'the loop' : `while in it`) : r.to === 'home' ? 'the way out' : `into ${r.to}`, false)).join('')}
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                ${waiting ? `<button class="btn av-show" data-name="${esc(parent.name)}" style="font-weight:700;">Show ${parent.still ? 'the picture' : `"${esc(parent.name)}"`} to rate it</button>`
                    : todo && !flight ? `<button class="btn av-sub-go" data-pos="${esc(pos)}">&#9654; Generate ${todo === 1 ? 'the one that is missing' : `the ${todo} that are missing`}</button>` : ''}
                <button class="btn av-through" data-pos="${esc(pos)}" ${ready ? '' : 'disabled'} title="The way in, the loop twice, the way out, and round again">&#9654; Play all three in order</button>
                ${next ? `<span style="${warn}">${esc(next)}</span>` : ''}
            </div>
        </div>`;
    }

    function show(s) {
        st = s;
        const home = s.poses.find(p => p.name === 'home') || {};
        const n = { Accepted: 0, Missing: 0, Failed: 0, working: 0 };
        for (const r of s.rows) {
            const w = status(r)[0];
            if (w.startsWith('Accepted')) n.Accepted++;
            else if (w === 'Failed') n.Failed++;
            else if (['Generating', 'Checking', 'Queued'].includes(w)) n.working++;
            else if (w === 'Pending' || w === 'Picture: rate it') n.rate = (n.rate || 0) + 1;
            else if (w === 'Skipped') n.Skipped = (n.Skipped || 0) + 1;
            else n.Missing++;
        }
        $('.av-auto').checked = s.auto;
        const len = s.length, secs = $('.av-secs');
        if (document.activeElement !== secs) {
            secs.value = s.seconds || '';
            secs.placeholder = len ? len.value : '';
            secs.disabled = !len;
            if (len) { secs.min = len.min; secs.max = len.max; }
        }
        $('.av-secs-words').textContent = !len ? 'this workflow has no length to set'
            : `${len.min} to ${len.max} (its own: ${len.value}). Longer clips take more time and more video memory.`;
        $('.av-stop').disabled = !s.running;
        $('.av-go').disabled = !home.has;
        const banner = $('.av-banner'), now = s.now && byName(s, s.now.name);
        banner.style.display = s.now || s.running ? '' : 'none';
        banner.classList.toggle('on', !!(s.now || s.running));
        banner.textContent = s.now ? `${s.now.state === 'checking' ? 'Checking' : 'Generating'} "${s.now.name}"${now?.tries > 1 ? ` (take ${now.tries})` : ''}`
            + (s.queued ? ` · ${s.queued} more waiting` : '') + (s.now.state === 'checking' ? '' : ' · about 40 seconds for a 5 second clip')
            : s.running ? 'Starting...' : '';
        $('.av-status').textContent = !home.has ? 'Her picture comes first: add it on the left.'
            : s.now ? `${s.now.state === 'checking' ? 'Checking' : 'Generating'} ${s.now.name}` + (s.queued ? `, ${s.queued} more in the queue` : '')
            : s.running ? 'Starting...' : s.deck.length ? 'Clips are waiting on the left for your thumb.' : '';
        $('.av-counts').innerHTML = `<b>${s.rows.length} clips</b> <span style="${muted}">`
            + `<span style="color:${GREEN}">${n.Accepted} accepted</span> · <span style="color:${AMBER}">${s.deck.length} to rate</span>`
            + (n.working ? ` · ${n.working} in the works` : '') + ` · ${n.Missing} missing` + (n.Skipped ? ` · ${n.Skipped} skipped` : '') + (n.Failed ? ` · <span style="color:${RED}">${n.Failed} failed</span>` : '') + '</span>';
        $('.av-using').textContent = s.using?.[0] ? `Made with the workflow ${s.using[0]}` + (s.using[2] ? `; a new position's picture with ${s.using[2]}.` : '.') : 'No video workflow that starts from a picture is installed yet (Settings > Plugins > ComfyUI).';
        // No workflow with a first and a last frame is installed: the one that ships is offered. Once installed, what it needs stays up.
        const sb = $('.av-starter'), offer = s.starter ? 'offer:' + s.starter.name : installed ? 'done:' + installed.name : '';
        if (sb.dataset.is !== offer) {
            sb.dataset.is = offer;
            sb.style.display = offer ? '' : 'none';
            const files = m => `It needs these files in ComfyUI's models folders: <b>${m.models.map(esc).join('</b>, <b>')}</b>. The plugin's README says where each comes from.`;
            sb.innerHTML = s.starter ? `${s.using?.[0] ? 'No workflow with a first and a last frame is installed: her clips loop best with one.' : 'No video workflow is installed to make her clips with.'}
                    <button class="btn av-starter-go" style="margin:0 6px;font-weight:700;">Install the starter workflow (LTX-2.5)</button>
                    <div style="${muted}margin-top:4px;">${files(s.starter)}</div>`
                : installed ? `Installed the workflow "${esc(installed.name)}". <span style="${muted}">${files(installed)}</span>` : '';
        }
        if (s.note) note.textContent = s.note;
        if (picked && !byName(s, picked)?.url) picked = null;
        // A clip just came in for a thumb. What is on the left gives way to it unless it is itself still waiting for one:
        // an accepted clip being looked at again, or a play-through, was only being watched.
        const waiting = s.rows.filter(r => r.state === 'review').map(r => r.name);
        const came = waited ? waiting.filter(n => !waited.includes(n)) : [];
        waited = waiting;
        if (came.length) {
            const on = picked && byName(s, picked);
            const idle = through || !on || on.state !== 'review';
            const mine = came.find(n => wanted.has(n));       // the one a person asked for by itself comes before the queue's order
            came.forEach(n => wanted.delete(n));
            if (idle) {
                through = null;
                picked = mine || null;                        // else: the earliest one nobody has rated
                drawn.left = '';
            }
        }
        if (!through) drawLeft(s, home);
        const key = JSON.stringify([s.rows, s.seconds, s.length, picked]);
        if (key !== drawn.rows && !focused(rows)) {
            drawn.rows = key;
            const led = new Set(s.rows.filter(r => r.from === 'home' && r.to !== 'home').map(r => r.to));     // positions some animation leads into
            const tops = s.rows.filter(r => r.from === 'home' || !led.has(r.from));
            const loops = r => r.from === 'home' && r.to !== 'home';
            rows.innerHTML = [...tops.filter(loops), ...tops.filter(r => !loops(r))].map(r =>          // the ones with a loop inside first: they are the ones a person comes looking for
                rowHtml(s, r, loops(r) ? 'the way in' : '', r.from === 'home') + (loops(r) ? subHtml(s, r) : '')).join('');
        }
    }

    // An animation with a loop inside, as the player strings it: [[what it is, url], ...] or null while a clip is missing.
    function partsOf(s, pos) {
        const kept = s.rows.filter(r => r.state === 'kept' && r.url);
        const into = kept.find(r => r.from === 'home' && r.to === pos), out = kept.find(r => r.from === pos && r.to === 'home');
        const rest = kept.find(r => r.from === pos && r.to === pos && /^idle/.test(r.name));
        return into && rest && out ? [[`${into.name}: the way in`, into.url], [`${rest.name}: the loop`, rest.url],
                                      [`${rest.name}: the loop again, the same clip, for as long as she stays`, rest.url], [`${out.name}: the way out`, out.url]] : null;
    }

    function playThrough(pos) {
        const parts = st && partsOf(st, pos);
        if (!parts) return;
        through = pos;
        let i = 0;
        left.innerHTML = `
            <div style="display:flex;flex-direction:column;gap:8px;">
                <div><b style="font-size:1.25em;">${esc(pos)}: all three in order</b></div>
                <video autoplay muted playsinline style="width:100%;max-height:66vh;object-fit:contain;${box}background:#000;"></video>
                <div class="av-through-words" style="${muted}"></div>
                <button class="btn av-through-end">Back</button>
                <div style="${muted}">It goes round until you press Back. In real use the loop repeats for as long as she stays.</div>
            </div>`;
        const v = left.querySelector('video'), words = left.querySelector('.av-through-words');
        const next = () => {
            if (through !== pos || !v.isConnected) return;    // the pane went to something else meanwhile
            if (i >= parts.length) i = 0;                     // out, and round again: it runs until Back
            words.textContent = `${i + 1} of ${parts.length} · ${parts[i][0]}`;
            v.src = `${BASE}/${parts[i][1]}`;
            i++;
        };
        const end = () => { through = null; drawn.left = ''; if (st) show(st); };
        v.onended = next;
        v.onerror = end;
        left.querySelector('.av-through-end').onclick = end;
        next();
    }

    // The left pane: the ask for her picture; else the clip a person clicked, or the earliest nobody has rated; else her picture.
    function drawLeft(s, home) {
        const top = (picked && byName(s, picked)) || byName(s, s.deck[0]);
        const key = JSON.stringify(top ? [top.name, top.url, top.state, top.seen, top.action, s.deck.length, picked] : [home.has, home.at, home.words, s.now?.name]);
        if (key === drawn.left || (top && focused(left))) return;
        drawn.left = key;
        const pic = `${BASE}/maker/pose/${encodeURIComponent(s.persona)}/home?t=${home.at || 0}`;
        if (!home.has) {
            left.innerHTML = `
                <div style="${box}padding:24px;display:flex;flex-direction:column;gap:12px;align-items:center;text-align:center;">
                    <div style="font-size:1.2em;font-weight:600;">Her full-body picture</div>
                    <div style="${muted}line-height:1.6;">Every animation starts and ends on this picture. Whole body, standing, face to the camera, mouth closed.
                        A see-through PNG is cut to her and laid on a plain backdrop.</div>
                    <button class="btn av-pic" style="font-size:1.1em;font-weight:700;">Upload her picture</button>
                </div>`;
            return;
        }
        if (!top) {
            left.innerHTML = `
                <div style="display:flex;flex-direction:column;gap:8px;">
                    <img alt="" src="${pic}" style="width:100%;max-height:70vh;object-fit:contain;${box}">
                    <div style="${muted}line-height:1.5;">${(home.words || []).map(esc).join('<br>')}</div>
                    <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                        <button class="btn av-pic">Replace her picture</button>
                        <span style="${muted}">${s.now ? `Generating ${esc(s.now.name)}: it shows here when it is made.` : 'Nothing to rate right now.'}</span>
                    </div>
                </div>`;
            return;
        }
        const ai = top.state === 'kept' && top.seen === false, done = top.state === 'kept' && top.seen !== false, j = top.judge;
        const unseen = s.rows.filter(r => r.state === 'kept' && r.seen === false).length;
        const turn = picked === top.name && s.deck[0] !== top.name;
        const words = top.finds || top.still ? ''
            : top.state === 'review' && top.has ? 'A new take. She still has the earlier clip: thumbs up puts this one in its place, Skip keeps the earlier one.'
            : done ? 'Accepted: it is in her library. Thumbs down makes it again.'
            : ai ? 'The AI accepted this one. Thumbs up agrees; thumbs down makes it again.' : j ? 'The AI could not decide on this one.' : '';
        left.innerHTML = `
            <div style="display:flex;flex-direction:column;gap:8px;">
                <div><b style="font-size:1.25em;">${esc(top.name)}</b> <span style="${muted}">${turn ? 'looked at out of turn' : `${s.deck.length} to rate`}${top.tries > 1 ? ` · take ${top.tries}` : ''}</span></div>
                ${top.still ? `<div style="${warn}font-size:var(--font-md,14px);line-height:1.4;">A picture of her in "${esc(top.to)}", made from her own. Is it her, and is this where she should stay? Thumbs up, and her clips are made to and from this picture. Thumbs down makes another.</div>`
                    : top.finds ? `<div style="${warn}font-size:var(--font-md,14px);line-height:1.4;">Look at where she ends. Thumbs up, and that last frame is where she stays: the loop and the way out are made from it straight away.</div>` : ''}
                <div style="display:flex;gap:8px;">
                    <button class="btn av-down" title="Make it again, first in the queue (left arrow)" style="flex:1;font-size:1.6em;padding:6px;">&#128078;</button>
                    ${done ? '' : `<button class="btn av-skip" title="${top.has ? 'This take goes and nothing more is made: she keeps the clip she has (down arrow)' : 'Give this one up: it is not made again. Its row stays in the list as Skipped, and its arrow makes it after all (down arrow)'}" style="flex:1;font-weight:700;padding:6px;">Skip</button>`}
                    <button class="btn av-up" title="${done ? 'It stays as it is (right arrow)' : 'Accept it (right arrow)'}" style="flex:1;font-size:1.6em;padding:6px;">&#128077;</button>
                </div>
                <div style="display:flex;gap:8px;${muted}text-align:center;"><span style="flex:1;">make it again</span>${done ? '' : '<span style="flex:1;">no, and do not retry</span>'}<span style="flex:1;">${done ? 'it stays' : 'accept it'}</span></div>
                ${top.still ? `<img alt="" src="${BASE}/${esc(top.url)}" style="width:100%;max-height:66vh;object-fit:contain;${box}background:#000;">`
                    : `<video src="${BASE}/${esc(top.url)}" loop autoplay muted playsinline controls style="width:100%;max-height:66vh;object-fit:contain;${box}background:#000;"></video>`}
                ${words ? `<div style="${muted}">${esc(words)}</div>` : ''}
                ${j && j.why ? `<div style="${j.ok === false ? warn : muted}">${esc(j.by || 'The AI')}: ${esc(j.why)}</div>` : ''}
                ${(top.flags || []).map(f => `<div style="${f[1] ? warn : muted}">${esc(f[0])}</div>`).join('')}
                <textarea class="av-card-action" rows="2" style="width:100%;" title="Change the words before a thumbs down to make it differently">${esc(top.action)}</textarea>
                <div style="display:flex;gap:8px;flex-wrap:wrap;">
                    ${turn ? `<button class="btn av-unpick">Back to ${s.deck.length ? 'the next one to rate' : 'her picture'}</button>` : ''}
                    ${done ? `<button class="btn av-drop" title="The clip is taken out of her library, and this animation is not made again">Remove it from her library</button>` : ''}
                    ${unseen > 1 ? `<button class="btn av-all" title="Every clip the AI accepted stays, unlooked">Accept all ${unseen} the AI accepted</button>` : ''}
                </div>
            </div>`;
    }

    const shown = () => (st && ((picked && byName(st, picked)?.url && picked) || st.deck[0])) || null;
    async function thumb(what) {
        const name = shown();
        if (!name || busy) return;
        busy = true;
        const box = left.querySelector('.av-card-action');
        const words = box && box.value !== box.defaultValue ? box.value : undefined;      // only words typed HERE: an untouched box must not
        document.activeElement?.blur?.();                                                 // put back what a person just changed in the list
        picked = null;
        await saving;                                         // words changed in the list a moment ago are saved first
        await send('maker/verdict', json('POST', { persona, name, what, action: what === 'again' ? words : undefined }));
        busy = false;
    }

    // Skip: no to this clip, and no retry. A new take of a clip she already has: she keeps that one.
    function skip() {
        const r = st && byName(st, shown());
        if (r && r.state === 'review') thumb(r.has ? 'old' : 'drop');
    }

    left.onclick = e => {
        if (through) return;
        if (e.target.closest('.av-pic')) $('.av-file').click();
        else if (e.target.closest('.av-up')) thumb('keep');
        else if (e.target.closest('.av-down')) thumb('again');
        else if (e.target.closest('.av-unpick')) { picked = null; if (st) show(st); }
        else if (e.target.closest('.av-skip')) skip();
        else if (e.target.closest('.av-drop')) { if (confirm(`Take "${shown()}" out of her library? It is not made again.`)) thumb('drop'); }
        else if (e.target.closest('.av-all')) send('maker/verdict', json('POST', { persona, what: 'keep_all' }));
    };
    const keys = e => {
        if (through || !container.isConnected || container.offsetParent === null || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
        if (e.key === 'ArrowRight') thumb('keep');
        if (e.key === 'ArrowLeft') thumb('again');
        if (e.key === 'ArrowDown') { e.preventDefault(); skip(); }
    };
    document.addEventListener('keydown', keys);

    $('.av-file').onchange = async e => {
        const f = e.target.files[0];
        e.target.value = '';
        if (!f || !persona) return;
        say('Reading her picture...');
        const form = new FormData();
        form.append('persona', persona);
        form.append('file', f, f.name);
        try {
            const r = await fetch(`${BASE}/maker/pose`, { method: 'POST', headers: { 'X-CSRF-Token': csrf() }, body: form });
            const j = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(j.error || j.detail || `HTTP ${r.status}`);
            say('');
            drawn.left = '';
            show(j);
        } catch (err) { say(err); }
    };

    rows.onclick = e => {
        const play = e.target.closest('.av-through'), sub = e.target.closest('.av-sub-go'), look = e.target.closest('.av-show');
        if (play) return playThrough(play.dataset.pos);
        if (look) { through = null; picked = look.dataset.name; drawn.left = ''; if (st) show(st); return window.scrollTo?.({ top: 0, behavior: 'smooth' }); }
        if (sub) return send('maker/go', json('POST', { persona, names: st.rows.filter(r => r.to === sub.dataset.pos || r.from === sub.dataset.pos).map(r => r.name) }));
        const row = e.target.closest('[data-name]');
        if (!row) return;
        const name = row.dataset.name;
        if (e.target.closest('.av-open')) { through = null; picked = name; drawn.left = ''; if (st) show(st); window.scrollTo?.({ top: 0, behavior: 'smooth' }); }
        if (e.target.closest('.av-make')) { wanted.add(name); send('maker/go', json('POST', { persona, names: [name] })); }
        if (e.target.closest('.av-redo')) { wanted.add(name); send('maker/verdict', json('POST', { persona, name, what: 'again' })); }
        if (e.target.closest('.av-del') && confirm(`Take "${name}" off the list?`))
            send(`maker/row/${encodeURIComponent(persona)}/${encodeURIComponent(name)}`, { method: 'DELETE' });
    };
    rows.addEventListener('change', e => {
        const row = e.target.closest('[data-name]');
        if (!row) return;
        const name = row.dataset.name, r = byName(st, name);
        if (e.target.classList.contains('av-loop')) {
            const on = e.target.checked;
            const made = on ? (['review', 'kept'].includes(r.state) && !r.still) || r.has : st.rows.some(x => (x.name === name || x.from === r.to) && (['review', 'kept'].includes(x.state) || x.has));
            const ask = on ? `"${name}" already has a clip that comes back to her picture. With a loop inside it is made again, to end where she stays. Go on?`
                : `This takes the loop and the way out off the list, with the clips already made, and "${name}" is made again as one clip that comes back. Go on?`;
            drawn.rows = '';
            if (made && !confirm(ask)) return show(st);
            e.target.blur();
            return send('maker/loop', json('POST', { persona, name, on }));
        }
        if (e.target.matches('.av-action, .av-row-secs')) {
            drawn.rows = '';
            saving = send('maker/row', json('PUT', { persona, name, action: row.querySelector('.av-action').value,
                                                      seconds: Number(row.querySelector('.av-row-secs').value) || 0 }));
        }
    });
    $('.av-add').onclick = async () => {
        if (await send('maker/row', json('PUT', { persona, name: $('.av-new-name').value, action: $('.av-new-action').value })))
            ['.av-new-name', '.av-new-action'].forEach(q => { $(q).value = ''; });
    };
    $('.av-auto').onchange = e => send('maker', json('PUT', { persona, auto: e.target.checked }));
    $('.av-secs').onchange = e => { e.target.blur(); send('maker', json('PUT', { persona, seconds: Number(e.target.value) || 0 })); };
    $('.av-go').onclick = () => send('maker/go', json('POST', { persona }));
    $('.av-stop').onclick = () => send('maker/stop', json('POST', { persona }));
    $('.av-starter').onclick = async e => {
        if (!e.target.closest('.av-starter-go')) return;
        say('');
        try { installed = await api('maker/starter', json('POST', {})); await refresh(); } catch (err) { say(err); }
    };
    $('.av-settings').onclick = () => { window._settingsTab = 'vidavatar'; switchView('settings'); };

    async function refresh() {
        if (!persona || !container.isConnected || container.offsetParent === null) return;
        const mine = ++at;
        try {
            const s = await api(`maker?persona=${encodeURIComponent(persona)}`);
            if (mine === at && !busy) show(s);
        } catch (e) { say(e); }
    }
    const sel = $('.av-persona');
    sel.onchange = () => { persona = sel.value; through = picked = waited = null; wanted.clear(); drawn = { left: '', rows: '' }; say(''); refresh(); };
    api('status').then(s => {
        const all = s.personas || [];
        persona = (s.chat_persona && all.find(p => p.toLowerCase() === s.chat_persona)) || all[0] || '';
        sel.innerHTML = all.map(p => `<option${p === persona ? ' selected' : ''}>${esc(p)}</option>`).join('');
        refresh();
    }).catch(say);
    const poll = setInterval(refresh, 2000);
    return () => { clearInterval(poll); document.removeEventListener('keydown', keys); };
}
