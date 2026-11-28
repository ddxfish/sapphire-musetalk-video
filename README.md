# Avatar Video

Her body is a library of short video clips per persona. Her lips are painted onto the
clip as she speaks (MuseTalk 1.5), and she calls animations with the tag she already
knows: `<<avatar: wave>>`, `<<avatar: dance loop>>`.

No model ships with the plugin. On first use its service downloads about 4 GB into
`user/models/vidavatar`: MuseTalk's UNet, whisper-tiny, a decoder (TAESD for Fast, the
SD VAE for Sharp), DWPose and a face parser, each checked against a pinned hash, and
three files of MuseTalk's source from a pinned commit. With Lips set to Off nothing is
downloaded and no GPU is used: her clips and her voice still play.

## Clips

`user/vidavatar/<persona>/clips/<name>.mp4`: accepted on the Apps page (see Making clips), or added by hand in Settings > Plugins > Avatar Video.

- The file's name is the animation's name: `wave.mp4` is `<<avatar: wave>>`.
- `wave_2.mp4`, `wave_3.mp4` are more takes of `wave`; one is picked at random.
- `idle.mp4`, `idle_2.mp4`... are what she does when nothing is called. She is not offered those names.
- Start and end every clip on the same pose (the first frame of the first idle clip is "home").
  A called clip cuts in at the next frame where her pose is near home, with a short dissolve,
  and waits 1.5 s for one at most.
- Mouth closed and neutral in the clip. A clip that smiles or mouths words fights her painted lips.
- Her face at least ~100 px wide, towards the camera whenever she might talk. She may turn
  away: her lips fade out as she does and the clip's own frames show.
- One size and one frame rate per persona (25 fps is best), taken from the first idle clip.

Each clip is learned once ("prep", about 80-100 ms a frame on an RTX 5090, 1.2 GB of
video memory): where her face is, how turned it is, a paste mask, and what the lip model
needs to see. The page shows what prep found in each clip.

## Making clips

**Apps > Avatar Video.** It needs the ComfyUI plugin and a video workflow in it that starts
from a picture. One ships: with no workflow that takes a first and a last frame installed,
the page offers "Install the starter workflow (LTX-2.5)", which puts
`workflows/avatar-ltx25-first-last.json` into the ComfyUI plugin's list. It runs on
ComfyUI's built-in nodes (it was made on ComfyUI 0.46) and needs LTX-2.5's five model files
in ComfyUI's models folders (listed under "The workflow that ships"). Any other workflow
works too: upload it in the ComfyUI plugin, or run it once in ComfyUI and import the last run.

1. Pick the persona. Her full-body picture shows on the left, or the ask to upload it: the
   frame every animation starts and ends on. Standing, face to the camera, mouth closed.
   A see-through PNG is cut to her (9:16) and laid on a plain backdrop; any other picture is
   used as it is. The page says what it found (no face, open mouth, turned away, small face).
2. Below the buttons is her list: about a hundred animations ship (`actions.json`), each
   with its status. Change a row's words, add rows, take rows off.
3. Generate all. Clips are made one at a time (ComfyUI is asked for one job, so her own
   pictures wait behind one clip at most). A batch outlives a restart and a closed page.
4. The left pane shows the earliest clip nobody has rated, playing as a loop. Thumbs up
   accepts it into her library under its name; thumbs down makes it again at the front of
   the queue (change the words first if they were the problem). Skip says no without a
   retry: the row stays in the list as Skipped and Generate all leaves it out (its arrow
   makes it after all). Left and right arrows are the thumbs, the down arrow is Skip.

A row's status: Missing (not made), Queued, Generating, Checking, Pending (made, waits for
a thumb), Accepted, Accepted by AI (in her library, not yet looked at), Failed, Skipped.

How long a clip is: "Seconds per clip" for all of them, and a row's own box for that row.
Empty is the workflow's own length. It works when the workflow has a control the ComfyUI
plugin can see (a Duration number, or a frame count); the page shows its range. On an
RTX 5090 with LTX-2.5 at 704x1280: 5 s takes about 37 s to make, 10 s about 80 s, 20 s
about 207 s.

Each made clip is measured before it is shown: her pose and face on the first and last
frame against her picture, how far she moved, whether her own mouth moved. What is wrong is
said beside the clip.

