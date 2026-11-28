"""The clip maker: a persona's animations made in bulk through ComfyUI, then kept or made again.

A row is one animation: its name (the clip's file name, the name she calls), the action in
words, and the pose it starts in and the one it ends in. Generate queues the rows; ONE job
at a time goes to ComfyUI (the ComfyUI plugin's own path, any video workflow it can read),
so her own pictures wait behind one clip at most and a thumbs-down goes to the front of OUR
queue.

Poses. A pose is a picture: `home` is the one a person gives her, the frame her clips start
and end on. Others (sitting, say) are added in the plugin's settings. A clip that starts
and ends in one pose is a loop: that pose's picture is the workflow's first and last frame.
A clip from one pose to another is the way between them: first frame the one, last frame
the other. A pose with no picture yet gets one first: a STILL of her in it, made from her
home picture by an image-editing workflow, which a person accepts or has made again. Every
clip of that pose is then pinned to that still, so she can sit, and stay sitting, without
getting up between clips, and stays herself: a clip with a pinned end keeps her face (7-10
against her picture on the cabin test), one whose end is free drifts (15-31) and may zoom.
With no image-editing workflow installed the pose is FOUND the old way: the clip that leads
into it is made from the first frame alone (a one-picture video workflow), and when a person
keeps it, its last frame is pegged as the pose's picture.

A made clip is measured by the avatar service (engine.measure: her pose and face at both
ends against the pictures of its poses, how far she moved, her own mouth). Then:
  auto off   it waits in the deck for a thumb
  auto on    the checks decide, then the vision model picked as judge (stills of the clip);
             a clip they keep goes into her library at once and stays in the deck, marked,
             until a person has looked; a clip they reject is made again, MAX_TRIES at most,
             then it waits for a person. A clip that finds a pose is always a person's.
State is one file per persona, user/vidavatar/<persona>/maker.json, written on every change:
a batch outlives a restart and a closed page. Candidates wait in <persona>/pending/, her
poses' pictures are <persona>/poses/<name>.png.

Words. To a person the list's rows are her animations (and "poses" is a word people use for those), so what
this file calls a pose is a POSITION in everything a person reads: home is "her picture",
any other is "a position she can stay in".
"""
import io
import json
import logging
import random
import re
import shutil
import threading
import time
from pathlib import Path

from plugins.vidavatar import lib

logger = logging.getLogger(__name__)

HOME = "home"
FRAME = ("The person {action}, then returns to exactly the starting pose and holds still. "
         "Mouth closed, not speaking. The camera is fixed and the background does not change.")
FRAME_TO = ("The person {action}, then holds still in that position. "
            "Mouth closed, not speaking. The camera is fixed and the background does not change.")
FRAME_STILL = ("The same person, a moment after this: the person {action}. Exactly the same face, hair and clothes, "
               "the same room and the same camera framing. Holding still, facing the camera, mouth closed. "
               "Keep the face and identity unchanged.")
IDLE = "stays relaxed and almost still, eyes open, and blinks once"
MAX_TRIES = 3              # takes the AI may spend on one animation before it asks a person
FULL_WAITS = 10            # times a clip waits for video memory (ComfyUI's card was full) before it is called failed
FULL_WAIT_S = 30
BACKDROP = (58, 62, 70)    # what a see-through home picture is laid on
FIT = 9 / 16               # ... and the frame it is cut to, round her
# The checks' lines, read off 18 LTX-2.5 clips of one character on an RTX 5090 (2026-11-27):
HOME_POSE = 0.02           # her pose at either end, against its pose's picture: pinned ends 0.001-0.002, the player's "near home" 0.035
FACE_SEAM = 12.0           # her face, last frame against first (0-255): pinned ends 2.6-5.4, a face that came back different 18-38
STILL = 0.012              # neither her body nor a wrist got this far: a nod that never happened 0.006, one that did 0.021
MOUTH = 0.03               # her own mouth, beyond the first frame: clips told "mouth closed" stay under 0.016
HOME_MOUTH = 0.03          # a pose picture's own mouth: closed reads 0.000, two open-mouthed stills 0.060 and 0.067
SMALL_FACE = 90            # px: under this her painted lips are soft
# Read off the cabin test (2026-11-27, 17 clips), for a clip whose end nothing pins:
FACE_DRIFT = 13.0          # her face on the last frame against her picture's: pinned ends 8-10, a face that became someone else's 15-31
ZOOM = 1.25                # her face's width, last frame over first: 0.95-1.01 with the camera still, 2.36 when it pushed in
JUDGE = ('These are eight frames, numbered in time order, from one short video clip of a character. The clip is one '
         'animation for an avatar. The animation asked for: "{action}". {ends}\n'
         'Judge only what the frames show. Answer with one line of JSON and nothing else: '
         '{{"ok": true or false, "why": "one short sentence"}}\n'
         'Say false when the action asked for is not there or a different one is; when a hand, an arm, a leg or the face '
         'is deformed, doubled or missing; when the character, the clothes or the room change; or when something appears '
         'that was not there (text, an object, another person).\n'
         'Say true when the action is there and nothing is wrong, even if the movement is small.')
IN_FLIGHT = ("queued", "rendering", "checking")
_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {f"lpt{i}" for i in range(1, 10)}

_lock = threading.RLock()
_states = {}               # persona -> its state (the file's content)
_fails = {}                # persona -> failures in a row
_now = {"persona": "", "name": "", "comfy": None, "pid": None, "stop": False}
_worker = [None]
_wake = threading.Event()
_quit = threading.Event()
_flows = {}                # workflow path -> (mtime, what the page is told)


class MakerError(Exception):
    """Something a person can put right, in words for the page."""


class _Waits(MakerError):
    """A row whose starting pose has no picture yet: it waits for the clip that finds it."""


class _Stopped(Exception):
    pass


# ── a persona's files and state ─────────────────────────────────────────────
def _dir(persona):
    return lib.CLIPS / persona


def pose_path(persona, name):
    return lib.poses_dir(persona) / f"{name}.png"


def home_path(persona):
    return pose_path(persona, HOME)


def pending(persona):
    return _dir(persona) / "pending"


def stock():
    """The shipped list: [[name, action], ...], and [name, action, from, to] for the three clips
    of the sitting position every list starts with (sit, idle_sit, stand)."""
    return json.loads((Path(__file__).parent / "actions.json").read_text(encoding="utf-8"))


def _stock_row(action, src=HOME, dst=HOME):
    return {"action": action, "state": "new", "tries": 0, **({"from": src} if src != HOME else {}), **({"to": dst} if dst != HOME else {})}


