"""Her video avatar as the source of core's avatar feed.

The service (server.py, its own environment) draws her; this reads what it drew and hands
every slice to core.avatar_feed, which plays it to her boards and, through its browser
door, to every tab that watches. The plugin has no viewer stream of its own.

It reads only while someone would see her: a browser viewer at the door, or a board the
hub has open. The service draws only while this reads it. One avatar at a time is her
face (Settings > Devices > Settings): while another holds the feed, this waits and asks again.
"""
import json
import logging
import struct
import threading
import time
from urllib.parse import quote

from plugins.vidavatar import lib

logger = logging.getLogger(__name__)

NAME = lib.NAME
_stop = threading.Event()
_wake = threading.Event()
_again = threading.Event()
_connected = threading.Event()
_thread = None
_ours = False
_said = {}


def _feed():
    from core import avatar_feed
    return avatar_feed


def _door():
    from core import avatar_door
    return avatar_door


def reading():
    """Her stream is being read now: her words can be handed to her face."""
    return _connected.is_set()


def why_not():
    """Why her picture goes nowhere, in words ('' when it does or nobody asks)."""
    return _said.get("why") or ""


def _wanted():
    """Someone would see her: a browser viewer, or a board the hub shows her on."""
    if _door().viewers():
        return True
    mode = _feed().mode_for(NAME)
    if mode == "always":
        return True
    return mode == "talking" and (_wake.is_set() or _feed().watching().get("open"))


def _register():
    global _ours
    try:
        mode = _feed().mode_for(NAME)
        why = _feed().register(NAME, stop=_stop_at_source, screens=mode if mode in ("talking", "always") else "talking")
    except Exception as e:
        why = f"core has no avatar feed ({e})"
    if why != _said.get("why"):
        _said["why"] = why
        if why:
            logger.warning(f"[vidavatar] her picture goes nowhere: {why}")
    _ours = not why
    return _ours


def start(plugin_loader, settings):
    global _thread, _ours
    _stop.clear()
    _ours = False
    _thread = threading.Thread(target=_run, daemon=True, name="vidavatar-screens")
    _thread.start()


def stop():
    _stop.set()
    _wake.set()
    try:
        _feed().release(NAME)        # always: or no other avatar could be her face
    except Exception:
        pass


def on_settings_saved(settings):
    _again.set()
    _wake.set()


def wake():
    """A reply starts: the boards open and her stream is read before its first words."""
    _wake.set()
    if _ours:
        try:
            _feed().wake(NAME, wait=0.3)
        except Exception:
            pass
    _connected.wait(0.3)


def _stop_at_source(sid):
    """A person stopped her at a board or in a browser: the service drops the rest of that reply."""
    try:
        return lib.http().post(f"{lib.base_url()}/flush?sid={quote(str(sid))}", timeout=2).ok
    except Exception as e:
        logger.info(f"[vidavatar] the service not flushed on a stop ({e})")
        return False


def _run():
    global _ours
    while not _stop.is_set():
        try:
            if not _wanted():
                if _ours and _feed().mode_for(NAME) == "off" and not _door().viewers():
                    _ours = False
                    _feed().release(NAME)        # nobody looks and no board is set to: the seat is free
                _wake.wait(1)
                continue
            if (not _ours or _again.is_set() or _feed().source() != NAME) and not _register():
                _again.clear()
                _stop.wait(5)                    # another avatar is her face: ask again when it may have let go
                continue
            _again.clear()
            _watch()
        except Exception as e:
            logger.warning(f"[vidavatar] her stream ended: {type(e).__name__}: {e}")
            _stop.wait(2)


def _watch():
    feed = _feed()
    try:
        lib.http().post(f"{lib.base_url()}/persona?name={quote(lib.persona_of())}", timeout=3)
        with lib.http().get(f"{lib.base_url()}/stream", stream=True, timeout=(3, 15)) as r:
            r.raise_for_status()
            raw = r.raw

            def read(n):
                b = b""
                while len(b) < n:
                    got = raw.read(n - len(b))
                    if not got:
                        raise EOFError("the service closed the stream")
                    b += got
                return b

            _connected.set()
            logger.info("[vidavatar] her picture goes to the feed")
            checked = time.monotonic()
            while not _stop.is_set() and not _again.is_set():
                now = time.monotonic()
                if now - checked > 1:
                    checked = now
                    if feed.source() != NAME or not _wanted():
                        return
                head = json.loads(read(struct.unpack(">I", read(4))[0]))
                kind = head.get("kind")
                if kind == "flush":
                    feed.flush(NAME, head.get("sid") or "")
                    continue
                if kind not in ("speech", "idle"):
                    continue                     # the service's heartbeat
                body = read(head.get("audio", 0) + sum(head.get("frames", [])))
                at = head.get("audio", 0)
                frames = []
                for n in head.get("frames", []):
                    frames.append(body[at:at + n])
                    at += n
                if kind == "speech":
                    _wake.clear()                # the reply that woke us is here
                feed.packet(NAME, kind, frames, head.get("fps") or 25, pcm=body[:head.get("audio", 0)],
                            sr=head.get("sr") or 24000, sid=head.get("sid") or "", device=head.get("device") or "",
                            taken=bool(head.get("taken")), fresh=bool(head.get("fresh")), focus=head.get("focus"))
    finally:
        if _connected.is_set():
            logger.info("[vidavatar] her picture rests")
        _connected.clear()
