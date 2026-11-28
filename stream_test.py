#!/usr/bin/env python
"""stream_test.py -- the service alone, no Sapphire: read its stream as her screens would,
say a few lines at it with animations called, and write what came out as one mp4.

  python stream_test.py <persona> out.mp4 voice1.wav[@track[:mode]] [voice2.wav...] [--lips fast|sharp|off] [--detail medium]

`@wave` calls that animation halfway through the line. After the last line her reply
ends, then `dance` is called with no words if she has it. Prints what the stream did.
"""
import json, os, struct, subprocess, sys, threading, time
from pathlib import Path

import numpy as np
import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PORT = 5099
BASE = f"http://127.0.0.1:{PORT}"
H = {"X-VidAvatar": "1"}

args = [a for a in sys.argv[1:] if not a.startswith("--")]
opt = {sys.argv[i][2:]: sys.argv[i + 1] for i in range(1, len(sys.argv) - 1) if sys.argv[i].startswith("--")}
args = [a for a in args if a not in opt.values()]
persona, out, lines = args[0], args[1], args[2:]
env = {**os.environ, "SAPPHIRE_ROOT": str(ROOT), "SAPPHIRE_SERVICE_PORT": str(PORT),
       "SAPPHIRE_PLUGIN_SETTINGS": json.dumps({"persona": persona, "lips": opt.get("lips", "fast"),
                                               "detail": opt.get("detail", "medium")})}
srv = subprocess.Popen([sys.executable, str(HERE / "server.py")], env=env)
packets = []            # (arrival, head, pcm, [jpeg])


def read():
    r = requests.get(f"{BASE}/stream", stream=True, timeout=30)
    raw = r.raw

    def take(n):
        out = b""
        while len(out) < n:
            got = raw.read(n - len(out))
            if not got:
                raise EOFError
            out += got
        return out
    try:
        while True:
            head = json.loads(take(struct.unpack(">I", take(4))[0]))
            pcm = take(head.get("audio", 0))
            packets.append((time.monotonic(), head, pcm, [take(n) for n in head.get("frames", [])]))
    except Exception:
        pass


try:
    t0 = time.monotonic()
    while True:
        try:
            h = requests.get(f"{BASE}/health", timeout=2).json()
        except Exception:
            h = {"status": "starting"}
        if h["status"] == "error":
            sys.exit(f"service error: {h.get('error')}")
        if h["status"] == "ready" and not h["prep"]["left"]:
            break
        if time.monotonic() - t0 > 900:
            sys.exit("the service never became ready")
        time.sleep(1)
    lib = requests.get(f"{BASE}/library").json()
    print(f"ready in {time.monotonic() - t0:.0f} s; she can call: {lib['names']}; idle clips: {lib['idle']}")
    if not lib["clips"]:
        sys.exit(f"no clips for persona {persona!r}: put some in user/vidavatar/<persona>/clips/")
    for c in lib["clips"]:
        print(f"  {c['name']}: {c['seconds']} s, talkable {c.get('talkable')}, {c['badges'] or 'clean'}")
    threading.Thread(target=read, daemon=True).start()
    time.sleep(2.0)
    for k, line in enumerate(lines):
        wav, _, cue = line.partition("@")
        track, _, mode = cue.partition(":")
        cues = [{"track": track, "mode": mode or "once", "pos": 50}] if track else []
        r = requests.post(f"{BASE}/speak?sid=test&take=1&pause=300", data=Path(wav).read_bytes(),
                          headers={**H, "X-Cues": json.dumps(cues), "X-Chars": "100"}, timeout=10)
        print("speak", Path(wav).name, cues, r.json())
    requests.post(f"{BASE}/end?sid=test", headers=H)
    time.sleep(1.0)
    for _ in range(300):
        if requests.get(f"{BASE}/health").json().get("speed") is not None or not lines:
            break
        time.sleep(0.2)
    voice = sum(len(p[2]) / 2 / p[1]["sr"] for p in packets if p[1]["kind"] == "speech")
    time.sleep(max(1.0, voice - 2.0))                     # her words play out
    if "dance" in lib["names"]:
        requests.post(f"{BASE}/cue", data=json.dumps({"track": "dance", "mode": "once"}), headers=H)
        time.sleep(5.0)
    health = requests.get(f"{BASE}/health").json()
finally:
    srv.terminate()

frames, audio, t, late = [], [], 0.0, []
first = None
for at, head, pcm, jp in packets:
    if head["kind"] not in ("speech", "idle"):
        continue
    first = first or at
    late.append((at - first) - t)                          # > 0: this slice came after its moment
    dur = len(jp) / head["fps"]
    frames += jp
    a = np.frombuffer(pcm, "<i2") if pcm else np.zeros(0, np.int16)
    want = round(dur * head["sr"])
    audio.append(np.pad(a[:want], (0, max(0, want - len(a)))))
    t += dur
fps = next(h["fps"] for _, h, _, _ in packets if h.get("fps"))
kinds = {}
for _, h, _, jp in packets:
    kinds[h["kind"]] = kinds.get(h["kind"], 0) + 1
print(json.dumps({"packets": kinds, "seconds": round(t, 1), "frames": len(frames), "fps": fps,
                  "worst_late_s": round(max(late), 2) if late else None, "speed": health.get("speed"),
                  "unknown_cues": health.get("unknown"), "jpeg_kb": round(sum(map(len, frames)) / max(1, len(frames)) / 1024)}))
raw = np.concatenate(audio).astype("<i2").tobytes()
tmp = Path(out).with_suffix(".pcm")
tmp.write_bytes(raw)
p = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg", "-i", "-",
                      "-f", "s16le", "-ar", "24000", "-ac", "1", "-i", str(tmp), "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                      "-c:v", "libx264", "-crf", "17", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", out], stdin=subprocess.PIPE)
p.communicate(b"".join(frames))
tmp.unlink()
print("wrote", out)