def _fresh():
    return {"workflow": "", "workflow_one": "", "workflow_still": "", "frame": FRAME, "frame_to": FRAME_TO, "frame_still": FRAME_STILL,
            "seconds": 0, "auto": False, "judge": "", "running": False,
            "note": "", "order": [], "poses": {}, "rows": {lib.slug(r[0]): _stock_row(*r[1:]) for r in stock()}}


def load(persona):
    """A persona's state, read once. A batch a restart cut short takes up where it was."""
    with _lock:
        if persona not in _states:
            f = _dir(persona) / "maker.json"
            try:
                st = {**_fresh(), **json.loads(f.read_text(encoding="utf-8"))}
            except FileNotFoundError:
                st = _fresh()
            except (OSError, ValueError) as e:
                logger.error(f"[vidavatar] the clip maker's state could not be read ({type(e).__name__}); it is kept beside as maker.json.bad")
                try:
                    f.replace(f.with_name("maker.json.bad"))
                except OSError:
                    pass
                st = _fresh()
            old = _dir(persona) / "home.png"                  # 0.2.0 kept the home picture here
            if old.is_file() and not home_path(persona).exists():
                home_path(persona).parent.mkdir(parents=True, exist_ok=True)
                old.replace(home_path(persona))
            was = st.pop("home", None)
            if was and HOME not in st["poses"]:
                st["poses"][HOME] = {**was, "by": "upload"}
            for name, row in st["rows"].items():
                if row.get("state") in ("rendering", "checking"):
                    row["state"] = "queued"
                    if name not in st["order"]:
                        st["order"].insert(0, name)
            st["order"] = [n for n in st["order"] if st["rows"].get(n, {}).get("state") == "queued"]
            _states[persona] = st
        return _states[persona]


def _save(persona):
    from core.fs_utils import replace_with_retry
    f = _dir(persona) / "maker.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_name("maker.json.tmp")
    tmp.write_text(json.dumps(_states[persona], indent=1), encoding="utf-8")
    replace_with_retry(tmp, f)


def _library(persona):
    d = lib.clips_dir(persona)
    return {lib.slug(p.stem) for p in d.iterdir() if p.suffix.lower() in lib.VIDEO} if d.is_dir() else set()


def _service(method, path, **kw):
    return lib.http().request(method, f"{lib.base_url()}{path}", **kw)


def _rescan(persona):
    try:
        _service("POST", f"/scan?persona={persona}", timeout=10)
    except Exception:
        pass                                              # the service is down: it reads the folder when it starts


def _ends(row):
    return row.get("from") or HOME, row.get("to") or HOME


# ── the workflows it can use ────────────────────────────────────────────────
def _usable(slots):
    return slots in (1, 2)


def length_of(controls):
    """How a workflow's clip length is set, read off the ComfyUI plugin's list of its controls
    (cf.controls): {name, unit, value, min, max, fps, whole}, value/min/max in SECONDS. A control
    named for seconds (Duration) is used as it is; one that counts frames is worked in seconds
    through the workflow's frame rate. None when the workflow has no such control: its clips
    are the length it was saved with."""
    live = [c for c in controls if not c.get("off") and c.get("auto") and not isinstance(c.get("value"), bool)]
    rate = next((c["value"] for c in live if re.match(r"(?i)^(frame ?rate|fps)", c["name"])), None) or 24
    for c in live:
        if re.match(r"(?i)^(duration|seconds|length \(s)", c["name"]):
            return {"name": c["name"], "unit": "seconds", "value": c["value"], "min": c["min"], "max": c["max"], "fps": rate, "whole": bool(c["whole"])}
    for c in live:
        if re.match(r"(?i)^(frames|length|frame count|num(ber of)? frames)", c["name"]):
            return {"name": c["name"], "unit": "frames", "value": round(c["value"] / rate, 1), "min": round(c["min"] / rate, 1),
                    "max": round(c["max"] / rate, 1), "fps": rate, "whole": False, "frames": [c["min"], c["max"]]}
    return None


def extras_for(length, seconds):
    """{control: value} that makes a clip `seconds` long, the nearest the workflow allows.
    None when no length was asked for, or the workflow has no control for it."""
    if not length or not seconds or seconds <= 0:
        return None
    sec = min(max(float(seconds), length["min"]), length["max"])
    if length["unit"] == "seconds":
        return {length["name"]: int(round(sec)) if length["whole"] else round(sec, 2)}
    low, high = length["frames"]
    frames = int(round(sec * length["fps"] / 8)) * 8 + 1      # video models count frames in eights, plus one
    while frames > high:
        frames -= 8
    return {length["name"]: max(frames, int(low))}


def _all_flows():
    """Every workflow of the ComfyUI plugin as this maker reads it: [{name, kind, slots, usable, words, length}]."""
    try:
        from plugins.comfyui import comfy as cf
        have = cf.workflows()
    except Exception:
        return []
    out = []
    for name, path in have.items():
        try:
            stamp = path.stat().st_mtime_ns
            if _flows.get(path, (None,))[0] != stamp:
                graph, meta = cf.read(path)
                kind = cf.kind(graph)
                if kind == "image":
                    n = len(cf.image_slots(graph, meta))
                    _flows[path] = (stamp, {"name": name, "kind": "image", "slots": n, "usable": n >= 1, "length": None,
                                            "words": "edits a picture: makes the still of her in a new position" if n else "makes a picture from words alone"})
                    out.append(_flows[path][1])
                    continue
                slots = len(cf.image_slots(graph, meta)) if kind == "video" else -1
                length = length_of(cf.offered(cf.controls(graph, meta))) if slots >= 0 else None
                words = ("first and last frame: every clip loops cleanly" if slots == 2 else
                         "one picture: the prompt asks her to come back, the checks catch the misses" if slots == 1 else
                         "takes no picture, so it cannot start from her" if slots == 0 else
                         f"takes {slots} pictures: the maker fills one or two")
                _flows[path] = (stamp, {"name": name, "kind": kind, "slots": slots, "usable": _usable(slots), "words": words, "length": length})
            if _flows[path][1]["slots"] >= 0:
                out.append(_flows[path][1])
        except Exception:
            continue
    return out


def workflows():
    """The ComfyUI plugin's video workflows, and what each is good for here."""
    return [w for w in _all_flows() if w.get("kind", "video") == "video"]


STARTER = Path(__file__).parent / "workflows" / "avatar-ltx25-first-last.json"
MODEL_KEYS = ("unet_name", "vae_name", "clip_name", "ckpt_name", "model_name")


