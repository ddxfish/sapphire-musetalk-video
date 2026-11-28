"""The plugin's doors for the browser: her service's state, her clips (list, upload in
bulk, remove), an animation called by hand, and a restart."""
import asyncio
import logging

import httpx

from plugins.vidavatar import lib, screens

logger = logging.getLogger(__name__)
UPLOAD_MAX = 512 * 2 ** 20       # bytes in one request: a big library comes in batches (the page sends 12 clips at a time)
CLIP_MAX = 200 * 2 ** 20         # one clip
_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}


async def _service(method, path, settings=None, timeout=3, **kw):
    async with httpx.AsyncClient(timeout=timeout, headers=lib.HEADERS, trust_env=False) as c:
        r = await c.request(method, f"{lib.base_url(settings)}{path}", **kw)
        return r.json()


def _personas():
    try:
        from core.personas import persona_manager
        return sorted(persona_manager.get_names())
    except Exception:
        return []


async def status(settings=None, query=None, **_):
    """Her service, in words the panel can show, and why her picture goes nowhere when it does."""
    try:
        out = await _service("GET", "/health", settings)
    except Exception:
        out = {"status": "offline", "error": "The service is not running. Build its environment (Settings > Plugins), or turn the plugin off and on."}
    persona = lib.slug((query or {}).get("persona") or "") or lib.persona_of(s=settings)
    out.update(chat_persona=persona, names=lib.names(persona), seat=screens.why_not(), personas=_personas())
    return out


async def library(settings=None, query=None, **_):
    persona = lib.slug((query or {}).get("persona") or "") or lib.persona_of(s=settings)
    if not persona:
        return {"persona": "", "clips": [], "names": []}
    try:
        return await _service("GET", f"/library?persona={persona}", settings)
    except Exception:                                 # the service is down: the folder still says what is there
        d = lib.clips_dir(persona)
        files = sorted(p for p in d.iterdir() if p.suffix.lower() in lib.VIDEO) if d.is_dir() else []
        return {"persona": persona, "names": lib.names(persona), "offline": True,
                "clips": [{"name": lib.slug(p.stem), "file": p.name, "prepped": False, "badges": []} for p in files]}


async def upload(request=None, settings=None, **_):
    """Clips into a persona's library: many files in one request. A file's name is its animation's name."""
    form = await request.form()
    persona = lib.slug(form.get("persona") or "")
    if not persona:
        return {"error": "Pick whose clips these are first."}, 400
    files = [(v.filename or "", await v.read()) for k, v in form.multi_items() if k == "files" and hasattr(v, "read")]
    if sum(len(d) for _, d in files) > UPLOAD_MAX:
        return {"error": f"That is over {UPLOAD_MAX // 2 ** 20} MB in one go. Send fewer clips at a time."}, 413

    def work():
        d = lib.clips_dir(persona)
        d.mkdir(parents=True, exist_ok=True)
        added, skipped = [], []
        for name, data in files:
            stem, _, ext = name.rpartition(".")
            ext = "." + ext.lower()
            stem = lib.slug(stem)
            if ext not in lib.VIDEO or not stem:
                skipped.append({"name": name, "why": "not a video file (mp4, webm, mov, mkv)"})
            elif len(data) > CLIP_MAX:
                skipped.append({"name": name, "why": f"over {CLIP_MAX // 2 ** 20} MB"})
            elif not (data[4:8] == b"ftyp" or data[:4] == b"\x1aE\xdf\xa3"):
                skipped.append({"name": name, "why": "the file does not start like a video"})
            else:
                if stem in _RESERVED:
                    stem = "_" + stem
                for old in d.glob(f"{stem}.*"):       # the same animation again replaces it, whatever its container was
                    old.unlink()
                (d / f"{stem}{ext}").write_bytes(data)
                added.append(stem)
        return {"added": added, "skipped": skipped, "names": lib.names(persona)}
    out = await asyncio.to_thread(work)
    try:
        await _service("POST", f"/scan?persona={persona}", settings)
    except Exception:
        out["offline"] = True
    return out


async def delete_clip(persona, name, settings=None, **_):
    persona, name = lib.slug(persona), lib.slug(name)
    gone = 0
    for p in lib.clips_dir(persona).glob(f"{name}.*") if persona and name else ():
        if p.suffix.lower() in lib.VIDEO:
            p.unlink()
            gone += 1
    try:
        await _service("POST", f"/scan?persona={persona}", settings)
    except Exception:
        pass
    return {"deleted": gone, "names": lib.names(persona)}


def clip(persona, name, **_):
    """One clip, for the library page's preview."""
    from fastapi.responses import FileResponse, JSONResponse
    persona, name = lib.slug(persona), lib.slug(name)
    for p in lib.clips_dir(persona).glob(f"{name}.*") if persona and name else ():
        if p.suffix.lower() in lib.VIDEO:
            return FileResponse(p)
    return JSONResponse({"error": "no such clip"}, status_code=404)


async def cue(body=None, settings=None, **_):
    """An animation called by hand (the page's play buttons, a tag in a reply with her voice off)."""
    track = lib.slug((body or {}).get("track") or "")
    if not track:
        return {"error": "no animation named"}, 400
    try:
        return await _service("POST", "/cue", settings, json={"track": track, "mode": str((body or {}).get("mode") or "once")})
    except Exception:
        return {"error": "The service is not running."}, 503


async def restart(**_):
    from core.plugin_loader import plugin_loader
    await asyncio.to_thread(plugin_loader.restart_services, lib.NAME)
    return {"ok": True}
