#!/usr/bin/env python
"""bench.py -- the engine alone, no Sapphire: fetch, prep a clip, paint her lips on it.

  python bench.py fetch [fast|sharp|prep]
  python bench.py prep  clip.mp4 out.npz          # prints what prep found
  python bench.py talk  clip.mp4 pack.npz voice.wav out.mp4 [fast|sharp] [rate]
  python bench.py library <persona>               # prep a persona's whole library, the service not running
"""
import json, subprocess, sys, time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MODELS = ROOT / "user" / "models" / "vidavatar"
sys.path.insert(0, str(HERE))
import engine


def say(label, done, total):
    if total and done == total or done % (64 << 20) < (1 << 20):
        print(f"  {label}: {done >> 20} / {total >> 20} MB", flush=True)


cmd = sys.argv[1]
if cmd == "fetch":
    what = sys.argv[2] if len(sys.argv) > 2 else "fast"
    need = engine.missing(MODELS, what)
    print("missing:", need or "nothing")
    engine.fetch(MODELS, need, say)
    if what == "prep":
        print("source:", engine.fetch_source(MODELS))
elif cmd == "prep":
    import torch
    clip, out = sys.argv[2], sys.argv[3]
    t0 = time.perf_counter()
    p = engine.Prep(MODELS)
    t1 = time.perf_counter()
    stages = {}
    def stage(name, done, total, _t=[time.perf_counter(), None]):
        if name != _t[1]:
            now = time.perf_counter()
            if _t[1]:
                stages[_t[1]] = now - _t[0]
            _t[0], _t[1] = now, name
    pack = p.clip(clip, say=stage)
    stage("end", 0, 0)
    t2 = time.perf_counter()
    engine.save_pack(out, pack)
    m = json.loads(str(pack["meta"]))
    talk, box = pack["talk"], pack["box"]
    runs, cur = [], None
    for i, b in enumerate(box):
        if b[0] < 0:
            cur = [i, i] if cur is None else [cur[0], i]
        elif cur:
            runs.append(cur); cur = None
    if cur:
        runs.append(cur)
    print(json.dumps({"frames": m["frames"], "faces": m["faces"], "no_face_runs": runs,
                      "talk_full": int((talk > 0.99).sum()), "talk_none": int((talk < 0.01).sum()),
                      "face_w_median": int(np.median((box[:, 2] - box[:, 0])[box[:, 0] >= 0])) if m["faces"] else 0,
                      "load_s": round(t1 - t0, 1), "prep_s": round(t2 - t1, 1),
                      "ms_per_frame": round(1000 * (t2 - t1) / m["frames"], 1),
                      "stages_s": {k: round(v, 1) for k, v in stages.items()},
                      "vram_peak_gb": round(torch.cuda.max_memory_reserved() / 2**30, 2),
                      "pack_mb": round(Path(out).stat().st_size / 1e6, 1)}))
    if "--talk" in sys.argv:
        print("talk:", " ".join(f"{v:.1f}" for v in talk[::4]))
elif cmd == "talk":
    import cv2, librosa, torch
    clip, pk, wav, out = sys.argv[2:6]
    dec = sys.argv[6] if len(sys.argv) > 6 else "fast"
    rate = int(sys.argv[7]) if len(sys.argv) > 7 else 2
    pack = engine.Pack(pk)
    fps = round(pack.meta["fps"]) or 25
    frames = list(engine.frames_of(clip))
    lips = engine.Lips(MODELS, dec)
    a16, _ = librosa.load(wav, sr=16000)
    feats = lips.features(a16, fps)
    n = len(feats)
    src = [i % pack.n for i in range(n)]
    ok = [i for i in range(n) if pack.has_face(src[i])]
    lat = [torch.from_numpy(pack.latents[src[i]][None]) for i in ok]
    lips.faces(lat[:8], feats[ok[:8]], rate)                 # warm
    torch.cuda.synchronize(); torch.cuda.reset_peak_memory_stats(); t0 = time.perf_counter()
    got = lips.faces(lat, feats[ok], rate)
    torch.cuda.synchronize(); dt = time.perf_counter() - t0
    t1 = time.perf_counter()
    done = []
    for i in range(n):
        f = frames[src[i]]
        if i in ok and pack.talk[src[i]] > 0:
            k = ok.index(i)
            f = engine.paste(f, got[k], pack.box[src[i]], pack.mask(src[i]), pack.mbox[src[i]], float(pack.talk[src[i]]))
        done.append(f)
    dp = time.perf_counter() - t1
    H, W = frames[0].shape[:2]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(fps),
                    "-i", "-", "-i", wav, "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264", "-crf", "16",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", out],
                   input=b"".join(np.ascontiguousarray(x).tobytes() for x in done), check=True)
    print(json.dumps({"frames": n, "decoder": dec, "rate": rate, "gpu_ms_per_frame": round(1000 * dt / max(1, len(ok)), 2),
                      "x_realtime": round(len(ok) / dt / fps, 1), "paste_ms_per_frame": round(1000 * dp / n, 2),
                      "vram_peak_gb": round(torch.cuda.max_memory_reserved() / 2**30, 2)}))
elif cmd == "library":
    import os
    os.environ.setdefault("SAPPHIRE_ROOT", str(ROOT))
    import server
    lib = server.Library(server._slug(sys.argv[2]))
    todo = lib.unprepped()
    print(f"{len(lib.clips)} clips, {len(todo)} to prep")
    p = engine.Prep(MODELS) if todo else None
    for c in todo:
        t0 = time.perf_counter()
        engine.save_pack(lib.pack_path(c), p.clip(c.path, lib.size))
        print(f"  {c.name}: {c.n} frames in {time.perf_counter() - t0:.1f} s", flush=True)
    lib.load_packs()
    for row in lib.describe():
        print(f"  {row['name']}: talkable {row.get('talkable')}, {row['badges'] or 'clean'}")