def _models(graph):
    """The model files a graph's loaders name."""
    return sorted({str(v) for n in graph.values() for k, v in n["inputs"].items() if k in MODEL_KEYS and isinstance(v, str)})


def starter():
    """The workflow that ships (LTX-2.5, first and last frame), offered while no workflow with a
    first and a last frame is installed: {name, models: the files it needs in ComfyUI}. Else None."""
    if not STARTER.exists() or any(w["slots"] == 2 for w in workflows()):
        return None
    try:
        from plugins.comfyui import comfy as cf
        if cf.find(STARTER.stem)[1]:
            return None
        graph, _ = cf.read(STARTER)
    except Exception:
        return None
    return {"name": STARTER.stem, "models": _models(graph)}


def starter_install():
    """Put the shipped workflow into the ComfyUI plugin's list, the way an upload would. Never over one of its name."""
    try:
        from plugins.comfyui import comfy as cf
    except Exception:
        raise MakerError("The ComfyUI plugin is not on: turn it on in Settings > Plugins first.") from None
    try:
        graph, meta = cf.from_upload(STARTER.read_bytes())
    except (OSError, cf.ComfyError) as e:
        raise MakerError(f"The workflow that ships with this plugin can't be read ({e}).") from None
    with cf.LOCK:
        if cf.find(STARTER.stem)[1]:
            raise MakerError(f"A workflow called '{STARTER.stem}' is already installed.")
        cf.write(STARTER.stem, graph, meta)
    return {"name": STARTER.stem, "models": _models(graph)}


def stills():
    """Its image workflows that take a picture in: the ones that can show her in a new position."""
    return [w for w in _all_flows() if w.get("kind") == "image" and w["slots"] >= 1]


def still_for(st):
    """The image workflow a new position's still is made with: the one picked, else the first that edits a picture. None when there is none."""
    have = stills()
    return next((w for w in have if w["name"] == (st.get("workflow_still") or "")), None) or (have[0] if have else None)


def flows_for(st):
    """(the workflow her clips are made with, the one-picture workflow that finds a new position):
    the ones a person picked, else the first that fits, so nothing has to be set up first.
    Each is one of workflows()' rows, or None."""
    have = workflows()
    by = {w["name"]: w for w in have}
    main = by.get(st.get("workflow") or "") or next((w for w in have if w["slots"] == 2), None) \
        or next((w for w in have if w["slots"] == 1), None)
    one = by.get(st.get("workflow_one") or "")
    one = one if one and one["slots"] == 1 else next((w for w in have if w["slots"] == 1), None)
    return main, one


def _plan_for(persona, st, row):
    """How one row is made: (workflow, [pictures' paths], the words round its action, mode).
    mode "": a clip between pictures that exist. Its end pose has no picture yet: "still",
    a still of her in it is made first (an image workflow), or "finds" when there is no such
    workflow: the clip is made from her first frame alone and its last frame will be the pose.
    Raises in words when it cannot be made as things are."""
    src, dst = _ends(row)
    a, b = pose_path(persona, src), pose_path(persona, dst)
    if not a.exists():
        if src == HOME:
            raise MakerError("Add her picture first: the frame every clip starts and ends on.")
        raise _Waits(f"This one starts from '{src}', which is not made yet. It is made once the clip '{src}' is accepted.")
    main, one = flows_for(st)
    if not main and not one:
        raise MakerError("No video workflow that starts from a picture is installed. Add one in Settings > Plugins > ComfyUI "
                         "(upload it, or run it once in ComfyUI and import the last run).")
    if not b.exists():
        still = still_for(st)
        if still:
            return still["name"], [a], st.get("frame_still") or FRAME_STILL, "still"
        flow = one or (main if main and main["slots"] == 1 else None)
        if not flow:
            raise MakerError(f"'{dst}' is a position nobody has a picture of yet. Add an image workflow that edits a picture "
                             "(it makes a still of her there), or a video workflow that takes one picture, in Settings > Plugins > ComfyUI.")
        return flow["name"], [a], st.get("frame_to") or FRAME_TO, "finds"
    if not main:
        raise MakerError("Pick the video workflow to make her clips with (Settings > Plugins > Avatar Video).")
    if not main["usable"]:
        raise MakerError(f"The workflow '{main['name']}' {main['words']}.")
    if src != dst:
        if main["slots"] != 2:
            raise MakerError(f"Getting from '{src}' to '{dst}' needs a workflow with a first and a last frame.")
        return main["name"], [a, b], st.get("frame_to") or FRAME_TO, ""
    return main["name"], [a] * main["slots"], st["frame"] or FRAME, ""


# ── her poses ───────────────────────────────────────────────────────────────
def _fit(im):
    """A see-through picture, cut to her and laid on the backdrop: a 9:16 frame with a little
    room over her head and under her feet. A picture with no transparency is taken as it is."""
    from PIL import Image
    if im.mode not in ("RGBA", "LA", "PA") and "transparency" not in im.info:
        return im.convert("RGB")
    im = im.convert("RGBA")
    alpha = im.getchannel("A")
    box = alpha.point(lambda v: 255 if v > 40 else 0).getbbox()
    if not box or alpha.getextrema()[0] > 250:
        return im.convert("RGB")
    x1, y1, x2, y2 = box
    tall = y2 - y1
    H = round(tall * 1.11)
    W = max(round(H * FIT), round((x2 - x1) * 1.2))
    out = Image.new("RGB", (W, H), BACKDROP)
    out.paste(im, (round(W / 2 - (x1 + x2) / 2), round(tall * 0.07) - y1), alpha)
    return out


def home_words(n):
    """What a person should know about a pose's picture, from its numbers."""
    if not n:
        return ["Not checked: the avatar service is not running."]
    if n.get("error"):
        return [f"Not checked ({n['error']})."]
    if not n.get("face"):
        return ["No face was found in this picture, so her lips will have nothing to follow."]
    out = []
    if n["mouth"] > HOME_MOUTH:
        out.append("Her mouth is open in this picture, so every clip starts and ends that way. A closed mouth gives her painted lips a clean start.")
    if n["turn"] > 0.3:
        out.append("She is not facing the camera here. Her lips are painted best on a face turned to it.")
    if n["face_px"] < SMALL_FACE:
        out.append(f"Her face is {n['face_px']} px wide in this picture: her lips will be soft. A closer framing gives sharper ones.")
    return out or ["Looks good: face to the camera, mouth closed."]


def _pose_name(name):
    name = lib.slug(name)
    if not name or name in _RESERVED or name == "idle" or re.search(r"_\d+$", name):
        raise MakerError("Give the position a name: letters and _ (sit, lie_down). Not 'idle', and no number at its end.")
    return name


