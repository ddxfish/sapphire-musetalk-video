"""The video avatar's engine: what a clip is taught once (prep) and her lips, live.

Runs in the plugin's own environment (server.py, bench.py); nothing of Sapphire is
imported here. MuseTalk 1.5 does the mouth: its UNet reads a 256 px crop of her face
with the lower half masked, a reference of the same crop, and 200 ms of her voice as
whisper features, and answers the crop with the mouth her voice asks for. One step,
no memory from frame to frame.

Nothing ships with the plugin: the weights and the two files of MuseTalk's source
that prep uses (its face-parsing net and its mask rule) are fetched on first use
into the models folder (`fetch`).

Measured in the spike (RTX 5090): the tiny decoder 3.95 ms of GPU a frame at batch 4,
the stock one 10.4; a UNet call costs about 10 ms whatever the batch, so batch 1 is
the trap. The model only works at the 256 px it was trained at (192 and 128 smear).
Upstream's own loader puts the 3.4 GB checkpoint on the GPU beside an fp32 model
(6.8 GB for 1.8 GB of weights): `Lips` halves on the CPU first.
"""
import hashlib
import io
import json
import math
import shutil
import sys
import tarfile
import threading
import urllib.request
from pathlib import Path

import cv2
import numpy as np

ENGINE_REPO = "TMElyralab/MuseTalk"
ENGINE_SHA = "2536eaf06b85f775d8e04b7fd81bf6699155a58d"      # 2026-11-19, the commit the spike ran
ENGINE_KEEP = ("LICENSE", "NOTICE", "musetalk/utils/__init__.py", "musetalk/utils/blending.py", "musetalk/utils/face_parsing/")
DONE = ".complete"
HF = "https://huggingface.co/{}/resolve/main/{}"
# name -> (HF repo, file there, path under the models folder, first 16 of its sha256 or "")
FILES = {
    "unet":        ("TMElyralab/MuseTalk", "musetalkV15/unet.pth", "musetalkV15/unet.pth", "7ebf6c98c181e208"),
    "unet.json":   ("TMElyralab/MuseTalk", "musetalkV15/musetalk.json", "musetalkV15/musetalk.json", ""),
    "whisper":     ("openai/whisper-tiny", "model.safetensors", "whisper/model.safetensors", "7ebd0e69e78190ff"),
    "whisper.cfg": ("openai/whisper-tiny", "config.json", "whisper/config.json", ""),
    "whisper.pre": ("openai/whisper-tiny", "preprocessor_config.json", "whisper/preprocessor_config.json", ""),
    "tiny":        ("madebyollin/taesd", "diffusion_pytorch_model.safetensors", "taesd/diffusion_pytorch_model.safetensors", "db169d69145ec4ff"),
    "tiny.cfg":    ("madebyollin/taesd", "config.json", "taesd/config.json", ""),
    "vae":         ("stabilityai/sd-vae-ft-mse", "diffusion_pytorch_model.safetensors", "sd-vae/diffusion_pytorch_model.safetensors", "a1d993488569e928"),
    "vae.cfg":     ("stabilityai/sd-vae-ft-mse", "config.json", "sd-vae/config.json", ""),
    "pose":        ("yzd-v/DWPose", "dw-ll_ucoco_384.onnx", "dwpose/dw-ll_ucoco_384.onnx", "724f4ff2439ed61a"),
    "parse":       ("ManyOtherFunctions/face-parse-bisent", "79999_iter.pth", "face-parse/79999_iter.pth", "468e13ca13a9b43c"),
}
NEEDS = {
    "prep": ("pose", "vae", "vae.cfg", "parse"),
    "fast": ("unet", "unet.json", "whisper", "whisper.cfg", "whisper.pre", "tiny", "tiny.cfg"),
    "sharp": ("unet", "unet.json", "whisper", "whisper.cfg", "whisper.pre", "vae", "vae.cfg"),
}

