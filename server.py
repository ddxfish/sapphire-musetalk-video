"""Video avatar service: her body from a library of clips, her lips from her voice.

Runs in the plugin's own environment, on 127.0.0.1. Sapphire's side (screens.py) reads
/stream and hands every slice to core's avatar feed; the hooks post her voice here.
It draws only while someone reads the stream, and touches the GPU only for her words.

  GET  /health            status, phase, progress; what is loaded; the last reply's speed; video memory held and its peak
  GET  /library?persona=  her clips: names she can call, what prep found in each
  POST /scan?persona=     the folder changed: read it again, prep what is new
  POST /persona?name=     whose body the stream shows
  POST /speak?sid=&take=&device=&pause=   a chunk of her voice (any container ffmpeg reads);
                          X-Cues: [{track, mode, pos}], X-Chars: length of the chunk's text
  POST /cue               {track, mode}: an animation called with no words (queued behind her words)
  POST /end?sid=          her reply is over
  POST /flush?sid=        she was stopped: that reply's words go (no sid: all of them)
  GET  /sheet?clip=       a made clip as eight numbered stills in one JPEG (for a vision model)
  GET  /frame?clip=       a clip's last frame as a PNG (a new pose is pegged from it)
  POST /measure           {home, clip?, to?}: the clip maker's numbers for a made clip against the
                          picture of the pose it starts in (and the one it ends in, when that is
                          another), or for a pose's picture alone (paths under user/vidavatar)
  GET  /stream            packets: >I header length, JSON header, s16 PCM, JPEG frames

The director: a playhead over (clip, frame). Idle clips follow each other, cut at the
home frame they all share. A called clip cuts in at the next frame where her pose is
near home, with a short dissolve, and waits 1.5 s for one at most.

Poses: home is one; <persona>/poses/<name>.png are the others (sitting, say). Every clip
starts in a pose and ends in one, read off its own first and last frame. A clip that ends
where it began loops; one that does not is a way from one pose to another. She rests in
the idle clips of the pose she is in, so she can sit and stay sitting. An animation she
has no take of in her pose is reached through the ways between them (stand up, then dance).
"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
import math
import os
import queue
import random
import re
import struct
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import engine

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("vidavatar")

PORT = int(os.environ.get("SAPPHIRE_SERVICE_PORT", 5023))
ROOT = Path(os.environ["SAPPHIRE_ROOT"])
_START = json.loads(os.environ.get("SAPPHIRE_PLUGIN_SETTINGS") or "{}")


def _models_dir():
    raw = str(_START.get("models_dir") or "").strip().strip('"')
    if not raw:
        return ROOT / "user" / "models" / "vidavatar"
    p = Path(raw).expanduser()
    return p if p.is_absolute() else ROOT / p


MODELS = _models_dir()
PACKS = ROOT / "user" / "models" / "vidavatar" / "packs"     # prep's output: rebuildable, never in a backup
CLIPS = ROOT / "user" / "vidavatar"                          # <persona>/clips/*.mp4: hers, kept
LIPS = str(_START.get("lips") or "fast").lower()
LIPS = LIPS if LIPS in ("off", "fast", "sharp") else "fast"
RATE = {"full": 1, "medium": 2, "light": 3}.get(str(_START.get("detail") or "medium").lower(), 2)
HEADER = "X-VidAvatar"
PLAY_SR = 24000
VIDEO = (".mp4", ".webm", ".mov", ".mkv")
LEAD = 0.4               # her idle is sent this far ahead of the clock, no further: her first word waits at most this long
TALK_AHEAD = 8.0         # her words are painted as they come, up to this far ahead of her voice
IDLE_N = 10              # frames an idle slice carries
DISSOLVE = 8             # frames a called clip takes to come in
WAIT_S = 1.5             # a called clip waits this long, at most, for a frame near home
NEAR = 0.035             # "near home": her body's points within this share of the frame, on average
HOME = "home"            # the pose every library has: where she is when nothing was asked
SLICE = 25               # frames a speech slice carries: her first word leaves after one second is painted, not the sentence
RAMP = 4                 # frames her painted mouth takes to come in at a reply's first word, and to go at its end
JPEG_Q = 85
TOMB_S = 60              # a reply that was stopped takes no more words this long
READER_QUEUE = 48

_state = {"status": "starting", "phase": "", "progress": None, "error": None}
_lips = None
_libs = {}
_libs_lock = threading.Lock()
_prep_q = queue.Queue()
_prep_now = {"clip": "", "left": 0, "waiting": ""}
_last = {"speed": None, "unknown": 0}


def _slug(name):
    return re.sub(r"[^a-z0-9_]+", "_", str(name or "").strip().lower()).strip("_")[:48]


# ── her clips ───────────────────────────────────────────────────────────────
class Clip:
    def __init__(self, path):
        self.path = path
        self.name = _slug(path.stem)
        self.group = self.name                   # the library folds takes and poses into it
        self.start = self.end = None             # the poses of its first and last frame (None: not known, read as home)
        self.w, self.h, self.fps, self.n = engine.probe(path)
        st = path.stat()
        self.key = f"{self.name}.{st.st_size}.{int(st.st_mtime)}"
        self.pack = None
        self.failed = ""
        self._lat = None

    def latent(self, i):
        """Frame i's reference for the UNet, on the GPU (a clip's whole set is a few MB)."""
        import torch
        if self._lat is None:
            self._lat = torch.from_numpy(self.pack.latents).to("cuda")
        return self._lat[i:i + 1]


class Library:
    def __init__(self, persona):
        self.persona = persona
        self.dir = CLIPS / persona / "clips"
        self.clips, self.groups, self.size, self.fps, self.home = {}, {}, None, 25, None
        self.pose_names, self.refs, self._stills = [], {}, {}      # her poses; pose -> her body in it; pose -> (file's stamp, body)
        self.scan()

    def group_of(self, name):
        """The animation a clip is a take of: wave_2 is wave; wave_sit and wave_sit_2 are wave too,
        made in the pose 'sit' (which take plays is decided by the pose she is in, not by the name)."""
        g = re.sub(r"_\d+$", "", name) or name
        for p in self.pose_names:
            if p != HOME and g.endswith("_" + p) and len(g) > len(p) + 1:
                return g[:-len(p) - 1]
        return g

    def read_poses(self):
        """Her poses' pictures, each read once into the body points a clip's ends are held against."""
        d = CLIPS / self.persona / "poses"
        files = {_slug(p.stem): p for p in sorted(d.glob("*.png"))} if d.is_dir() else {}
        self.pose_names = [n for n in files if n]
        self._stills = {n: v for n, v in self._stills.items() if n in files}
        eye = _eye_pose(download=False) if files else None
        for name, path in files.items():
            try:
                stamp = path.stat().st_mtime_ns
                if eye is not None and self._stills.get(name, (None,))[0] != stamp:
                    self._stills[name] = (stamp, engine.still(path, eye)[2][1])
            except Exception as e:
                logger.warning(f"a pose's picture could not be read ({type(e).__name__})")

    def scan(self):
        self.read_poses()
        found = {}
        for p in sorted(self.dir.glob("*")) if self.dir.is_dir() else ():
            if p.suffix.lower() in VIDEO:
                try:
                    c = Clip(p)
                except Exception:
                    continue
                if c.n > 1 and c.name:
                    old = self.clips.get(c.name)
                    found[c.name] = old if old and old.key == c.key else c
        self.clips = found
        self.groups = {}
        for c in found.values():
            c.group = self.group_of(c.name)
            self.groups.setdefault(c.group, []).append(c)
        first = (self.groups.get("idle") or list(found.values()) or [None])[0]
        if first:
            self.size, self.fps = (first.w, first.h), max(1, round(first.fps or 25))
        self.load_packs()

    def pack_path(self, c):
        return PACKS / self.persona / f"{c.key}.npz"

    def load_packs(self):
        keep = set()
        for c in self.clips.values():
            p = self.pack_path(c)
            keep.add(p.name)
            if c.pack is None and p.exists():
                try:
                    c.pack = engine.Pack(p)
                except Exception as e:
                    logger.warning(f"a clip's prep could not be read ({type(e).__name__}): it is made again")
                    p.unlink(missing_ok=True)
        d = PACKS / self.persona
        for p in d.glob("*.npz") if d.is_dir() else ():           # a clip that changed or went: its old prep goes
            if p.name not in keep and not p.name.endswith(".part.npz"):
                p.unlink(missing_ok=True)
        self.refs = {n: b for n, (_, b) in self._stills.items()}
        if HOME not in self.refs:                             # a library made by hand: home is where her first idle clip starts
            idle = [c for c in self.groups.get("idle", []) if c.pack]
            if idle:
                self.refs[HOME] = idle[0].pack.body[0]
        self.home = self.refs.get(HOME)
        for c in self.clips.values():
            c.start, c.end = (self.pose_at(c.pack.body[0]), self.pose_at(c.pack.body[-1])) if c.pack else (None, None)

    def unprepped(self):
        return [c for c in self.clips.values() if c.pack is None]

    def idles(self):
        return self.groups.get("idle") or list(self.clips.values())[:1]

    def away(self, body, pose=HOME):
        """How far a frame's body is from a pose: the mean distance of the points both see.
        0 when that pose has no picture to hold it against."""
        ref = self.refs.get(pose)
        return 0.0 if ref is None else engine.away(body, ref)

    def pose_at(self, body):
        """The pose a frame is in: the nearest of hers, when it is near enough. Else None."""
        if not self.refs:
            return None
        far, name = min((engine.away(body, ref), name) for name, ref in self.refs.items())
        return name if far < NEAR * 1.5 else None

    def names(self):
        return sorted(g for g in self.groups if g != "idle")

    def describe(self):
        out = []
        for c in sorted(self.clips.values(), key=lambda c: c.name):
            row = {"name": c.name, "group": c.group, "idle": c.group == "idle", "file": c.path.name, "from": c.start, "to": c.end,
                   "frames": c.n, "seconds": round(c.n / (c.fps or 25), 1), "prepped": bool(c.pack), "badges": []}
            if c.failed:
                row["badges"].append(f"prep failed ({c.failed})")
            if self.size and (c.w, c.h) != self.size:
                row["badges"].append(f"{c.w}x{c.h}, shown as {self.size[0]}x{self.size[1]}")
            if c.fps and abs(c.fps - self.fps) > 0.5:
                row["badges"].append(f"{c.fps:g} fps, played at {self.fps}")
            if c.pack:
                k = c.pack
                faces = int((k.box[:, 0] >= 0).sum())
                row["talkable"] = round(float((k.talk > 0.5).mean()), 2)
                if not faces:
                    row["badges"].append("no face found: her lips rest in this one")
                else:
                    w = int(np.median((k.box[:, 2] - k.box[:, 0])[k.box[:, 0] >= 0]))
                    if w < 90:
                        row["badges"].append(f"small face ({w} px): soft lips")
                    if float(np.percentile(k.gap[k.box[:, 0] >= 0], 90)) > 0.045:     # read off three clips that smile and mouth words (0.055-0.064); no closed-mouth clip has been measured yet
                        row["badges"].append("her mouth moves in the clip itself: it may fight her painted lips")
                if self.refs and len(self.refs) == 1 and (c.start is None or c.end is None):
                    row["badges"].append("does not start and end on the home frame")
                elif self.refs and (c.start is None or c.end is None):
                    ends = " and ".join(w for w, at in (("first", c.start), ("last", c.end)) if at is None)
                    row["badges"].append(f"its {ends} frame matches neither her picture nor a position of hers")
            out.append(row)
        return out


def _lib(persona):
    persona = _slug(persona)
    if not persona:
        return None
    with _libs_lock:
        if persona not in _libs:
            _libs[persona] = Library(persona)
        return _libs[persona]


# ── the director ────────────────────────────────────────────────────────────
class Reader:
    """A clip played forward, a frame at a time. `freeze`: its last frame, for as long as asked."""

    def __init__(self, clip, size, freeze=False):
        self.clip, self.size, self.i, self.last, self.freeze = clip, size, -1, None, freeze
        self.cap = cv2.VideoCapture(str(clip.path))
        if freeze:
            self.cap.set(cv2.CAP_PROP_POS_FRAMES, max(0, clip.n - 1))
            if self._next() is None:                          # a file that cannot be sought: read to its end
                self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                while self._next() is not None:
                    pass
            self.i = max(0, clip.n - 1)

    def _next(self):
        ok, f = self.cap.read()
        if not ok:
            return None
        if self.size and (f.shape[1], f.shape[0]) != tuple(self.size):
            f = cv2.resize(f, tuple(self.size), interpolation=cv2.INTER_AREA)
        self.last = f
        return f

    def read(self):
        if self.freeze:
            return self.last
        f = self._next()
        if f is not None:
            self.i += 1
        return f

    def close(self):
        self.cap.release()


def _st(c):
    return c.start or HOME


def _en(c):
    return c.end or HOME


class Director:
    def __init__(self, lib):
        self.lib = lib
        self.cur = None          # Reader of the clip she is in
        self.kind = "idle"       # idle | once | loop | until | hold (still, on a pose's frame)
        self.left = 0            # until: frames still to hold
        self.old = None          # [Reader, frames dissolved so far]: the clip she is leaving
        self.plan = []           # [[Clip, kind, frames to hold]]: what she does next, in order
        self.wait = 0            # frames the first of the plan may still wait for a frame near its pose
        self.pose = HOME         # the pose she is in between clips
        self.picked = {}         # group -> the variant played last

    def pick(self, group, pose=None):
        """A take of an animation that starts in the pose she is in (or the one named)."""
        pose = self.pose if pose is None else pose
        cs = [c for c in self.lib.groups.get(group) or [] if _st(c) == pose]
        if not cs:
            return None
        pool = [c for c in cs if c is not self.picked.get(group)] or cs
        c = random.choice(pool)
        self.picked[group] = c
        return c

    def _route(self, group, start):
        """The clips that take her from the pose `start` to a take of `group`, that take last:
        through the clips that lead from one pose to another, three at most. [] when there is no way."""
        todo, seen = [(start, [])], {start}
        while todo:
            pose, path = todo.pop(0)
            take = self.pick(group, pose)
            if take:
                return path + [take]
            if len(path) >= 3:
                continue
            for c in self.lib.clips.values():
                if _st(c) == pose and _en(c) not in seen:
                    seen.add(_en(c))
                    todo.append((_en(c), path + [c]))
        return []

    def _way_to(self, goal, start):
        """The clips that take her from the pose `start` to the pose `goal`, three at most. [] when there is no way."""
        todo, seen = [(start, [])], {start}
        while todo:
            pose, path = todo.pop(0)
            if pose == goal:
                return path
            if len(path) >= 3:
                continue
            for c in self.lib.clips.values():
                if _st(c) == pose and _en(c) not in seen:
                    seen.add(_en(c))
                    todo.append((_en(c), path + [c]))
        return []

    def cue(self, track, mode="once"):
        """She called an animation. False when she has no clip of that name. One she has, but
        cannot get to from where she is, changes nothing; neither does a way to the pose she is in."""
        group = _slug(track)
        takes = self.lib.groups.get(group)
        if not takes:
            return False
        start = _en(self.cur.clip) if self.cur else self.pose
        ways = [c for c in takes if _st(c) != _en(c)]
        if ways and not any(_st(c) == start for c in takes):  # a way to a pose, called from somewhere it does not start: what is asked for is to BE there
            goal = _en(ways[0])
            if goal == start:
                return True                                   # "sit" while she sits
            path = self._way_to(goal, start)                  # "stand" while she dances: the way out of dancing, not a detour through sitting
            if path:
                self.plan, self.wait = [[c, "once", 0] for c in path], int(WAIT_S * self.lib.fps)
            return True
        path = self._route(group, start)
        if not path:
            return True
        mode = str(mode or "once").lower()
        hold = 0
        if mode.endswith("s") and mode[:-1].replace(".", "", 1).isdigit():
            hold, mode = int(float(mode[:-1]) * self.lib.fps), "until"
        last = path[-1]
        kind = mode if mode in ("loop", "until") and _st(last) == _en(last) else "once"     # only a clip that ends where it began repeats
        self.plan = [[c, "once", 0] for c in path[:-1]] + [[last, kind, hold]]
        self.wait = int(WAIT_S * self.lib.fps)
        return True

    def _enter(self, clip, kind, hold=0, fade=False, freeze=False):
        if self.old:
            self.old[0].close()
            self.old = None
        if fade and self.cur:
            self.old = [self.cur, 0]
        elif self.cur:
            self.cur.close()
        self.cur, self.kind, self.left = Reader(clip, self.lib.size, freeze), kind, hold

    def _begin(self, fade):
        clip, kind, hold = self.plan.pop(0)
        self._enter(clip, kind, hold, fade=fade)

    def _rest(self):
        """Nothing is asked: an idle clip of the pose she is in. A pose with none holds her still
        on its frame (she sat down and no sitting idle is made yet): she does not get up unasked."""
        c = self.pick("idle", self.pose)
        if c:
            self._enter(c, "idle")
        elif self.cur:
            self._enter(self.cur.clip, "hold", freeze=True)
        else:
            self._enter(self.lib.idles()[0], "idle")

    def _near(self, pose):
        k, i = self.cur.clip.pack, self.cur.i + 1
        return not k or i >= k.n or self.lib.away(k.body[i], pose) < NEAR

    def step(self):
        """The next output frame as layers [(clip, frame index, picture, weight)]: one, or two mid-dissolve."""
        if self.plan:
            cur = self.cur
            if cur is None:
                self._begin(fade=False)
            elif self.kind == "hold" or (_st(cur.clip) == _en(cur.clip) and (self.wait <= 0 or self._near(_st(self.plan[0][0])))):
                self._begin(fade=True)                        # from a clip that stays in her pose: at a frame near it
            else:
                self.wait -= 1                                # on her way between poses: at that clip's end, not before
        if self.cur is None:
            self._rest()
        f = self.cur.read()
        if f is None:                                         # the clip ended, on its pose's frame: a plain cut
            done = self.cur.clip
            self.pose = _en(done)
            again = _st(done) == _en(done) and (self.kind == "loop" or (self.kind == "until" and self.left > 0))
            nxt = self.pick(done.group) if again and not self.plan else None
            if self.plan:
                self._begin(fade=False)
            elif nxt:
                self._enter(nxt, self.kind, self.left)
            else:
                self._rest()
            f = self.cur.read()
            if f is None:
                raise RuntimeError(f"the clip {self.cur.clip.path.name} has no frame to show")
        if self.kind == "until":
            self.left -= 1
        layers = [(self.cur.clip, self.cur.i, f, 1.0)]
        if self.old:
            r, j = self.old
            g = r.read()
            g = r.last if g is None else g
            w = (j + 1) / (DISSOLVE + 1)
            layers = [(r.clip, max(0, min(r.i, r.clip.n - 1)), g, 1 - w), (self.cur.clip, self.cur.i, f, w)]
            if j + 1 >= DISSOLVE:
                r.close()
                self.old = None
            else:
                self.old[1] = j + 1
        return layers

    def close(self):
        for r in (self.cur, self.old[0] if self.old else None):
            if r:
                r.close()


# ── the session: one stream, one voice ──────────────────────────────────────
class Session:
    def __init__(self):
        self.lock = threading.Lock()
        self.persona = _slug(_START.get("persona") or "")
        self.director = None
        self.readers = []            # queues of packets, one per reader of /stream
        self.speech = queue.Queue()
        self.gen = 0                 # a flush moves it: what is being painted for the old one is dropped
        self.stopped = {}            # sid -> when: a stopped reply's late words are taken and dropped
        self.anchor, self.sent, self.fresh = time.monotonic(), 0.0, True
        self.talking = False
        self.run = None              # this reply's numbers: seconds of voice, seconds it took

    def lib(self):
        lib = _lib(self.persona)
        if lib is None or not lib.clips:
            return None
        if self.director is None or self.director.lib is not lib:
            if self.director:
                self.director.close()
            self.director = Director(lib)
        return lib


S = Session()


def _packet(kind, jpegs, pcm=b"", fps=25, **tag):
    head = json.dumps({"kind": kind, "fps": fps, "sr": PLAY_SR, "audio": len(pcm),
                       "frames": [len(j) for j in jpegs], **tag}).encode()
    return struct.pack(">I", len(head)) + head + pcm + b"".join(jpegs)


def _send(pkt, idle=False):
    for q in list(S.readers):
        try:
            q.put_nowait((idle, pkt))
        except queue.Full:
            try:                      # a reader that fell behind: her oldest slice goes
                q.get_nowait()
                q.put_nowait((idle, pkt))
            except (queue.Empty, queue.Full):
                pass


def _jpeg(f):
    return cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, JPEG_Q])[1].tobytes()


def _mix(layers, pictures=None):
    """The layers of one output frame as one picture."""
    pics = pictures or [l[2] for l in layers]
    if len(pics) == 1:
        return pics[0]
    return cv2.addWeighted(pics[0], layers[0][3], pics[1], layers[1][3], 0)


def _focus(lib, plan):
    """Where her face is in these frames, for a small screen that frames it: (centre x, centre y,
    height) as fractions of the picture, the middle one of the frames that have a face. None with none."""
    got = []
    for layers in plan:
        clip, idx = layers[-1][0], layers[-1][1]
        k = clip.pack
        if k is not None and idx < k.n and k.has_face(idx):
            got.append(k.box[idx])
    if not got or not lib.size:
        return None
    x1, y1, x2, y2 = np.median(np.array(got), axis=0)
    W, H = lib.size
    return [round(float((x1 + x2) / 2 / W), 4), round(float((y1 + y2) / 2 / H), 4), round(float((y2 - y1) / H), 4)]


def _clock(seconds):
    """Book a slice on the stream's clock. True when it does not follow the last one."""
    fresh, S.fresh = S.fresh, False
    S.sent += seconds
    return fresh