def _pose_set(persona, name, by, clip=None):
    """A pose's picture is in place: read it, and remember what was found. Called with the lock held."""
    f = pose_path(persona, name)
    try:
        numbers = _service("POST", "/measure", json={"home": f"{persona}/poses/{name}.png"}, timeout=120).json()
    except Exception:
        numbers = None
    from PIL import Image
    with Image.open(f) as im:
        size = list(im.size)
    load(persona)["poses"][name] = {"numbers": numbers, "words": home_words(numbers), "at": int(time.time()), "size": size,
                                    "by": by, **({"clip": clip} if clip else {})}
    _rescan(persona)


def pose_put(persona, name, raw):
    """A pose's picture from a person: `home` is the frame her clips start and end on; any
    other is a pose she can be in (her own picture of her sitting, in the same framing)."""
    from PIL import Image, ImageOps
    name = HOME if lib.slug(name) in ("", HOME) else _pose_name(name)
    try:
        im = _fit(ImageOps.exif_transpose(Image.open(io.BytesIO(raw))))
    except Exception:
        raise MakerError("That file is not a picture this can read.") from None
    if min(im.size) < 256:
        raise MakerError("That picture is too small: 256 px on its short side at least.")
    with _lock:
        f = pose_path(persona, name)
        f.parent.mkdir(parents=True, exist_ok=True)
        im.save(f, "PNG")
        _pose_set(persona, name, "upload")
        _save(persona)
    _queue_waiting(persona, name)
    return view(persona)


def pose_new(persona, name, enter, leave, leave_name=""):
    """A pose she can go into and rest in: three rows. `name`: the way into it from home
    (that clip finds the pose when it has no picture); idle_<name>: her rest in it; and the
    way back, called `leave_name` (stand, or leave_<name>)."""
    name = _pose_name(name)
    enter, leave = (" ".join(str(v or "").split())[:600] for v in (enter, leave))
    if name == HOME:
        raise MakerError("Home is where she already stands.")
    if not enter or not leave:
        raise MakerError("Say how she gets into it and how she gets out of it, in a few words each.")
    with _lock:
        st = load(persona)
        back = lib.slug(leave_name) or ("stand" if "stand" not in st["rows"] else f"leave_{name}")
        for taken in (name, back):
            if taken in st["rows"]:
                raise MakerError(f"There is already an animation called '{taken}'. Pick another name, or remove that row first.")
        if back in _RESERVED or back == name:
            raise MakerError("Give the way back a name of its own.")
        st["rows"][name] = {"action": enter, "state": "new", "tries": 0, "from": HOME, "to": name}
        st["rows"].setdefault(f"idle_{name}", {"action": IDLE, "state": "new", "tries": 0, "from": name, "to": name})
        st["rows"][back] = {"action": leave, "state": "new", "tries": 0, "from": name, "to": HOME}
        _save(persona)
    return view(persona)


def loop_set(persona, name, on):
    """An animation gets a loop inside it, or loses it. With one, it is three clips: the row
    itself takes her INTO a position of its name and leaves her there, `idle_<name>` is the
    loop she rests in, and a third takes her out again. Without one it is a single clip that
    comes back to her picture. Either way the row's own clip no longer fits and is made again."""
    name = lib.slug(name)
    with _lock:
        st = load(persona)
        row = st["rows"].get(name)
        if row is None:
            raise MakerError("That animation is no longer in the list.")
        src, dst = _ends(row)
        if src != HOME:
            raise MakerError("Only an animation that starts from her picture can have a loop inside it.")
        if bool(on) == (dst != HOME):
            return view(persona)

        def again(n, r):                                  # its clip was made for the other shape
            _forget(persona, n, r, library=True)
            _cancel_if_now(persona, n)
            st["order"] = [x for x in st["order"] if x != n]
            r.update(state="new", tries=0, flags=[], judge=None, error="", by=None, seen=None, finds=None)
        if on:
            pos = _pose_name(name)
            again(name, row)
            row["to"] = pos
            st["rows"].setdefault(f"idle_{pos}", {"action": IDLE, "state": "new", "tries": 0, "from": pos, "to": pos})
            if not any(_ends(r) == (pos, HOME) for r in st["rows"].values()):
                back = "stand" if pos == "sit" and "stand" not in st["rows"] else f"{pos}_out"
                st["rows"].setdefault(back, {"action": "stands back up" if pos == "sit" else "stops, and stands as before",
                                             "state": "new", "tries": 0, "from": pos})
        else:
            for n in [n for n, r in st["rows"].items() if _ends(r)[0] == dst]:
                again(n, st["rows"][n])
                del st["rows"][n]
            pose_path(persona, dst).unlink(missing_ok=True)
            st["poses"].pop(dst, None)
            again(name, row)
            row.pop("to", None)
            _rescan(persona)
        _save(persona)
    return view(persona)


def pose_del(persona, name):
    """A pose's picture goes. Its rows stay (they wait for a picture again); clips already
    in her library that were made from it stay too, and no longer line up with anything."""
    name = lib.slug(name)
    if name == HOME:
        raise MakerError("Her picture is replaced, not removed: every clip starts from it.")
    with _lock:
        st = load(persona)
        pose_path(persona, name).unlink(missing_ok=True)
        st["poses"].pop(name, None)
        _rescan(persona)
        _save(persona)
    return view(persona)


def _queue_waiting(persona, pose, parts=False):
    """A pose just got its picture: the rows that were asked for and waited on it go into the
    queue. `parts`: the way in was just accepted, so the loop she rests in and the way out go
    too, asked for or not (an animation with a loop inside is those three clips)."""
    with _lock:
        st, went = load(persona), False
        for name, row in st["rows"].items():
            part = parts and (_ends(row)[1] == HOME or (_ends(row)[1] == pose and name.startswith("idle")))
            if (row.get("asked") or part) and row["state"] == "new" and _ends(row)[0] == pose:
                row.pop("asked", None)
                row.update(state="queued", tries=0, error="")
                st["order"].append(name)
                went = True
        if went:
            st["running"], st["note"] = True, ""
            _save(persona)
    if went:
        _start()