FACE = slice(23, 91)        # the 68 face points among DWPose's 133
BODY = slice(0, 17)         # the body's 17: her pose, for "is she near home"
EXTRA_MARGIN = 10           # MuseTalk 1.5: the crop reaches this far under her chin
FACE_MIN = 0.55             # mean score of her face's points under this: no face to paint on (the back of her head)
TURN_REST, TURN_FULL = 0.80, 0.55   # how far her nose sits off the middle of her jaw (0 centred, 1 at its edge):
                                    # past REST her lips rest, under FULL they are all there, a fade between.
                                    # Read off the spin clip: 0.5 is a three-quarter view the model still paints well,
                                    # 0.8 and over is the profile it smears
FACE_PX = 56                # a face narrower than this is not painted on (the model would work from a smudge)
SMOOTH = 4                  # talkable is eased over this many frames each way: her mouth never pops


# ── fetching ────────────────────────────────────────────────────────────────
def _sha16(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()[:16]


def missing(models, what):
    """Names from NEEDS[what] not yet in the models folder."""
    return [n for n in NEEDS[what] if not (Path(models) / FILES[n][2]).exists()]


def fetch(models, names, say=lambda label, done, total: None):
    """Download what is not there. Resumable (a .part beside the target, renamed when
    whole and its hash is the one written above). `say(label, done, total)` as bytes land."""
    models = Path(models)
    for n in names:
        repo, file, rel, sha = FILES[n]
        dest = models / rel
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        have = part.stat().st_size if part.exists() else 0
        req = urllib.request.Request(HF.format(repo, file), headers={"User-Agent": "sapphire-plugin",
                                     **({"Range": f"bytes={have}-"} if have else {})})
        with urllib.request.urlopen(req, timeout=60) as r:
            if have and r.status != 206:                      # the server sent it whole: start over
                have = 0
            total = have + int(r.headers.get("Content-Length") or 0)
            with open(part, "ab" if have else "wb") as f:
                done = have
                while True:
                    block = r.read(1 << 20)
                    if not block:
                        break
                    f.write(block)
                    done += len(block)
                    say(file, done, total)
        if sha and _sha16(part) != sha:
            part.unlink()
            raise RuntimeError(f"{file} from {repo} is not the file this plugin was built with (its hash differs). Nothing was kept.")
        part.rename(dest)


def fetch_source(models):
    """The few files of MuseTalk's source prep imports, from the pinned commit. Returns the folder."""
    dest = Path(models) / "engine" / ENGINE_SHA[:12]
    if (dest / DONE).exists():
        return dest
    part = dest.with_name(dest.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    url = f"https://codeload.github.com/{ENGINE_REPO}/tar.gz/{ENGINE_SHA}"
    with urllib.request.urlopen(url, timeout=120) as r, tarfile.open(fileobj=io.BytesIO(r.read()), mode="r:gz") as t:
        keep = []
        for m in t.getmembers():
            rel = m.name.split("/", 1)[1] if "/" in m.name else ""
            if rel and any(rel == k or (k.endswith("/") and rel.startswith(k)) for k in ENGINE_KEEP):
                m.name = rel
                keep.append(m)
        t.extractall(part, members=keep, filter="data")
    (part / DONE).touch()
    shutil.rmtree(dest, ignore_errors=True)
    part.rename(dest)
    return dest


# ── reading a clip ──────────────────────────────────────────────────────────
def probe(path):
    """(width, height, fps, frames) of a clip."""
    cap = cv2.VideoCapture(str(path))
    try:
        return (int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
                float(cap.get(cv2.CAP_PROP_FPS) or 0), int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0))
    finally:
        cap.release()


def frames_of(path, size=None):
    """Every frame of a clip, BGR, in order; `size` (w, h) = the library's, when the clip's differs."""
    cap = cv2.VideoCapture(str(path))
    try:
        while True:
            ok, f = cap.read()
            if not ok:
                return
            if size and (f.shape[1], f.shape[0]) != tuple(size):
                f = cv2.resize(f, tuple(size), interpolation=cv2.INTER_AREA)
            yield f
    finally:
        cap.release()


# ── her pose and her face's points ──────────────────────────────────────────
class Pose:
    """DWPose (the whole body's 133 points) through onnxruntime on the CPU. The same
    weights MuseTalk reads through mmpose, which has no build for a new torch.
    The model takes RGB (rtmlib's own wrapper hands it BGR)."""
    SIZE = (288, 384)
    MEAN = np.array((123.675, 116.28, 103.53), np.float32)
    STD = np.array((58.395, 57.12, 57.375), np.float32)

    def __init__(self, path, threads=8):
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.add_session_config_entry("session.intra_op.allow_spinning", "0")   # spinning workers starve every stage after this one
        self.net = ort.InferenceSession(str(path), sess_options=so, providers=["CPUExecutionProvider"])
        self.inp = self.net.get_inputs()[0].name

    def __call__(self, frames, boxes=None, batch=8):
        """(points (n, 133, 2) in the frame's pixels, scores (n, 133)). `boxes`: where to look
        in each frame (x1, y1, x2, y2), else the whole frame."""
        from rtmlib.tools.pose_estimation.post_processings import get_simcc_maximum
        from rtmlib.tools.pose_estimation.pre_processings import bbox_xyxy2cs, top_down_affine
        pts, scores = [], []
        for b in range(0, len(frames), batch):
            x, where = [], []
            for i in range(b, min(b + batch, len(frames))):
                f = frames[i]
                box = boxes[i] if boxes is not None else (0, 0, f.shape[1], f.shape[0])
                center, scale = bbox_xyxy2cs(np.array(box, np.float32), padding=1.25)
                img, scale = top_down_affine(self.SIZE, scale, center, f)
                x.append(((img[..., ::-1] - self.MEAN) / self.STD).transpose(2, 0, 1))
                where.append((center, scale))
            sx, sy = self.net.run(None, {self.inp: np.ascontiguousarray(np.stack(x), np.float32)})
            locs, vals = get_simcc_maximum(sx, sy)
            for k, (center, scale) in enumerate(where):
                pts.append(locs[k] / 2.0 / self.SIZE * scale + center - scale / 2)
                scores.append(vals[k])
        return np.array(pts, np.float32), np.array(scores, np.float32)


def face_boxes(frames, pose):
    """Per frame: her face's 68 points (looked at twice: found in the whole frame, then read
    again zoomed in so they get real pixels), the mean score of that second look, and her
    body's points from the first. A frame with no face keeps zeros and a score of 0."""
    kp, sc = pose(frames)
    H, W = frames[0].shape[:2]
    zoom, idx = [], []
    for i in range(len(frames)):
        if sc[i, FACE].mean() < FACE_MIN:
            continue
        f = kp[i, FACE]
        x1, y1, x2, y2 = f[:, 0].min(), f[:, 1].min(), f[:, 0].max(), f[:, 1].max()
        s = max(x2 - x1, y2 - y1)
        if s < 8:
            continue
        zoom.append((max(0, x1 - s), max(0, y1 - s), min(W, x2 + s), min(H, y2 + s)))
        idx.append(i)
    lm = np.zeros((len(frames), 68, 2), np.float32)
    score = np.zeros(len(frames), np.float32)
    if idx:
        kp2, sc2 = pose([frames[i] for i in idx], zoom)
        for k, i in enumerate(idx):
            lm[i], score[i] = kp2[k, FACE], sc2[k, FACE].mean()
    body = np.concatenate([kp[:, BODY] / (W, H), sc[:, BODY, None]], axis=2).astype(np.float32)
    return lm, score, body


def crop_box(lm, H):
    """MuseTalk's crop from the 68 points: jaw to jaw, from as far above the nose bridge as her
    chin is below it, down to her chin and a little under. None when the points make no box."""
    p = lm.astype(np.int32)
    half = p[29]
    upper = max(0, half[1] - (p[:, 1].max() - half[1]))
    x1, y1, x2, y2 = int(p[:, 0].min()), int(upper), int(p[:, 0].max()), int(p[:, 1].max())
    if y2 - y1 <= 0 or x2 - x1 <= 0 or x1 < 0:
        return None
    return x1, y1, x2, min(y2 + EXTRA_MARGIN, H)


def turn(lm):
    """How far she is turned: where her nose tip sits between the two ends of her jaw,
    0 = the middle (facing us), 1 = at an end (a profile, where the model smears her jaw)."""
    left, right, nose = lm[0, 0], lm[16, 0], lm[30, 0]
    w = right - left
    if abs(w) < 1:
        return 1.0
    return float(min(1.0, abs((nose - left) / w - 0.5) * 2))


def talkable(lm, score, boxes):
    """0..1 per frame: how much of a painted mouth this frame can carry. 0 with no face,
    a face too small, or too far turned; eased in time so a turning head fades her lips."""
    n = len(score)
    t = np.zeros(n, np.float32)
    for i in range(n):
        if boxes[i] is None or boxes[i][2] - boxes[i][0] < FACE_PX:
            continue
        seen = min(1.0, max(0.0, (score[i] - FACE_MIN) / 0.2))
        facing = min(1.0, max(0.0, (TURN_REST - turn(lm[i])) / (TURN_REST - TURN_FULL)))
        t[i] = seen * facing
    lo = np.array([t[max(0, i - SMOOTH):i + SMOOTH + 1].min() for i in range(n)], np.float32)   # the worst nearby frame decides ...
    k = np.ones(2 * SMOOTH + 1, np.float32) / (2 * SMOOTH + 1)
    return np.convolve(np.pad(lo, SMOOTH, mode="edge"), k, mode="valid").astype(np.float32)  # ... and the change is eased


# ── the clip maker's measurements ───────────────────────────────────────────
def away(a, b, least=0.3):
    """How far apart two poses are: the mean distance of the body points both see, as a
    share of the frame. 1.0 when too few are seen to say. `least`: how sure the tracker must
    be of a point for it to count (a knee it half-sees under crossed legs lands anywhere:
    one such point moved a seated clip from 0.001 to 0.024)."""
    ok = (a[:, 2] > least) & (b[:, 2] > least)
    return float(np.linalg.norm(a[ok, :2] - b[ok, :2], axis=1).mean()) if ok.sum() >= 4 else 1.0


def fit(frame, size):
    """A picture at a clip's size the way ComfyUI brings it there: scaled to cover, the middle
    kept. (Squeezed to fit instead, a picture a few pixels off the clip's shape reads as a
    pose a little off.)"""
    W, H = size
    if (frame.shape[1], frame.shape[0]) == (W, H):
        return frame
    k = max(W / frame.shape[1], H / frame.shape[0])
    r = cv2.resize(frame, (max(W, round(frame.shape[1] * k)), max(H, round(frame.shape[0] * k))), interpolation=cv2.INTER_AREA)
    x, y = (r.shape[1] - W) // 2, (r.shape[0] - H) // 2
    return r[y:y + H, x:x + W]


def _face(frame, box, size=96):
    return cv2.resize(frame[box[1]:box[3], box[0]:box[2]], (size, size), interpolation=cv2.INTER_AREA).astype(np.int16)


def still(path, pose, size=None):
    """A home picture read the way a clip is: (frame, numbers). Numbers: w, h, face (was one
    found), face_px (its width), turn (0 facing us .. 1 profile), mouth (how open, against her
    face's height), body (how many of her 17 body points are in view)."""
    frame = cv2.imread(str(path))
    if frame is None:
        raise ValueError("that file is not a picture this can read")
    if size:
        frame = fit(frame, size)
    lm, score, body = face_boxes([frame], pose)
    box = crop_box(lm[0], frame.shape[0]) if score[0] > 0 else None
    out = {"w": frame.shape[1], "h": frame.shape[0], "face": box is not None, "face_px": 0, "turn": 1.0, "mouth": 0.0,
           "body": int((body[0][:, 2] > 0.3).sum())}
    if box:
        out.update(face_px=int(box[2] - box[0]), turn=round(turn(lm[0]), 2),
                   mouth=round(float(abs(lm[0, 66, 1] - lm[0, 62, 1]) / max(1.0, box[3] - box[1])), 3))
    return frame, out, (lm[0], body[0], box)


def last_frame(path):
    """A clip's last frame as PNG bytes: the picture a new pose is pegged from."""
    last = None
    for f in frames_of(path):
        last = f
    if last is None:
        raise ValueError("no frames could be read from this file")
    ok, png = cv2.imencode(".png", last)
    return png.tobytes()


def measure(path, home, pose, to=None):
    """What a made clip is judged on, as numbers (the clip maker decides what they mean).
    `home` is the picture of the pose it starts in; `to` the one it ends in, when that is another.
      start, end   her pose on the first frame against `home`, on the last against `to` (else `home`)
      seam         her pose on the last frame against the first
      face_seam    her face on the last frame, mean pixel difference (0-255): against the first
                   frame's, or against `to`'s when the clip ends in another pose
      face_home    her face on the first frame against the home picture's
      face_end     her face on the last frame against the home picture's (has she stayed herself)
      zoom         her face's width on the last frame over the first's (1.0: the camera held still)
      peak, wrist  how far her body, and a wrist, get from the first frame at most
      mouth        how far her own mouth opens beyond the first frame, where she faces us (90th percentile)
      lost         the share of frames with no face found
      face_px, frames, fps, w, h, seconds"""
    frames = list(frames_of(path))
    if len(frames) < 2:
        raise ValueError("no frames could be read from this file")
    n, (H, W) = len(frames), frames[0].shape[:2]
    lm, score, body = face_boxes(frames, pose)
    boxes = [crop_box(lm[i], H) if score[i] > 0 else None for i in range(n)]
    talk = talkable(lm, score, boxes)
    hframe, _, (_, hbody, hbox) = still(home, pose, (W, H))
    tframe, _, (_, tbody, tbox) = still(to, pose, (W, H)) if to else (hframe, None, (None, hbody, hbox))
    dist = [away(body[i], body[0]) for i in range(n)]
    gap = np.array([abs(lm[i, 66, 1] - lm[i, 62, 1]) / max(1.0, boxes[i][3] - boxes[i][1]) if boxes[i] else 0.0 for i in range(n)])
    facing = talk > 0.5
    px = lambda a, b: float(np.abs(a - b).mean())
    b0, b1 = boxes[0], boxes[-1]
    widths = [b[2] - b[0] for b in boxes if b]
    SURE = 0.5                                                # a clip's ends are held against a picture on the points the tracker is sure of
    w, h, fps, _ = probe(path)
    return {"frames": n, "fps": round(fps or 0, 2), "w": W, "h": H, "seconds": round(n / (fps or 25), 1),
            "start": round(away(body[0], hbody, SURE), 4), "end": round(away(body[-1], tbody, SURE), 4), "seam": round(dist[-1], 4),
            "face_end": round(px(_face(frames[-1], b1), _face(hframe, hbox)), 1) if b1 and hbox else None,
            "zoom": round((b1[2] - b1[0]) / max(1, b0[2] - b0[0]), 2) if b0 and b1 else None,
            "face_seam": (round(px(_face(tframe, tbox), _face(frames[-1], tbox)), 1) if tbox else None) if to
                         else (round(px(_face(frames[0], b0), _face(frames[-1], b0)), 1) if b0 else None),
            "face_home": round(px(_face(frames[0], b0), _face(hframe, b0)), 1) if b0 else None,
            "peak": round(max(dist), 3),
            "wrist": round(max(float(np.linalg.norm(body[:, k, :2] - body[0, k, :2], axis=1).max()) for k in (9, 10)), 3),
            "mouth": round(float(np.percentile(np.clip(gap[facing] - gap[0], 0, None), 90)), 3) if facing.any() else 0.0,
            "lost": round(float((score == 0).mean()), 2), "face_px": int(np.median(widths)) if widths else 0}


def sheet(path, n=8, cell=640):
    """A clip as one picture for a model that sees stills: `n` frames spread start to end,
    numbered in time order, in two rows. JPEG bytes."""
    frames = list(frames_of(path))
    if len(frames) < 2:
        raise ValueError("no frames could be read from this file")
    pick = [frames[round(i * (len(frames) - 1) / (n - 1))] for i in range(n)]
    h, w = pick[0].shape[:2]
    k = cell / max(h, w)
    tiles = []
    for i, f in enumerate(pick, 1):
        t = cv2.resize(f, (max(1, round(w * k)), max(1, round(h * k))), interpolation=cv2.INTER_AREA)
        cv2.rectangle(t, (0, 0), (46, 46), (0, 0, 0), -1)
        cv2.putText(t, str(i), (10, 36), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2, cv2.LINE_AA)
        tiles.append(t)
    cols = (n + 1) // 2
    blank = np.zeros_like(tiles[0])
    rows = [np.hstack((tiles[r * cols:(r + 1) * cols] + [blank] * cols)[:cols]) for r in range(2)]
    ok, jpg = cv2.imencode(".jpg", np.vstack(rows), [cv2.IMWRITE_JPEG_QUALITY, 88])
    return jpg.tobytes()


# ── prep: what a clip is taught once ────────────────────────────────────────
class Prep:
    """The models prep needs, loaded once for a run of clips: her pose (CPU), the VAE's
    encoder and the face parser (GPU, about 1 GB)."""

    def __init__(self, models, device="cuda"):
        import torch
        from diffusers import AutoencoderKL
        models = Path(models)
        self.torch, self.dev = torch, torch.device(device)
        self.pose = Pose(models / FILES["pose"][2])
        self.vae = AutoencoderKL.from_pretrained(str(models / "sd-vae"), torch_dtype=torch.float16).to(self.dev).eval()
        src = fetch_source(models)
        if str(src) not in sys.path:
            sys.path.insert(0, str(src))
        from musetalk.utils import blending, face_parsing
        from musetalk.utils.face_parsing import resnet
        resnet.Resnet18.init_weight = lambda self, *a, **k: None      # the checkpoint below holds the whole net: no resnet18 file
        weights = str(models / FILES["parse"][2])

        class Parser(face_parsing.FaceParsing):
            def model_init(self, *a, **k):
                return face_parsing.FaceParsing.model_init(self, resnet_path="", model_pth=weights)

        self.parser = Parser(left_cheek_width=90, right_cheek_width=90)
        self.mask_of = blending.get_image_prepare_material

    def latents(self, crops):
        """MuseTalk's reference for each 256 px crop (BGR): the crop with its lower half
        masked, and the crop whole, as VAE latents side by side. (n, 8, 32, 32) fp16."""
        torch = self.torch
        out = []
        half = torch.zeros(1, 1, 256, 256, device=self.dev)
        half[:, :, :128] = 1
        with torch.no_grad():
            for b in range(0, len(crops), 4):                         # 8 images a pass: 16 crops took 2.2 GB, too much beside her voice on a small card
                x = torch.from_numpy(np.stack(crops[b:b + 4])[..., ::-1].copy()).to(self.dev).permute(0, 3, 1, 2).float() / 255
                both = torch.cat([(x * half - 0.5) / 0.5, (x - 0.5) / 0.5]).half()
                z = self.vae.encode(both).latent_dist.sample() * self.vae.config.scaling_factor
                n = len(x)
                out.append(torch.cat([z[:n], z[n:]], dim=1).cpu().numpy())
        return np.concatenate(out).astype(np.float16) if out else np.zeros((0, 8, 32, 32), np.float16)

    def clip(self, path, size=None, say=lambda stage, done, total: None):
        """Everything the director and her lips need of one clip, as arrays (see save_pack)."""
        frames = list(frames_of(path, size))
        if not frames:
            raise ValueError("no frames could be read from this file")
        n, (H, W) = len(frames), frames[0].shape[:2]
        say("pose", 0, n)
        lm, score, body = face_boxes(frames, self.pose)
        boxes = [crop_box(lm[i], H) if score[i] > 0 else None for i in range(n)]
        talk = talkable(lm, score, boxes)
        have = [i for i in range(n) if boxes[i] is not None]
        say("face", 0, n)
        crops = [cv2.resize(frames[i][boxes[i][1]:boxes[i][3], boxes[i][0]:boxes[i][2]], (256, 256),
                            interpolation=cv2.INTER_LANCZOS4) for i in have]
        lat = np.zeros((n, 8, 32, 32), np.float16)
        if have:
            lat[have] = self.latents(crops)
        box = np.full((n, 4), -1, np.int32)
        mbox = np.zeros((n, 4), np.int32)
        shapes = np.zeros((n, 2), np.int32)
        masks = []
        for k, i in enumerate(have):
            m, mb = self.mask_of(frames[i], list(boxes[i]), fp=self.parser, mode="jaw")
            box[i], mbox[i], shapes[i] = boxes[i], mb, m.shape
            masks.append(np.ascontiguousarray(m, np.uint8).ravel())
            if k % 25 == 0:
                say("mask", k, len(have))
        gap = np.zeros(n, np.float32)            # how open her own mouth is in the clip (inner lips), against her face's height
        for i in have:
            gap[i] = abs(lm[i, 66, 1] - lm[i, 62, 1]) / max(1.0, boxes[i][3] - boxes[i][1])
        w, h, fps, _ = probe(path)
        return {"latents": lat, "box": box, "mbox": mbox, "mask_shape": shapes,
                "mask_data": np.concatenate(masks) if masks else np.zeros(0, np.uint8),
                "talk": talk, "body": body, "gap": gap,
                "meta": np.array(json.dumps({"frames": n, "w": W, "h": H, "fps": fps, "src_w": w, "src_h": h,
                                             "faces": len(have)}))}


def save_pack(path, pack):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part.npz")
    np.savez_compressed(tmp, **pack)
    tmp.replace(path)


class Pack:
    """A clip's prep, read back. `mask(i)` is that frame's paste mask (None with no face)."""

    def __init__(self, path):
        z = np.load(path, allow_pickle=False)
        self.latents, self.box, self.mbox, self.talk, self.body, self.gap = (
            z["latents"], z["box"], z["mbox"], z["talk"], z["body"], z["gap"])
        self.meta = json.loads(str(z["meta"]))
        self._shape, self._data = z["mask_shape"], z["mask_data"]
        sizes = self._shape[:, 0].astype(np.int64) * self._shape[:, 1]
        self._at = np.concatenate([[0], np.cumsum(sizes)])
        self.n = len(self.talk)

    def has_face(self, i):
        return self.box[i, 0] >= 0

    def mask(self, i):
        if not self.has_face(i):
            return None
        h, w = self._shape[i]
        return self._data[self._at[i]:self._at[i + 1]].reshape(h, w)


def paste(frame, face, box, mask, mbox, alpha=1.0):
    """Her painted face (256 px, BGR) back onto a copy of the frame: MuseTalk's own paste,
    on the crop alone (upstream round-trips the whole frame through PIL; this is bit-identical
    at alpha 1 and a fifth of the time). `alpha` thins the mask: her lips fading as she turns."""
    x1, y1, x2, y2 = (int(v) for v in box)
    xs, ys, xe, ye = (int(v) for v in mbox)
    H, W = frame.shape[:2]
    out = frame.copy()
    a, b, c, d = max(xs, 0), max(ys, 0), min(xe, W), min(ye, H)      # the mask's box may leave the frame
    region = out[b:d, a:c]
    new = region.copy()
    face = cv2.resize(face, (x2 - x1, y2 - y1))
    fx1, fy1, fx2, fy2 = max(x1, a), max(y1, b), min(x2, c), min(y2, d)
    new[fy1 - b:fy2 - b, fx1 - a:fx2 - a] = face[fy1 - y1:fy2 - y1, fx1 - x1:fx2 - x1]
    m = mask[b - ys:d - ys, a - xs:c - xs].astype(np.uint16)
    if alpha < 1:
        m = (m * float(alpha)).astype(np.uint16)
    m = m[..., None]
    region[:] = ((new * m + region * (255 - m) + 127) // 255).astype(np.uint8)
    return out


# ── her lips, live ──────────────────────────────────────────────────────────
class Lips:
    """MuseTalk's UNet, whisper-tiny for her voice, and a decoder: "fast" = the tiny SD
    decoder (TAESD: no visible loss at these face sizes, a third of the GPU), "sharp" =
    the stock SD VAE. One call at a time (`lock`)."""

    def __init__(self, models, decoder="fast", device="cuda"):
        import torch
        from diffusers import AutoencoderKL, AutoencoderTiny, UNet2DConditionModel
        from transformers import WhisperFeatureExtractor, WhisperModel
        models = Path(models)
        self.torch, self.dev, self.decoder = torch, torch.device(device), decoder
        self.lock = threading.Lock()
        with open(models / FILES["unet.json"][2]) as fh:
            unet = UNet2DConditionModel(**json.load(fh))
        unet.load_state_dict(torch.load(models / FILES["unet"][2], map_location="cpu", weights_only=True))
        self.unet = unet.half().to(self.dev, memory_format=torch.channels_last).eval()   # halved on the CPU: 2 GB at load, not 6.8
        pe = torch.zeros(5000, 384)
        pos = torch.arange(0, 5000, dtype=torch.float).unsqueeze(1)
        div = torch.exp(torch.arange(0, 384, 2).float() * (-math.log(10000.0) / 384))
        pe[:, 0::2], pe[:, 1::2] = torch.sin(pos * div), torch.cos(pos * div)
        self.pe = pe.unsqueeze(0).half().to(self.dev)                 # MuseTalk's PositionalEncoding, as a table
        self.extract = WhisperFeatureExtractor.from_pretrained(str(models / "whisper"))
        self.whisper = WhisperModel.from_pretrained(str(models / "whisper"), torch_dtype=torch.float16).to(self.dev).eval()
        if decoder == "sharp":
            self.vae = AutoencoderKL.from_pretrained(str(models / "sd-vae"), torch_dtype=torch.float16).to(self.dev).eval()
        else:
            self.vae = AutoencoderTiny.from_pretrained(str(models / "taesd"), torch_dtype=torch.float16).to(
                self.dev, memory_format=torch.channels_last).eval()
        self.ts = torch.tensor([0], device=self.dev)

    def features(self, a16, fps):
        """Her voice (float mono, 16 kHz) as one window of whisper features per video frame:
        (frames, 50, 384). MuseTalk's own windowing: 200 ms round each frame, zeros past the ends."""
        torch = self.torch
        n = math.ceil(len(a16) / 16000 * fps)
        if n <= 0:
            return torch.zeros(0, 50, 384, device=self.dev, dtype=torch.float16)
        parts = []
        with torch.no_grad():
            for s in range(0, len(a16), 30 * 16000):
                seg = a16[s:s + 30 * 16000]
                x = self.extract(seg, return_tensors="pt", sampling_rate=16000).input_features.to(self.dev, torch.float16)
                hs = self.whisper.encoder(x, output_hidden_states=True).hidden_states
                parts.append(torch.stack(hs, dim=2)[:, :math.ceil(len(seg) / 16000 * 50)])
        f = torch.cat(parts, dim=1)                                  # (1, 50 a second, 5, 384)
        f = torch.cat([torch.zeros_like(f[:, :4]), f, torch.zeros_like(f[:, :1]).expand(-1, 16 + 2 * n, -1, -1)], dim=1)
        step = 50 / fps
        return torch.stack([f[0, math.floor(i * step):math.floor(i * step) + 10].reshape(50, 384) for i in range(n)])

    def faces(self, latents, feats, rate=1, batch=8):
        """A painted 256 px face (BGR) for each (latent, window) pair. `rate` = lip detail:
        the UNet runs on every rate-th pair and the ones between are the decoded straight
        line between their neighbours' answers."""
        torch = self.torch
        n = len(latents)
        if not n:
            return []
        out, keyed, preds = [None] * n, list(range(0, n, rate)), {}
        with self.lock, torch.no_grad():
            for b in range(0, len(keyed), batch):
                ids = keyed[b:b + batch]
                x = torch.cat([latents[i] for i in ids]).to(self.dev, torch.float16, memory_format=torch.channels_last)
                a = feats[ids] + self.pe[:, :50]
                z = self.unet(x, self.ts, encoder_hidden_states=a).sample
                for i, zi in zip(ids, z):
                    preds[i] = zi
            order = []
            for i in range(n):
                kp = i - i % rate
                kn = kp + rate if kp + rate < n else kp
                order.append(preds[kp] if kp == i or kn == kp else torch.lerp(preds[kp], preds[kn], (i % rate) / rate))
            step = 4 if self.decoder == "sharp" else batch * 2        # the stock VAE decodes 16 faces in 0.7 GB more than a small card has spare
            for b in range(0, n, step):
                z = torch.stack(order[b:b + step])
                if self.decoder == "sharp":
                    img = self.vae.decode(z / self.vae.config.scaling_factor).sample
                else:
                    img = self.vae.decode(z.contiguous(memory_format=torch.channels_last)).sample   # TAESD reads the scaled latents as they are
                img = ((img / 2 + 0.5).clamp(0, 1).permute(0, 2, 3, 1).float() * 255).round().to(torch.uint8).cpu().numpy()
                for k in range(len(img)):
                    out[b + k] = img[k][..., ::-1]
        return out