def _idle(lib):
    plan = [S.director.step() for _ in range(IDLE_N)]
    pics = [_jpeg(_mix(layers)) for layers in plan]
    _send(_packet("idle", pics, fps=lib.fps, fresh=_clock(IDLE_N / lib.fps), lead=LEAD, focus=_focus(lib, plan)), idle=True)


def _paint(lib, plan, feats, alpha):
    """Her lips on every layer of `plan` that can carry them. Returns the pictures per frame."""
    pics = [[l[2] for l in layers] for layers in plan]
    if _lips is None or feats is None:
        return pics
    for track in (-1, 0):                                   # the clip she is in; then the one she is leaving, mid-dissolve
        todo = []
        for i, layers in enumerate(plan):
            if track == 0 and len(layers) < 2:
                continue
            clip, idx, _, _ = layers[track]
            k = clip.pack
            if k is not None and idx < k.n and k.has_face(idx) and k.talk[idx] * alpha[i] > 0.01:
                todo.append((i, clip, idx))
        if not todo:
            continue
        faces = _lips.faces([c.latent(idx) for _, c, idx in todo], feats[[i for i, _, _ in todo]], RATE)
        for (i, clip, idx), face in zip(todo, faces):
            k = clip.pack
            pics[i][track] = engine.paste(pics[i][track], face, k.box[idx], k.mask(idx), k.mbox[idx],
                                          float(k.talk[idx]) * alpha[i])
    return pics