# ── what the pages see ──────────────────────────────────────────────────────
def view(persona):
    with _lock:
        st, have = load(persona), _library(persona)
        rows, named = [], {HOME}
        for name, r in st["rows"].items():
            src, dst = _ends(r)
            named |= {src, dst}
            row = {"name": name, "has": name in have, "from": src, "to": dst,
                   **{k: r.get(k) for k in ("action", "state", "tries", "flags", "judge", "error", "by", "seen", "last", "finds", "still", "asked", "seconds")}}
            if not pose_path(persona, src).exists() and src != HOME:
                row["needs"] = src
            if r.get("state") == "review" and r.get("file"):
                row["url"] = f"maker/file/{persona}/{r['file']}"
            elif r.get("state") == "kept":
                row["url"] = f"clip/{persona}/{name}?t={int(r.get('at') or 0)}"
            rows.append(row)
        poses = []
        for name in [HOME] + sorted((named | set(st["poses"])) - {HOME}):
            has = pose_path(persona, name).exists()
            p = st["poses"].get(name) or {}
            poses.append({"name": name, "has": has, "by": p.get("by"), "clip": p.get("clip"), "size": p.get("size"), "at": p.get("at") or 0,
                          "words": (p.get("words") or []) if has else
                                   ["No picture yet: add her picture."] if name == HOME else
                                   [f"Not made yet: it is the last frame of the clip '{name}', once you accept that clip."],
                          "rows": sum(1 for r in st["rows"].values() if name in _ends(r))})
        waits = lambda r: r.get("state") == "review" or (r.get("state") == "kept" and not r.get("seen"))
        deck = sorted((n for n, r in st["rows"].items() if waits(r)), key=lambda n: st["rows"][n].get("at") or 0)
        mine = _now["persona"] == persona and _now["name"]
        return {"persona": persona, "workflow": st["workflow"], "workflow_one": st.get("workflow_one") or "", "frame": st["frame"],
                "frame_to": st.get("frame_to") or FRAME_TO, "frame_still": st.get("frame_still") or FRAME_STILL,
                "workflow_still": st.get("workflow_still") or "", "stills": stills(), "auto": bool(st["auto"]), "judge": st["judge"],
                "running": bool(st["running"]), "note": st.get("note") or "", "queued": len(st["order"]),
                "now": {"name": _now["name"], "state": st["rows"].get(_now["name"], {}).get("state")} if mine else None,
                "poses": poses, "rows": rows, "deck": deck, "workflows": workflows(), "max_tries": MAX_TRIES,
                "using": [w["name"] if w else "" for w in (*flows_for(st), still_for(st))], "seconds": st.get("seconds") or 0,
                "length": (flows_for(st)[0] or {}).get("length"),
                "starter": starter(),
                "default_frame": FRAME, "default_frame_to": FRAME_TO}


# ── what a person changes ───────────────────────────────────────────────────
def setup(persona, changes):
    with _lock:
        st = load(persona)
        for key in ("workflow", "workflow_one", "workflow_still", "judge"):
            if key in changes:
                st[key] = str(changes[key] or "")[:200]
        for key, default in (("frame", FRAME), ("frame_to", FRAME_TO), ("frame_still", FRAME_STILL)):
            if key in changes:
                st[key] = str(changes[key] or "").strip()[:2000] or default
        if "auto" in changes:
            st["auto"] = bool(changes["auto"])
        if "seconds" in changes:
            st["seconds"] = _seconds(changes["seconds"])
        _save(persona)
    return view(persona)


def _seconds(v):
    """A clip length a person typed: seconds, 0 (or nothing) = the workflow's own."""
    try:
        v = float(v or 0)
    except (TypeError, ValueError):
        raise MakerError("The length is a number of seconds.") from None
    if not 0 <= v <= 120:
        raise MakerError("The length is a number of seconds, 120 at most.")
    return int(v) if v == int(v) else round(v, 1)


def row_put(persona, name, action, src=None, dst=None, seconds=None):
    """A row is added, or its words (and its poses or its own length, when given) are changed."""
    name, action = lib.slug(name), " ".join(str(action or "").split())[:600]
    if not name or name in _RESERVED:
        raise MakerError("Give the animation a name: letters, digits and _.")
    if not action:
        raise MakerError("Say what she does, in a few words.")
    with _lock:
        st = load(persona)
        row = st["rows"].setdefault(name, {"state": "new", "tries": 0})
        row["action"] = action
        for key, v in (("from", src), ("to", dst)):
            if v is not None:
                v = lib.slug(v) or HOME
                if v == HOME:
                    row.pop(key, None)
                else:
                    row[key] = _pose_name(v)
        if seconds is not None:
            row["seconds"] = _seconds(seconds)
            if not row["seconds"]:
                del row["seconds"]
        _save(persona)
    return view(persona)


def _unpeg(persona, st, name):
    """The clip a pose was pegged from is going: so is that pose's picture."""
    for pose, p in list(st["poses"].items()):
        if p.get("by") in ("peg", "still") and p.get("clip") == name:
            pose_path(persona, pose).unlink(missing_ok=True)
            del st["poses"][pose]


def _forget(persona, name, row, library=False):
    """A row's files go: what waits in pending, and her library's clip when asked."""
    for p in pending(persona).glob(f"{name}.*") if pending(persona).is_dir() else ():
        p.unlink(missing_ok=True)
    row.pop("file", None)
    if library:
        for p in lib.clips_dir(persona).glob(f"{name}.*") if lib.clips_dir(persona).is_dir() else ():
            if p.suffix.lower() in lib.VIDEO:
                p.unlink(missing_ok=True)
        _unpeg(persona, load(persona), name)
        _rescan(persona)


def _cancel_if_now(persona, name=None):
    if _now["persona"] == persona and (name is None or _now["name"] == name):
        _now["stop"] = True
        if _now["comfy"] is not None and _now["pid"]:
            _now["comfy"].cancel(_now["pid"])             # never raises


def row_del(persona, name):
    """The row goes from the list. A clip already in her library stays hers (the settings' library removes it)."""
    name = lib.slug(name)
    with _lock:
        st = load(persona)
        row = st["rows"].pop(name, None)
        if row is not None:
            st["order"] = [n for n in st["order"] if n != name]
            _forget(persona, name, row)
            _cancel_if_now(persona, name)
            _save(persona)
    return view(persona)


