#!/usr/bin/env python
"""selftest.py -- the director alone, on clips it makes itself: no GPU, no models, no Sapphire.

  python selftest.py        (the plugin's env, or any python with opencv and numpy)

Each made clip is one flat colour with its frame number, so a frame says which clip and
where. Checks: idle clips follow each other at their ends; a called clip comes in over a
dissolve and goes back to idle at its end; loop holds until the next call; Ns holds for
N seconds; a name she has no clip for is refused; takes are not repeated back to back.
Poses: she sits and stays in the sitting idle; a take made sitting plays while she sits;
an animation she only has standing stands her up first; a pose with no idle holds her still.
"""
import os, sys, tempfile
from pathlib import Path

import cv2
import numpy as np

root = Path(tempfile.mkdtemp(prefix="vidavatar-selftest-"))
os.environ["SAPPHIRE_ROOT"] = str(root)
os.environ["SAPPHIRE_PLUGIN_SETTINGS"] = '{"lips": "off"}'
sys.path.insert(0, str(Path(__file__).resolve().parent))
import server

FPS, N = 25, 20
clips = root / "user" / "vidavatar" / "test" / "clips"
clips.mkdir(parents=True)
COLOUR = {"idle": 40, "idle_2": 80, "wave": 120, "wave_2": 160, "dance": 200}
for name, c in COLOUR.items():
    w = cv2.VideoWriter(str(clips / f"{name}.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (64, 96))
    for i in range(N):
        w.write(np.full((96, 64, 3), c, np.uint8))
    w.release()

lib = server.Library("test")
assert set(lib.clips) == set(COLOUR), lib.clips.keys()
assert lib.names() == ["dance", "wave"], lib.names()
assert lib.fps == FPS and lib.size == (64, 96), (lib.fps, lib.size)


def run(d, n):
    out = []
    for _ in range(n):
        layers = d.step()
        assert abs(sum(l[3] for l in layers) - 1) < 1e-6
        out.append([(l[0].name, l[1], round(l[3], 2)) for l in layers])
    return out


d = server.Director(lib)
a = run(d, N * 3)
assert all(len(f) == 1 and f[0][0].startswith("idle") for f in a), "idle should be idle clips, one layer"
assert [f[0][1] for f in a[:N]] == list(range(N)), "a clip plays every frame in order"
firsts = [f[0][0] for f in a[::N]]
assert firsts[0] != firsts[1] and firsts[1] != firsts[2], f"the same idle take twice in a row: {firsts}"

assert d.cue("nonsense") is False, "a name with no clip is refused"
assert d.cue("WAVE") is True
b = run(d, N + server.DISSOLVE + 5)
mixed = [f for f in b if len(f) == 2]
assert len(mixed) == server.DISSOLVE, f"dissolve was {len(mixed)} frames"       # no pose data: she is 'near home' at once
assert mixed[0][1][0].startswith("wave") and mixed[0][1][1] == 0, mixed[0]
assert mixed[0][1][2] < mixed[-1][1][2], "the called clip fades IN"
after = [f[0][0] for f in b if len(f) == 1]
assert after[0].startswith("wave") and after[-1].startswith("idle"), "once: plays through, then idle"

d.cue("dance", "loop")
c = run(d, N * 3 + server.DISSOLVE)
assert c[-1][-1][0] == "dance", "loop holds the clip"
d.cue("wave", "1s")
e = run(d, server.DISSOLVE + FPS + N * 2)
names = [f[-1][0] for f in e]
assert names[server.DISSOLVE].startswith("wave") and names[-1].startswith("idle"), "1s: held about a second, then idle"
takes = set()
for _ in range(6):
    d.cue("wave")
    run(d, 2)
    takes.add(d.cur.clip.name)
assert takes == {"wave", "wave_2"}, f"takes of wave seen: {takes}"
d.close()
print("director: ok")

# ── poses: clips that lead from one to another, and takes made in each ───────
more = {"sit": 30, "stand": 60, "idle_sit": 90, "idle_sit_2": 110, "wave_sit": 140}
for name, c in more.items():
    w = cv2.VideoWriter(str(clips / f"{name}.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (64, 96))
    for i in range(N):
        w.write(np.full((96, 64, 3), c, np.uint8))
    w.release()
lib = server.Library("test")
lib.pose_names = ["home", "sit"]                 # what her poses folder would say
for c in lib.clips.values():
    c.group = lib.group_of(c.name)
lib.groups = {}
for c in lib.clips.values():
    lib.groups.setdefault(c.group, []).append(c)
ENDS = {"sit": ("home", "sit"), "stand": ("sit", "home"), "idle_sit": ("sit", "sit"), "idle_sit_2": ("sit", "sit"), "wave_sit": ("sit", "sit")}
for name, (a_, b_) in ENDS.items():              # what prep would read off each clip's first and last frame
    lib.clips[name].start, lib.clips[name].end = a_, b_
assert lib.clips["wave_sit"].group == "wave" and lib.clips["idle_sit_2"].group == "idle", "a pose in a name folds into the animation"
assert lib.names() == ["dance", "sit", "stand", "wave"], lib.names()

seen = lambda frames: [f[-1][0] for f in frames]
d = server.Director(lib)
run(d, 5)
assert d.cue("sit") is True
s1 = seen(run(d, server.DISSOLVE + N * 4))
assert "sit" in s1 and s1.index("sit") <= 1, "she sits at once: she idles standing, near home"
after = s1[len(s1) - 1 - s1[::-1].index("sit") + 1:]
assert after and set(after) <= {"idle_sit", "idle_sit_2"}, f"after sitting she rests in the sitting idles, not {set(after)}"
assert d.pose == "sit"
assert d.cue("sit") is True and not d.plan, "sit while sitting changes nothing"
d.cue("wave")
s2 = seen(run(d, server.DISSOLVE + N * 2))
assert "wave_sit" in s2 and "wave" not in s2 and "stand" not in s2, f"the take made sitting plays: {set(s2)}"
assert s2[-1].startswith("idle_sit")
d.cue("dance")
s3 = seen(run(d, int(server.WAIT_S * FPS) + N * 4))
i, j = s3.index("stand"), s3.index("dance")
assert s3[i:i + N] == ["stand"] * N and j == i + N, "she stands up, all of it, then dances"
assert s3[-1] in ("idle", "idle_2") and d.pose == "home", "and rests standing again"
d.cue("wave")
assert seen(run(d, server.DISSOLVE + 3))[-1] in ("wave", "wave_2"), "standing, the standing takes play"
d.close()

# a second pose with its own loop: asked to "stand" from it, she takes ITS way out, not a detour through sitting
extra = {"dance_in": 170, "idle_dancing": 190, "dance_out": 210}
for name, c in extra.items():
    w = cv2.VideoWriter(str(clips / f"{name}.mp4"), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (64, 96))
    for i in range(N):
        w.write(np.full((96, 64, 3), c, np.uint8))
    w.release()
lib.scan()
lib.pose_names = ["home", "sit", "dancing"]
lib.groups = {}
for c in lib.clips.values():
    c.group = lib.group_of(c.name)
    lib.groups.setdefault(c.group, []).append(c)
ENDS.update({"dance_in": ("home", "dancing"), "idle_dancing": ("dancing", "dancing"), "dance_out": ("dancing", "home")})
for name, (a_, b_) in ENDS.items():
    lib.clips[name].start, lib.clips[name].end = a_, b_
d = server.Director(lib)
run(d, 3)
d.cue("dance_in")
s6 = seen(run(d, server.DISSOLVE + N * 3))
assert s6[-1] == "idle_dancing" and d.pose == "dancing", f"she dances on in the loop of that pose: {s6[-1]}"
d.cue("stand")
s7 = seen(run(d, N * 3))
assert "dance_out" in s7 and "sit" not in s7 and "stand" not in s7 and d.pose == "home", f"stand, while dancing = the way out of dancing: {sorted(set(s7))}"
d.cue("dance_in")
run(d, server.DISSOLVE + N * 2)
d.cue("sit")
s8 = seen(run(d, N * 4))
i, j = s8.index("dance_out"), s8.index("sit")
assert j == i + N and s8[-1].startswith("idle_sit"), "sit, while dancing: out of the dance, then down"
d.close()
for name in extra:
    del lib.clips[name]
lib.groups = {}
for c in lib.clips.values():
    lib.groups.setdefault(c.group, []).append(c)

for name in ("idle_sit", "idle_sit_2"):          # a pose with no idle of its own
    del lib.clips[name]
lib.groups["idle"] = [c for c in lib.groups["idle"] if c.name in lib.clips]
d = server.Director(lib)
run(d, 3)
d.cue("sit")
s4 = run(d, server.DISSOLVE + N * 3)
assert s4[-1] == [("sit", N - 1, 1.0)] and s4[-10] == s4[-1], f"no sitting idle: she holds still on the pose's frame, {s4[-1]}"
d.cue("stand")
s5 = seen(run(d, N * 3))
assert s5[0] == "stand" and s5[-1] in ("idle", "idle_2"), "and gets up when asked"
d.close()
print("poses: ok")