def _say(item):
    _, a24, cues, tag, pause, gen = item
    lib = S.lib()
    if lib is None or gen != S.gen:
        return
    fps = lib.fps
    t0 = time.monotonic()
    voice = math.ceil(len(a24) / PLAY_SR * fps)              # frames under her words
    n = voice + math.ceil(pause * fps)
    a24 = np.pad(a24, (0, max(0, round(n / fps * PLAY_SR) - len(a24))))
    feats = None
    if _lips is not None:
        from scipy.signal import resample_poly
        a16 = resample_poly(a24.astype(np.float32) / 32768, 2, 3).astype(np.float32)
        feats = _lips.features(a16, fps)
        if len(feats) < n:
            import torch
            feats = torch.cat([feats, feats.new_zeros(n - len(feats), 50, 384)])
    at = {}
    for c in cues:
        at.setdefault(min(n - 1, max(0, round(c["pos"] * voice))), []).append(c)
    pcm = a24.astype("<i2")
    for b in range(0, n, SLICE):                             # a second at a time: painted, sent, then the next
        m = min(SLICE, n - b)
        plan = []
        for i in range(b, b + m):
            for c in at.get(i, ()):
                if not S.director.cue(c.get("track"), c.get("mode")):
                    _last["unknown"] += 1
            plan.append(S.director.step())
        alpha = np.ones(m, np.float32)
        if not S.talking:
            alpha[:RAMP] = np.arange(1, RAMP + 1)[:m] / (RAMP + 1)   # her painted mouth eases in at her first word
            S.talking = True
        pics = _paint(lib, plan, feats[b:b + m] if feats is not None else None, alpha)
        jpegs = [_jpeg(_mix(layers, p)) for layers, p in zip(plan, pics)]
        if gen != S.gen:
            return
        part = pcm[round(b / fps * PLAY_SR):round((b + m) / fps * PLAY_SR)].tobytes()
        _send(_packet("speech", jpegs, part, fps=fps, fresh=_clock(m / fps), focus=_focus(lib, plan), **tag))
    r = S.run = S.run or {"voice": 0.0, "took": 0.0, "chunks": 0}
    r["voice"] += n / fps
    r["took"] += time.monotonic() - t0
    r["chunks"] += 1