def go(persona, names=None):
    """Queue rows: the ones named, else every one not made yet and not in her library. A row
    whose starting pose has no picture yet is remembered, and queued when that pose is found."""
    with _lock:
        st = load(persona)
        have = _library(persona)
        if names is None:
            names = [n for n, r in st["rows"].items() if r["state"] in ("new", "failed") and n not in have]
        queued, said, waits = 0, [], set()
        for name in names:
            name = lib.slug(name)
            row = st["rows"].get(name)
            if row is None or row["state"] in IN_FLIGHT + ("review", "kept"):
                continue
            try:
                _plan_for(persona, st, row)
            except _Waits:
                row["asked"] = True
                waits.add(_ends(row)[0])
                continue
            except MakerError as e:
                said.append(str(e))
                continue
            row.pop("asked", None)
            row.update(state="queued", tries=0, error="", flags=[], judge=None)
            st["order"].append(name)
            queued += 1
        if not queued and said:
            _save(persona)
            raise MakerError(said[0])
        if not queued and waits:                          # asked for, and remembered: but a person must know why nothing started
            _save(persona)
            first = sorted(waits)[0]
            lead = next((n for n, r in st["rows"].items() if _ends(r) == (HOME, first)), first)
            state = st["rows"].get(lead, {}).get("state")
            raise MakerError(f"These start from where she ends in '{lead}', so '{lead}' comes first. "
                             + (f"It is made and waits for your thumbs up: accept it and these are made straight away." if state == "review" else
                                f"It is being made now: these follow once you accept it." if state in IN_FLIGHT else
                                f"Generate '{lead}' and accept it: these are then made straight away."))
        st["running"] = bool(st["order"]) or st["running"]
        st["note"] = f"{len(said)} could not be queued. The first: {said[0]}" if said else ""      # the rest go ahead; why the others did not is said
        _fails[persona] = 0
        _save(persona)
    _start()
    return view(persona)


def stop(persona):
    with _lock:
        st = load(persona)
        st["running"] = False
        _cancel_if_now(persona)
        _save(persona)
    return view(persona)


def verdict(persona, name, what, action=None):
    """A person's thumb on a clip: keep | again (made again, first in the queue, with new words
    when given; a clip already in her library stays hers until a new take is accepted) | old
    (the new take goes, the one she has stays) | drop (she will not have this one) | keep_all
    (every clip the AI kept is looked at)."""
    name = lib.slug(name)
    with _lock:
        st = load(persona)
        if what == "keep_all":
            for row in st["rows"].values():
                if row["state"] == "kept":
                    row["seen"] = True
            _save(persona)
            return view(persona)
        row = st["rows"].get(name)
        if row is None or row["state"] not in ("review", "kept"):
            raise MakerError("That clip is no longer waiting.")
        pegged = None
        if what == "keep" and row["state"] == "review" and row.get("still"):
            pegged = _use_still(persona, name)
        elif what == "keep":
            if row["state"] == "review":
                pegged = _keep(persona, name, "you")
            row["seen"] = True
        elif what == "old":
            if row["state"] != "review" or name not in _library(persona):
                raise MakerError("There is no earlier clip of this one to go back to.")
            _forget(persona, name, row)
            row.update(state="kept", seen=True, flags=[], judge=None, error="", finds=None)
        elif what in ("again", "drop"):
            row.pop("still", None)
            words = " ".join(str(action or "").split())[:600]
            if what == "again":
                _plan_for(persona, st, row)               # said before anything is thrown away
            _forget(persona, name, row, library=what == "drop")     # dropped: her library's clip goes too. Made again: she keeps the one she has meanwhile
            row.update(flags=[], judge=None, error="", by=None, seen=None, finds=None)
            st["order"] = [n for n in st["order"] if n != name]
            if what == "drop":
                row["state"] = "dropped"
            else:
                row.update(state="queued", tries=0, action=words or row["action"])
                st["order"].insert(0, name)
                st["running"], st["note"] = True, ""
                _fails[persona] = 0
        else:
            raise MakerError("keep, again, old or drop.")
        _save(persona)
    if pegged:
        _queue_waiting(persona, pegged, parts=True)
        _start()
    if what == "again":
        _start()
    return view(persona)


# ── the worker: one clip at a time ──────────────────────────────────────────
def _where(pose):
    return "on her picture's pose" if pose == HOME else f"in the '{pose}' position"


def _use_still(persona, name):
    """A person accepted the still of her in a new position: it becomes that pose's picture,
    and the row goes on, first in the queue, to its clip (now pinned at both ends). Returns
    the pose's name. Called with the lock held."""
    from PIL import Image
    st = load(persona)
    row = st["rows"][name]
    src = pending(persona) / str(row.get("file") or "")
    if not src.is_file():
        raise MakerError("That picture's file is gone. Make it again.")
    pose = _ends(row)[1]
    f = pose_path(persona, pose)
    f.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(src) as im:
        im.convert("RGB").save(f, "PNG")
    _forget(persona, name, row)
    row.pop("still", None)
    row.update(state="queued", tries=0, flags=[], judge=None, error="")
    st["order"] = [name] + [n for n in st["order"] if n != name]
    st["running"], st["note"] = True, ""
    _pose_set(persona, pose, "still", clip=name)
    return pose


def flags(m, idle=False, start=HOME, end=HOME, finds=False):
    """A made clip's numbers as [[words, hard]]: hard = the AI makes it again, a person is told.
    `start`, `end`: the poses it should begin and end in; `finds`: the end pose has no picture
    to hold it against (this clip will be where that pose comes from)."""
    out = []
    if start == end:
        if max(m["start"], m["end"]) > HOME_POSE:
            out.append([f"does not start and end {_where(start)}", True])
        elif m.get("face_seam") is not None and m["face_seam"] > FACE_SEAM:
            out.append(["her face does not come back the way it started", True])
    else:
        if m["start"] > HOME_POSE:
            out.append([f"does not start {_where(start)}", True])
        elif not finds and m["end"] > HOME_POSE:
            out.append([f"does not end {_where(end)}", True])
        elif not finds and m.get("face_seam") is not None and m["face_seam"] > FACE_SEAM:
            out.append([f"her face does not end as it is {_where(end)}", True])
    if finds and (m.get("zoom") or 1) > ZOOM or finds and 0 < (m.get("zoom") or 1) < 1 / ZOOM:
        out.append([f"the camera moved {'in' if m['zoom'] > 1 else 'out'}: her face is {m['zoom']:.1f} times as wide at the end", True])
    if finds and (m.get("face_end") or 0) > FACE_DRIFT:
        out.append(["her face has drifted from her picture by the end of it: every clip made from here would carry that face", True])
    if not idle and max(m["peak"], m["wrist"]) < STILL:
        out.append(["she barely moves", True])
    if m["mouth"] > MOUTH:
        out.append(["her own mouth moves: it would fight her painted lips", True])
    if m["lost"] > 0.5:
        out.append(["her face is out of view for most of it: her lips rest there", False])
    return out


