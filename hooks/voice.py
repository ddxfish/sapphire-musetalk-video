"""Her voice drives her lips, and carries the animations she calls.

stream start: the service is told whose clips this chat shows, and her screens wake.
Each chunk: handed to the service with where in it her `<<avatar:>>` tags sat (core's
pump took them out of the words and counted the characters before each). Her voice is
TAKEN (not played by core) only on a lane that plays here and while a browser viewer
with sound watches: then it plays with her face, in step, through the feed's door. With
nobody watching nothing is sent and her voice is untouched.
A reply plays where it began: one whose first words played here stays here.
stream end: tags after her last word are played, and the service is told the reply ended.
Never her words: the chunk's text stays here, only its length goes.
"""
import json
import logging
import time
from urllib.parse import quote

from plugins.vidavatar import lib, screens

logger = logging.getLogger(__name__)

_ready = {"ok": False, "at": 0.0}
RECHECK_S = 10
_lane = {}               # stream_id -> "face" | "home": where this reply's voice plays


def _post(path, timeout=2, **kw):
    return lib.http().post(f"{lib.base_url()}{path}", timeout=timeout, **kw)


def _server_ready():
    now = time.monotonic()
    if _ready["ok"] or now - _ready["at"] > RECHECK_S:
        try:
            ok = lib.http().get(f"{lib.base_url()}/health", timeout=0.5).json().get("status") == "ready"
        except Exception:
            ok = False
        _ready.update(ok=ok, at=now)
    return _ready["ok"]


def _voiced():
    """A browser viewer with sound watches: her voice may ride with her face."""
    try:
        from core import avatar_door
        return avatar_door.voiced()
    except Exception:
        return False


def tts_stream_start(event):
    if not _server_ready():
        return
    try:
        _post(f"/persona?name={quote(lib.persona_of(getattr(event, 'chat_name', None)))}")
        screens.wake()
        from core.event_bus import publish
        publish("avatar_voice", {"stream_id": (event.metadata or {}).get("stream_id")})   # a tag in her text is left to her voice this turn
    except Exception as e:
        logger.debug(f"[vidavatar] not woken: {e}")


def tts_chunk_audio(event):
    meta = event.metadata or {}
    audio = meta.get("audio") or {}
    data = audio.get("audio_bytes")
    if not data or not _ready["ok"] or not screens.reading():
        return
    sid = str(meta.get("stream_id") or "")
    here = bool(meta.get("plays_here", True))        # False: a device's voice, never ours to take
    if len(_lane) > 32:
        _lane.clear()
    lane = _lane.get(sid)
    take = here and lane != "home" and _voiced()
    cues = [{"track": c.get("track"), "mode": c.get("mode") or "once", "pos": c.get("pos") or 0}
            for c in (meta.get("avatar") or []) if isinstance(c, dict)]
    try:
        r = _post(f"/speak?sid={quote(sid)}&take={int(take)}&device={quote(str(meta.get('device') or ''))}"
                  f"&pause={int(meta.get('pause_after_ms') or 0)}", data=data,
                  headers={"Content-Type": audio.get("content_type", "audio/ogg"), "X-Cues": json.dumps(cues),
                           "X-Chars": str(len(meta.get("chunk_text") or "") or 1)})
        taken = bool(take and r.ok and r.json().get("taken"))
    except Exception as e:
        _ready["ok"] = False                         # gone mid-reply: the rest plays here, the next reply looks again
        taken = False
        logger.warning(f"[vidavatar] the service is not taking her voice ({type(e).__name__}): it plays here")
    if here:
        event.skip_tts = taken
        if lane is None:
            _lane[sid] = "face" if taken else "home"


def tts_stream_end(event):
    meta = event.metadata or {}
    sid = str(meta.get("stream_id") or "")
    _lane.pop(sid, None)
    if not _ready["ok"]:
        return
    try:
        if meta.get("interrupted"):
            _post(f"/flush?sid={quote(sid)}" if sid else "/flush", timeout=1)
            return
        for c in meta.get("avatar_tail") or []:          # tags after her last word
            if isinstance(c, dict) and c.get("track"):
                _post("/cue", timeout=1, data=json.dumps({"track": c["track"], "mode": c.get("mode") or "once"}))
        _post(f"/end?sid={quote(sid)}", timeout=1)
    except Exception:
        pass


def tts_stop(event):
    """The stop button (or a tap on her face): her voice stops, so her lips do."""
    if not _ready["ok"]:
        return
    meta = event.metadata or {}
    sid = meta.get("stream_id")
    if not sid and not meta.get("chat_wide"):
        return
    try:
        _post(f"/flush?sid={quote(str(sid))}" if sid else "/flush", timeout=1)
    except Exception:
        pass