def _end():
    """Her reply is over: her painted mouth closes and eases out over a few silent frames."""
    lib = S.lib()
    r, S.run = S.run, None
    if r and r["took"] > 0:
        _last["speed"] = {"x_realtime": round(r["voice"] / r["took"], 1), "voice_s": round(r["voice"], 1), "chunks": r["chunks"]}
        logger.info(f"reply painted: {r['voice']:.1f} s of her voice in {r['took']:.1f} s "
                    f"({r['voice'] / r['took']:.1f}x real time, {r['chunks']} chunks, lips {LIPS})")
    if lib is None or not S.talking:
        return
    S.talking = False
    n = RAMP
    plan = [S.director.step() for _ in range(n)]
    feats = None
    if _lips is not None:
        import torch
        feats = torch.zeros(n, 50, 384, device=_lips.dev, dtype=torch.float16)
    alpha = (np.arange(n, 0, -1) / (n + 1)).astype(np.float32)
    pics = _paint(lib, plan, feats, alpha)
    silence = np.zeros(round(n / lib.fps * PLAY_SR), "<i2").tobytes()
    _send(_packet("speech", [_jpeg(_mix(l, p)) for l, p in zip(plan, pics)], silence, fps=lib.fps,
                  fresh=_clock(n / lib.fps), mute=True, sid="", device="", taken=False))