def read_verdict(text):
    """(ok, why) out of a judge's answer; ok is None when it cannot be read."""
    found = re.search(r"\{.*\}", text or "", re.S)
    try:
        v = json.loads(found.group(0)) if found else None
    except ValueError:
        v = None
    if not isinstance(v, dict):
        return None, "its answer could not be read"
    ok = v.get("ok")
    if isinstance(ok, str):
        ok = {"true": True, "yes": True, "false": False, "no": False}.get(ok.strip().lower())
    return (ok if isinstance(ok, bool) else None), " ".join(str(v.get("why") or "").split())[:200]


def _judge(persona, file, action, key, one_way=False):
    """(ok or None, why, who): the vision model's word on a clip, from eight stills of it."""
    ends = ("It should end in the new position and stay there." if one_way else
            "It should begin and end in the same pose.")
    try:
        r = _service("GET", "/sheet", params={"clip": f"{persona}/pending/{file}"}, timeout=120)
        if r.status_code != 200:
            return None, "its stills could not be made", ""
        from core import image_describe
        text, who, why = image_describe.ask(key, r.content, JUDGE.format(action=action, ends=ends), private=False, max_tokens=600)
    except Exception as e:
        logger.warning(f"[vidavatar] the judge could not be asked: {type(e).__name__}: {e}")
        return None, "the vision model could not be asked", ""
    if not text:
        return None, why[:200], who
    ok, said = read_verdict(text)
    return ok, said, who


def _keep(persona, name, by):
    """A clip goes into her library under its name. A clip that finds a pose gives that pose
    its picture first: its own last frame. Returns that pose's name then. Called with the lock held."""
    st = load(persona)
    row = st["rows"][name]
    src = pending(persona) / str(row.get("file") or "")
    if not src.is_file():
        raise MakerError("That clip's file is gone. Make it again.")
    dst_pose = _ends(row)[1]
    pegged = None
    if not pose_path(persona, dst_pose).exists():
        try:
            r = _service("GET", "/frame", params={"clip": f"{persona}/pending/{src.name}"}, timeout=120)
            png = r.content if r.status_code == 200 else b""
        except Exception:
            png = b""
        if not png:
            raise MakerError(f"The avatar service did not answer, so the position '{dst_pose}' could not be taken from this clip. Try again when it runs.")
        f = pose_path(persona, dst_pose)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(png)
        pegged = dst_pose
    d = lib.clips_dir(persona)
    d.mkdir(parents=True, exist_ok=True)
    for old in d.glob(f"{name}.*"):                       # the same animation again replaces it
        if old.suffix.lower() in lib.VIDEO:
            old.unlink()
    shutil.move(str(src), str(d / f"{name}{src.suffix.lower()}"))
    for p in pending(persona).glob(f"{name}.*"):
        p.unlink(missing_ok=True)
    row.pop("file", None)
    row.update(state="kept", by=by, seen=by == "you", at=time.time())
    if pegged:
        _pose_set(persona, pegged, "peg", clip=name)      # reads the picture, and has the service read her folder again
    else:
        _rescan(persona)
    return pegged


def words_for(frame, action):
    """The prompt of one take: the persona's words round every action, with this row's in them."""
    frame = frame or FRAME
    return frame.replace("{action}", action) if "{action}" in frame else f"{frame} {action}"


def _render(persona, st, name, row):
    """One take through ComfyUI, into pending/. Returns (the file's name, mode): a clip, or
    (mode "still") the picture of her in a position that has none yet."""
    from core.plugin_loader import plugin_loader
    from plugins.comfyui import comfy as cf
    cs = plugin_loader.get_plugin_settings("comfyui") or {}
    flow, pictures, frame, mode = _plan_for(persona, st, row)
    wname, path = cf.pick(flow)
    graph, meta = cf.read(path)
    still = mode == "still"
    slots = len(cf.image_slots(graph, meta))
    if cf.kind(graph) != ("image" if still else "video") or (slots < 1 if still else slots != len(pictures)):
        raise MakerError(f"The workflow '{wname}' can no longer be used here: it changed since it was picked.")
    comfy = _now["comfy"] = cf.Comfy(cs.get("comfy_url"))
    extras = None if still else extras_for(length_of(cf.offered(cf.controls(graph, meta))), row.get("seconds") or st.get("seconds"))
    run, _, _ = cf.plan(comfy, graph, meta, wname, words_for(frame, row["action"]), row["seed"], None, extras,
                        [p.read_bytes() for p in pictures])
    if _now["stop"]:
        raise _Stopped()
    try:
        wait = max(60.0, min(float(cs.get("timeout" if still else "video_timeout") or (300 if still else 1200)), 86400.0))
    except (TypeError, ValueError):
        wait = 300.0 if still else 1200.0
    try:
        outputs, _ = comfy.run(run, wait, lambda pid: _now.update(pid=pid))
    except cf.ComfyError:
        if _now["stop"]:
            raise _Stopped() from None
        raise
    if still:
        items = [i for i in cf.outputs_of(outputs) if i["kind"] == "image"]
        if not items:
            raise MakerError("ComfyUI finished but handed back no picture. The workflow needs a Save Image node.")
        dest = pending(persona) / f"{name}.{row['tries']}.png"
        dest.parent.mkdir(parents=True, exist_ok=True)
        from PIL import Image
        with Image.open(io.BytesIO(comfy.fetch(items[0]))) as im:      # whatever it was saved as: one plain PNG
            im.convert("RGB").save(dest, "PNG")
        return dest.name, mode
    items = [i for i in cf.outputs_of(outputs) if i["kind"] == "video" and Path(i["filename"]).suffix.lower() in lib.VIDEO]
    if not items:
        raise MakerError("ComfyUI finished but handed back no video. The workflow needs a Save Video node.")
    dest = pending(persona) / f"{name}.{row['tries']}{Path(items[0]['filename']).suffix.lower()}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    comfy.fetch(items[0], dest)
    return dest.name, mode


def _take():
    """The next clip to make, marked as being made; None when nobody waits."""
    with _lock:
        for persona, st in _states.items():
            if not st["running"]:
                continue
            while st["order"]:
                name = st["order"].pop(0)
                row = st["rows"].get(name)
                if row is None or row["state"] != "queued":
                    continue
                row.update(state="rendering", tries=row.get("tries", 0) + 1, seed=random.randint(1, 2 ** 31 - 1))
                _now.update(persona=persona, name=name, comfy=None, pid=None, stop=False)
                _save(persona)
                return persona, name
            st["running"] = False                         # the queue ran dry: the batch is done
            _save(persona)
    return None


def _mine(persona, name, state):
    """The row, when it is still this take's to finish (a person may have removed it meanwhile).
    A take that finished rendering is checked even when Stop came after: it is paid for."""
    row = load(persona)["rows"].get(name)
    return row if row is not None and row["state"] == state else None