"Let the AI rate them first" turns the order round: the measured checks decide, then the
model picked as AI judge looks at eight stills of the clip (they are sent to that model;
pick a local one to keep them here). What they accept goes into her library at once and
still comes up on the left, marked, for a person's look; a miss is made again, three takes
at most, then it waits for a person. With no judge picked the checks alone decide. A judge
that cannot be reached leaves the clips to a person and says so.

**Settings > Plugins > Avatar Video** holds the technical side, per persona, and none of it
has to be set first: which workflows are used (the first that fits, unless picked: one with
a first AND a last frame loops best; with one picture slot the prompt asks her to come back
and the checks catch the misses), the words round every action, the AI judge, and her clip
files (remove one, or add clips of your own).

State: `user/vidavatar/<persona>/maker.json`; clips waiting for a thumb: `<persona>/pending/`.

## An animation with a loop inside (she stays sitting, she keeps dancing)

Every animation starts and ends on her picture, so a clip that sits her down must stand her
up again before it ends. To let her STAY sitting, the animation is three clips pinned to one
picture of her in that position:

1. the picture: a still of her seated, made from her own picture by an image workflow that
   edits a picture (about 20 s). It comes up on the left: is it her, is this where she
   should stay? Thumbs down makes another;
2. the way in (`sit`): from her picture to the seated one;
3. the loop (`idle_sit`): the seated picture is its first AND its last frame, so it repeats
   onto itself for as long as she stays;
4. the way out (`stand`): from the seated picture back to her own.

Every clip is pinned at both ends, and that is what keeps her herself. Measured on one
character (RTX 5090, LTX-2.5, 2026-11-27): a clip with both ends pinned ends 7-12 away from
her picture's face (0-255, mean pixel difference on the face); one whose end is free ends
15-31 away, and at 10 s the camera pushed in until her face was 2.4 times as wide. How far
her face travels is not it: a dance that barely moved her face drifted most. A negative
prompt does not help either: this distilled workflow never reads it (the same clip with two
negative prompts came out the same to the pixel).

With no image workflow that edits a picture installed, the old way is used: the way in is
made from her picture alone (a one-picture video workflow), its last frame is kept as the
seated picture, and the checks say when the camera moved in or her face drifted.

On the Apps page that is the "loop inside" box on an animation's row. Ticked, a second row
opens beneath it with the loop and the way out, a button that makes what is missing, and
"Play all three in order" (the way in, the loop twice, the way out, and round again until
Back). `sit` and `dance` ship ticked. Tick it on any other animation and it becomes three
clips the same way (give its loop words of its own: what she does while she stays); untick
it and it is one clip again that comes back. Either way its clips are made again, since
they were made for the other shape.

The picture and (without one) the way in are always a person's to rate, never the AI's. The
other clips wait for it and are made when it is accepted.

Click any made clip's name in the list and it loads on the left, out of turn: watch it,
thumb it down to make it again, or go back to the next one waiting. An accepted clip has a
redo button on its row: she keeps the clip she has until a new take is accepted, and a new
take that is no better can be thrown away ("Keep the one she has").

In files: the seated picture is `user/vidavatar/<persona>/poses/sit.png` (the code calls it
a pose; her own picture is `poses/home.png`). The player reads each clip's start and end
off its own first and last frame against those pictures, so nothing has to be named right:

- She rests in the idle clips of the position she is in: seated, she stays seated.
- `wave_sit.mp4` is a take of `wave`; the take that plays is the one that starts where she is.
- An animation she only has standing, called while she sits: she stands up (all of it), then does it.
- "sit" while she sits changes nothing; "stand" while she dances takes the dance's own way out.
- A position with no loop of its own holds her still on its frame; she does not get up unasked.

A clip that fails because ComfyUI's card was full is not failed: it keeps its place and is
tried again every 30 seconds (ten times), and the page says so.

## How it reaches the screen

The service (`server.py`, its own conda env) draws her. `screens.py` reads its stream and
hands every slice to core's avatar feed, which plays it to her boards and, through its
browser door, to the sidebar panel and the app page. One avatar at a time is her face:
Settings > Devices > Settings, "Her face comes from".