def _loop():
    while True:
        try:
            try:
                item = S.speech.get_nowait()
            except queue.Empty:
                item = None
            if item:
                if S.sent - (time.monotonic() - S.anchor) > TALK_AHEAD:
                    time.sleep(0.05)                     # far enough ahead of her voice: the rest waits its turn
                    with S.speech.mutex:
                        S.speech.queue.appendleft(item)
                    continue
                if item[0] == "say":
                    _say(item)
                elif item[0] == "end":
                    _end()
                elif item[0] == "cue" and S.lib():
                    if not S.director.cue(item[1], item[2]):
                        _last["unknown"] += 1
                continue
            if not S.readers:
                S.fresh = True
                time.sleep(0.05)
                continue
            lib = S.lib()
            if lib is None:
                time.sleep(0.5)
                continue
            now = time.monotonic()
            ahead = S.sent - (now - S.anchor)
            if ahead < -0.3:                             # nobody read her for a while, or a stall: the clock starts again
                S.anchor, S.sent, S.fresh, ahead = now, 0.0, True, 0.0
            if ahead < LEAD:
                _idle(lib)
            else:
                time.sleep(min(0.05, ahead - LEAD + 0.005))
        except Exception as e:
            logger.error(f"the stream stumbled: {type(e).__name__}: {e}")
            time.sleep(0.5)