def _one(persona, name):
    with _lock:
        st = load(persona)
        if name not in st["rows"]:                        # removed in the moment since it was taken
            return
        row = dict(st["rows"][name])
        setup_now = {k: st.get(k) for k in ("workflow", "workflow_one", "workflow_still", "frame", "frame_to", "frame_still", "seconds")}
    try:
        file, mode = _render(persona, setup_now, name, row)
        finds = mode == "finds"
    except _Stopped:
        with _lock:
            row = load(persona)["rows"].get(name)
            if row is not None and row["state"] == "rendering":       # Stop: it keeps its place at the front
                row.update(state="queued", tries=max(0, row["tries"] - 1))
                load(persona)["order"].insert(0, name)
                _save(persona)
        return
    except Exception as e:
        known = isinstance(e, MakerError) or type(e).__name__ in ("ComfyError", "Rejected")
        if not known:
            logger.error(f"[vidavatar] a clip could not be made: {type(e).__name__}: {e}", exc_info=True)
        words = str(e) if known else f"Something went wrong in the clip maker ({type(e).__name__}). The log has the detail."
        if known and re.search(r"(?i)out of memory|exceed allowed memory", words):       # the card was full (another job, a game): not this clip's fault
            with _lock:
                st = load(persona)
                row = st["rows"].get(name)
                if row is not None and row["state"] == "rendering" and row.get("full", 0) < FULL_WAITS:
                    row.update(state="queued", tries=max(0, row["tries"] - 1), full=row.get("full", 0) + 1)
                    st["order"].insert(0, name)
                    st["note"] = f"ComfyUI ran out of video memory making '{name}'. It is tried again every {FULL_WAIT_S} seconds."
                    _save(persona)
                    wait = True
                else:
                    wait = False
            if wait:
                _quit.wait(FULL_WAIT_S)
                return
        with _lock:
            st = load(persona)
            row = st["rows"].get(name)
            if row is not None and row["state"] == "rendering":
                row.update(state="failed", error=words[:400])
            _fails[persona] = _fails.get(persona, 0) + 1
            if _fails[persona] >= 2 and st["running"]:    # ComfyUI is down, or the workflow is wrong: not a hundred failures
                st["running"], st["note"] = False, f"Stopped after two failures in a row. The last: {words[:300]}"
            _save(persona)
        return
    with _lock:
        row = _mine(persona, name, "rendering")
        if row is None:
            (pending(persona) / file).unlink(missing_ok=True)
            return
        _fails[persona] = 0
        row.update(state="checking", file=file, finds=finds or None, still=(mode == "still") or None)
        st = load(persona)
        if row.pop("full", None):
            st["note"] = ""
        if mode == "still":                               # a picture, not a clip: read like any pose's picture, and always a person's to accept
            src, dst = _ends(row)
            _save(persona)
    if mode == "still":
        try:
            numbers = _service("POST", "/measure", json={"home": f"{persona}/pending/{file}"}, timeout=120).json()
        except Exception:
            numbers = None
        said = [[w, False] for w in home_words(numbers) if not w.startswith("Looks good")]
        with _lock:
            row = _mine(persona, name, "checking")
            if row is None:
                (pending(persona) / file).unlink(missing_ok=True)
                return
            row.update(state="review", flags=said, judge=None, at=time.time())
            _save(persona)
        return
    with _lock:
        row = _mine(persona, name, "checking")
        if row is None:
            (pending(persona) / file).unlink(missing_ok=True)
            return
        st = load(persona)
        auto, judge, action = bool(st["auto"]), st["judge"], row["action"]
        src, dst = _ends(row)
        _save(persona)
    numbers = None
    try:
        ask = {"home": f"{persona}/poses/{src}.png", "clip": f"{persona}/pending/{file}"}
        if src != dst and not finds:
            ask["to"] = f"{persona}/poses/{dst}.png"
        numbers = _service("POST", "/measure", json=ask, timeout=600).json()
    except Exception:
        pass
    measured = isinstance(numbers, dict) and "seam" in numbers
    idle = re.sub(r"_\d+$", "", name) == "idle" or name.startswith("idle_")
    found = flags(numbers, idle, src, dst, finds) if measured else [["not measured: the avatar service did not answer", False]]
    hard = [w for w, h in found if h]
    ok = why = who = None
    if auto and not finds:                                # a clip that finds a pose is always a person's: every clip of that pose hangs on it
        if hard:
            ok, why, who = False, hard[0], "the checks"
        elif judge:
            ok, why, who = _judge(persona, file, action, judge, src != dst)
        elif measured:
            ok, why, who = True, "passed the measured checks (no vision model is picked as judge)", "the checks"
    with _lock:
        row = _mine(persona, name, "checking")
        if row is None:
            (pending(persona) / file).unlink(missing_ok=True)
            return
        st = load(persona)
        row.update(flags=found, judge={"ok": ok, "why": why, "by": who} if auto and not finds else None, at=time.time())
        if ok is True:
            _keep(persona, name, "ai")
        elif ok is False and row["tries"] < MAX_TRIES:
            _forget(persona, name, row)
            row.update(state="queued", last=why)
            st["order"].insert(0, name)
        else:                                             # no AI, an AI that could not say, or one out of tries: a person's
            row["state"] = "review"
            if auto and judge and ok is None and not finds:
                st["note"] = f"The judge could not be heard ({who or 'the vision model'}: {why}). Until it can, clips wait for your thumb."
        _save(persona)


def _loop():
    while not _quit.is_set():
        job = _take()
        if not job:
            _now.update(persona="", name="", comfy=None, pid=None)
            _wake.wait(5)
            _wake.clear()
            continue
        try:
            _one(*job)
        except Exception as e:
            logger.error(f"[vidavatar] the clip maker tripped: {type(e).__name__}: {e}", exc_info=True)
            time.sleep(5)


def _start():
    with _lock:
        if _worker[0] is None or not _worker[0].is_alive():
            _quit.clear()
            _worker[0] = threading.Thread(target=_loop, daemon=True, name="vidavatar-maker")
            _worker[0].start()
    _wake.set()


def resume():
    """At plugin start: a batch that was running when Sapphire stopped goes on."""
    going = False
    for f in lib.CLIPS.glob("*/maker.json") if lib.CLIPS.is_dir() else ():
        st = load(f.parent.name)
        going = going or (st["running"] and bool(st["order"]))
    if going:
        logger.info("[vidavatar] the clip maker takes up a batch that was running")
        _start()


def shutdown():
    _quit.set()
    _wake.set()
    with _lock:
        if _now["persona"]:
            _cancel_if_now(_now["persona"])
