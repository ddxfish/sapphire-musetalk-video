"""The clip maker's doors for the browser (maker.py does the work): its state, her poses'
pictures, the rows, Generate and Stop, a thumb on a clip, and the files a card plays."""
import asyncio
import logging

from plugins.vidavatar import lib, maker

logger = logging.getLogger(__name__)
HOME_MAX = 32 * 2 ** 20
WHOSE = ({"error": "Whose clips?"}, 400)


async def _do(fn, *args):
    """A maker call off the event loop, its refusals as words."""
    try:
        return await asyncio.to_thread(fn, *args)
    except maker.MakerError as e:
        return {"error": str(e)}, 400
    except Exception as e:
        logger.error(f"[vidavatar] clip maker: {type(e).__name__}: {e}", exc_info=True)
        return {"error": f"Something went wrong in the clip maker ({type(e).__name__}). The log has the detail."}, 500


def _who(source):
    return lib.slug((source or {}).get("persona") or "")


async def state(query=None, **_):
    persona = _who(query)
    return await _do(maker.view, persona) if persona else WHOSE


async def setup(body=None, **_):
    persona = _who(body)
    return await _do(maker.setup, persona, body or {}) if persona else WHOSE


async def starter(**_):
    """Install the workflow that ships with the plugin into the ComfyUI plugin's list."""
    return await _do(maker.starter_install)


async def pose_put(request=None, **_):
    """A pose's picture (multipart: persona, name, file). No name, or home: her home picture."""
    form = await request.form()
    persona, file = lib.slug(form.get("persona") or ""), form.get("file")
    if not persona or file is None or not hasattr(file, "read"):
        return {"error": "A picture, and whose it is."}, 400
    raw = await file.read(HOME_MAX + 1)
    if len(raw) > HOME_MAX:
        return {"error": "That picture is too big."}, 413
    return await _do(maker.pose_put, persona, str(form.get("name") or ""), raw)


def pose_get(persona, name, **_):
    from fastapi.responses import FileResponse, JSONResponse
    d = lib.poses_dir(persona)
    for p in d.glob("*.png") if d.is_dir() else ():         # looked up in the folder, never joined into a path
        if p.stem == name:
            return FileResponse(p)
    return JSONResponse({"error": "no such pose"}, status_code=404)


async def pose_new(body=None, **_):
    b, persona = body or {}, _who(body)
    if not persona:
        return WHOSE
    return await _do(maker.pose_new, persona, b.get("name"), b.get("enter"), b.get("leave"), b.get("leave_name") or "")


async def loop(body=None, **_):
    """{persona, name, on}: an animation gets a loop inside it (three clips), or loses it."""
    b, persona = body or {}, _who(body)
    if not persona:
        return WHOSE
    return await _do(maker.loop_set, persona, b.get("name"), bool(b.get("on")))


async def pose_del(persona, name, **_):
    return await _do(maker.pose_del, lib.slug(persona), name)


async def row_put(body=None, **_):
    b, persona = body or {}, _who(body)
    if not persona:
        return WHOSE
    return await _do(maker.row_put, persona, b.get("name"), b.get("action"), b.get("from"), b.get("to"), b.get("seconds"))


async def row_del(persona, name, **_):
    return await _do(maker.row_del, lib.slug(persona), name)


async def go(body=None, **_):
    persona, names = _who(body), (body or {}).get("names")
    if not persona:
        return WHOSE
    return await _do(maker.go, persona, [str(n) for n in names] if isinstance(names, list) else None)


async def stop(body=None, **_):
    persona = _who(body)
    return await _do(maker.stop, persona) if persona else WHOSE


async def verdict(body=None, **_):
    b, persona = body or {}, _who(body)
    if not persona:
        return WHOSE
    return await _do(maker.verdict, persona, b.get("name"), str(b.get("what") or ""), b.get("action"))


def file(persona, name, **_):
    """A clip waiting for a thumb, or the picture of her in a new position. The name is looked
    up in the folder, never joined into a path."""
    from fastapi.responses import FileResponse, JSONResponse
    d = maker.pending(lib.slug(persona))
    for p in d.iterdir() if d.is_dir() else ():
        if p.name == name and p.suffix.lower() in lib.VIDEO + (".png",):
            return FileResponse(p)
    return JSONResponse({"error": "no such clip"}, status_code=404)