def _flush(sid=""):
    now = time.monotonic()
    with S.lock:
        S.stopped = {k: t for k, t in S.stopped.items() if now - t < TOMB_S}
        kept = []
        while True:
            try:
                item = S.speech.get_nowait()
            except queue.Empty:
                break
            its = item[3].get("sid") if item[0] == "say" else item[1] if item[0] == "end" else ""
            if sid and its != sid:
                kept.append(item)
            elif its:
                S.stopped[its] = now
        for item in kept:
            S.speech.put(item)
        if sid:
            S.stopped[sid] = now
        S.gen += 1
        S.talking, S.run = False, None
        S.anchor, S.sent, S.fresh = now, 0.0, True
    head = json.dumps({"kind": "flush", "sid": sid}).encode()
    _send(struct.pack(">I", len(head)) + head)


def _decode(data):
    """Any audio container to mono 16-bit at 24 kHz."""
    import av
    out = []
    with av.open(io.BytesIO(data)) as c:
        rs = av.AudioResampler(format="s16", layout="mono", rate=PLAY_SR)
        for frame in c.decode(audio=0):
            out += [f.to_ndarray().reshape(-1) for f in rs.resample(frame)]
        out += [f.to_ndarray().reshape(-1) for f in rs.resample(None)]
    return np.concatenate(out).astype(np.int16) if out else np.zeros(0, np.int16)


# ── loading, downloading, prep ──────────────────────────────────────────────
def _say_bytes(label, done, total):
    _state["progress"] = {"done": done, "total": total}
    _state["phase"] = f"downloading {label}" + (f" {done / 1e9:.2f} / {total / 1e9:.2f} GB" if total > 1e8 else "")


def _lips_later():
    """Her lips could not load because the card was full: try again until they can."""
    global _lips
    import torch
    while _lips is None:
        time.sleep(30)
        try:
            _lips = engine.Lips(MODELS, LIPS)
            logger.info(f"lips ready ({LIPS}): video memory came free")
        except torch.OutOfMemoryError:
            torch.cuda.empty_cache()
        except Exception as e:
            logger.error(f"her lips could not load: {type(e).__name__}: {e}")
            return