Her voice rides with her face (taken from core's own player) only while a browser viewer
with sound watches. Nobody watching: nothing is sent, her voice is untouched.

## Without Sapphire

- `python bench.py fetch|prep|talk|library ...`: the engine alone.
- `python stream_test.py <persona> out.mp4 a.wav b.wav@wave`: the service alone; records its stream.

## Numbers (RTX 5090, 704x1280 clips, face 100-170 px wide)

Fast + Medium detail: about 2 ms of GPU per frame, 2.3 GB peak. A reply of 25.6 s of
voice was decoded, painted and encoded in 4.8 s end to end with another job on the card.
Sharp is about 10 ms a frame and 3 GB. Nothing here has been run on a smaller card.

## What gets fetched, and their licenses

Nothing below is in this plugin; each comes from its source the first time it is needed.

| What | From | License |
|---|---|---|
| Three files of MuseTalk's source at commit `2536eaf0` (face-parsing net, mask rule), with its LICENSE and NOTICE | github.com/TMElyralab/MuseTalk | MIT, Copyright (c) 2024 Tencent Music Entertainment Group. The face-parsing net in it is from github.com/zllrunning/face-parsing.PyTorch: MIT, Copyright (c) 2019 zll |
| MuseTalk 1.5 UNet weights | huggingface.co/TMElyralab/MuseTalk | MIT ("available for any purpose, even commercially"). MuseTalk's NOTICE adds that it was trained on HDTF and a private dataset: "communicate with the HDTF owner about commercialization issues". Weigh that before commercial use |
| whisper-tiny | huggingface.co/openai/whisper-tiny | Apache-2.0 |
| TAESD decoder (Fast) | huggingface.co/madebyollin/taesd | MIT |
| SD VAE ft-mse (Sharp, and prep) | huggingface.co/stabilityai/sd-vae-ft-mse | MIT |
| DWPose `dw-ll_ucoco_384` | huggingface.co/yzd-v/DWPose | Apache-2.0. It was trained on COCO-WholeBody and UBody, datasets released for non-commercial research: weigh that before commercial use |
| Face parser, BiSeNet `79999_iter.pth` | huggingface.co/ManyOtherFunctions/face-parse-bisent (a mirror, tagged WTFPL); the net is from github.com/zllrunning/face-parsing.PyTorch | MIT upstream. It was trained on CelebAMask-HQ, a dataset released for non-commercial research: weigh that before commercial use |
| Python env: diffusers, transformers, accelerate, huggingface_hub, safetensors, rtmlib, onnxruntime, opencv-python, scipy, numpy, pillow, requests | PyPI | Apache-2.0 / MIT / BSD / MIT-CMU |
| torch, torchvision (cu128) | download.pytorch.org | BSD-3; they pull NVIDIA's CUDA runtime wheels (NVIDIA license) |
| av | PyPI | BSD-3 (PyAV itself); its PyPI wheels bundle a GPL build of FFmpeg. Fetched by pip, never shipped here |

## The workflow that ships, and what it needs

`workflows/avatar-ltx25-first-last.json` is ComfyUI's template `video_ltx2_5_flf2v` in the
form ComfyUI runs (github.com/Comfy-Org/workflow_templates: MIT, Copyright (c) 2023-present
Comfy Org; the notice is in `workflows/README.md`). Its sample prompt, picture names and
negative prompt were taken out. It ships in this plugin; the models it names do not, and
this plugin never fetches them. They go into ComfyUI's `models/` folders:

| File | Folder | From | License |
|---|---|---|---|
| `ltx-2.5-22b-distilled-transformer-comfy-int8-convrot.safetensors` | `diffusion_models` | huggingface.co/Lightricks/LTX-2.5 | LTX-2.x Community License Agreement (github.com/Lightricks/LTX-2, `LICENSE-2_x`); the repo asks you to accept its terms before a download |
| `ltx-2.5-video-vae-bf16.safetensors`, `ltx-2.5-audio-vae-bf16.safetensors` | `vae` | same repo | same |
| `gemma4-12b-with-proj-ltx-2.5-comfy-int8-convrot.safetensors` | `text_encoders` | same repo | same |
| `gemma4_e2b_it_int8_convrot.safetensors` | `text_encoders` | huggingface.co/Comfy-Org/gemma-4 | Apache-2.0 |

Clips made with any other workflow are under that workflow's and its models' own terms.

## Credits

MuseTalk by Lyra Lab, Tencent Music Entertainment (https://github.com/TMElyralab/MuseTalk).
`engine.py` follows its method for the face crop, the voice windows and the paste.

## License

This plugin's own code: MIT (`LICENSE`). What it fetches keeps its own licenses (table above).
It runs inside Sapphire (AGPL-3.0) and imports its core.