def _load():
    global _lips
    try:
        if LIPS != "off":
            import torch
            if not torch.cuda.is_available():
                raise RuntimeError("no NVIDIA GPU that PyTorch can use here. Set Lips to Off: her clips and voice still play.")
            need = engine.missing(MODELS, LIPS) + engine.missing(MODELS, "prep")
            if need:
                _state["status"] = "downloading"
                engine.fetch(MODELS, dict.fromkeys(need), _say_bytes)
            _state.update(status="loading", phase="her lips", progress=None)
            engine.fetch_source(MODELS)
            try:
                _lips = engine.Lips(MODELS, LIPS)
            except torch.OutOfMemoryError:                    # the card is full (a video being made, a game): not a fault
                torch.cuda.empty_cache()
                logger.warning("no video memory for her lips yet (about 2 GB): her clips play, her lips wait; trying every 30 s")
                threading.Thread(target=_lips_later, daemon=True, name="lips-later").start()
            else:
                logger.info(f"lips ready ({LIPS}, detail 1/{RATE}): {torch.cuda.get_device_name(0)}, "
                            f"{torch.cuda.memory_allocated() / 2**30:.2f} GB held")
        _state.update(status="ready", phase="", progress=None)
    except Exception as e:
        _state.update(status="error", error=f"{e}", phase="", progress=None)
        logger.error(f"could not start: {type(e).__name__}: {e}")
        return
    threading.Thread(target=_loop, daemon=True, name="stream").start()
    threading.Thread(target=_prep_loop, daemon=True, name="prep").start()
    if S.persona:
        _scan(S.persona)


def _scan(persona):
    lib = _lib(persona)
    if lib is None:
        return None
    with _libs_lock:
        lib.scan()
    if LIPS != "off":
        for c in lib.unprepped():
            _prep_q.put((lib, c))
        _prep_now["left"] = _prep_q.qsize()
    return lib


def _prep_loop():
    prep = None
    while True:
        try:
            lib, clip = _prep_q.get(timeout=5)
        except queue.Empty:
            if prep is not None:                          # the queue ran dry: the GPU is her lips' alone again
                prep = None
                import torch
                torch.cuda.empty_cache()
            continue
        _prep_now.update(clip=clip.name, left=_prep_q.qsize() + 1)
        try:
            if clip.pack is None and lib.clips.get(clip.name) is clip:
                while not S.speech.empty():               # her words first
                    time.sleep(0.2)
                prep = prep or engine.Prep(MODELS)
                t0 = time.monotonic()
                engine.save_pack(lib.pack_path(clip), prep.clip(clip.path, lib.size))
                with _libs_lock:
                    lib.load_packs()
                _prep_now["waiting"] = ""
                logger.info(f"a clip prepped: {clip.n} frames in {time.monotonic() - t0:.1f} s, {_prep_q.qsize()} to go")
        except Exception as e:
            if type(e).__name__ == "OutOfMemoryError":       # the card is full (her voice, a model, a game): not this clip's fault
                import torch
                prep = None
                torch.cuda.empty_cache()
                if not _prep_now["waiting"]:
                    logger.warning("prep is waiting for video memory (about 1.2 GB free); it tries again every 30 s")
                _prep_now["waiting"] = "waiting for about 1.2 GB of free video memory"
                _prep_q.put((lib, clip))
                time.sleep(30)
            else:
                logger.error(f"a clip could not be prepped: {type(e).__name__}: {e}")
                clip.failed = f"{type(e).__name__}: {e}"[:200]
        _prep_now.update(clip="", left=_prep_q.qsize())


# ── the clip maker's eye: a made clip, or a home picture, read into numbers ──
_eye = {"pose": None}
_eye_lock = threading.Lock()                  # one at a time: it is eight CPU threads


def _under_clips(rel):
    """A path the maker names, as a file under user/vidavatar and nowhere else."""
    p = (CLIPS / str(rel or "")).resolve()
    if CLIPS.resolve() not in p.parents or not p.is_file():
        raise ValueError("no such file among her clips")
    return p


def _eye_pose(download=True):
    """The pose tracker on the CPU, made once. None when its file is not here and may not be fetched now."""
    if _eye["pose"] is None:
        if not (MODELS / engine.FILES["pose"][2]).exists():
            if not download:
                return None
            engine.fetch(MODELS, ["pose"])                # her lips may be off: this one file is all the eye needs
        _eye["pose"] = engine.Pose(MODELS / engine.FILES["pose"][2])
    return _eye["pose"]


def _measure(body):
    want = json.loads(body or b"{}")
    home = _under_clips(want.get("home"))
    with _eye_lock:
        eye = _eye_pose()
        while not S.speech.empty():                       # her words first
            time.sleep(0.2)
        if want.get("clip"):
            return engine.measure(_under_clips(want["clip"]), home, eye, _under_clips(want["to"]) if want.get("to") else None)
        return engine.still(home, eye)[1]


def _vram():
    """Video memory this service's own tensors hold now, and the most they have held, in GB.
    (The card's own count for the process is some 0.3-0.5 GB more: the CUDA runtime itself.) None with her lips off."""
    if LIPS == "off" or "torch" not in sys.modules:
        return None
    import torch
    return {"held": round(torch.cuda.memory_allocated() / 2 ** 30, 2), "peak": round(torch.cuda.max_memory_allocated() / 2 ** 30, 2)}


# ── HTTP ────────────────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def _ours(self, write=False):
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return False                                  # a page elsewhere, pointed here by its own DNS
        return not write or self.headers.get(HEADER) == "1"

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not self._ours():
            return self._json({"error": "not from here"}, 403)
        if url.path == "/health":
            return self._json({**_state, "lips": LIPS, "lips_ready": _lips is not None, "detail": RATE, "vram": _vram(),
                               "persona": S.persona, "readers": len(S.readers), "prep": dict(_prep_now), **_last})
        if url.path == "/library":
            lib = _lib(q.get("persona") or S.persona)
            if lib is None:
                return self._json({"persona": "", "clips": [], "names": []})
            return self._json({"persona": lib.persona, "size": lib.size, "fps": lib.fps, "names": lib.names(), "poses": sorted(lib.refs),
                               "idle": len(lib.groups.get("idle", [])), "clips": lib.describe(), "prep": dict(_prep_now)})
        if url.path == "/sheet":                          # a made clip as numbered stills, for a model that sees pictures
            try:
                jpg = engine.sheet(_under_clips(q.get("clip")))
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"[:200]}, 400)
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpg)))
            self.end_headers()
            self.wfile.write(jpg)
            return
        if url.path == "/frame":                          # a clip's last frame as a PNG: a pose is pegged from it
            try:
                png = engine.last_frame(_under_clips(q.get("clip")))
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"[:200]}, 400)
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(png)))
            self.end_headers()
            self.wfile.write(png)
            return
        if url.path == "/stream":
            q_ = queue.Queue(maxsize=READER_QUEUE)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            S.readers.append(q_)
            try:
                while True:
                    try:
                        _, pkt = q_.get(timeout=2)
                    except queue.Empty:
                        pkt = struct.pack(">I", 15) + b'{"kind":"beat"}'      # a quiet stream still shows it is alive
                    self.wfile.write(pkt)
                    self.wfile.flush()
            except OSError:
                pass
            finally:
                S.readers.remove(q_)
            return
        self._json({"error": "unknown"}, 404)

    def do_POST(self):
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if not self._ours(write=True):
            return self._json({"error": "not from here"}, 403)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if url.path == "/scan":
            lib = _scan(q.get("persona") or S.persona)
            return self._json({"clips": len(lib.clips) if lib else 0, "prep": dict(_prep_now)})
        if url.path == "/persona":
            name = _slug(q.get("name"))
            if name != S.persona:
                S.persona = name
                if name and _state["status"] == "ready":
                    _scan(name)
            return self._json({"persona": S.persona})
        if url.path == "/measure":                        # {home, clip?}: paths under user/vidavatar
            try:
                return self._json(_measure(body))
            except Exception as e:
                return self._json({"error": f"{type(e).__name__}: {e}"[:200]}, 400)
        if _state["status"] != "ready":
            return self._json({"taken": False, "why": _state["status"]})
        if url.path == "/speak":
            sid = q.get("sid") or ""
            if sid in S.stopped and time.monotonic() - S.stopped[sid] < TOMB_S:
                return self._json({"taken": True, "why": "stopped"})          # a stopped reply's late words: spoken nowhere
            if not S.readers or S.lib() is None:
                return self._json({"taken": False, "why": "nobody watches" if not S.readers else "no clips for this persona"})
            try:
                a24 = _decode(body)
                cues = json.loads(self.headers.get("X-Cues") or "[]")
                chars = max(1, int(self.headers.get("X-Chars") or 1))
            except Exception as e:
                return self._json({"taken": False, "why": f"unreadable ({type(e).__name__})"})
            if not len(a24):
                return self._json({"taken": False, "why": "no sound in it"})
            take = q.get("take") == "1"
            cues = [{"track": c.get("track"), "mode": c.get("mode"), "pos": min(1.0, max(0.0, float(c.get("pos") or 0) / chars))}
                    for c in cues if isinstance(c, dict)]
            tag = {"sid": sid, "device": q.get("device") or "", "taken": take, "mute": not take}
            S.speech.put(("say", a24, cues, tag, min(3.0, float(q.get("pause") or 0) / 1000), S.gen))
            return self._json({"taken": take, "why": ""})
        if url.path == "/cue":
            try:
                c = json.loads(body or b"{}")
            except ValueError:
                c = {}
            S.speech.put(("cue", c.get("track"), c.get("mode")))
            return self._json({"ok": True})
        if url.path == "/end":
            S.speech.put(("end", q.get("sid") or ""))
            return self._json({"ok": True})
        if url.path == "/flush":
            _flush(q.get("sid") or "")
            return self._json({"ok": True})
        self._json({"error": "unknown"}, 404)

    def log_message(self, *args):
        pass                                              # never her words, never a chat's name


if __name__ == "__main__":
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    srv.daemon_threads = True
    threading.Thread(target=_load, daemon=True, name="load").start()
    logger.info(f"video avatar service on 127.0.0.1:{PORT} (lips {LIPS}, models in {MODELS})")
    srv.serve_forever()
