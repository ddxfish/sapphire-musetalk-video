"""What the plugin's Sapphire-side pieces share: its settings, how to reach its service,
whose clips a chat shows, and the names she may call.

Her clips: user/vidavatar/<persona>/clips/<name>.mp4. The file's name is the animation's
name. `wave_2.mp4` is another take of `wave` (one is picked at random); `idle`, `idle_2`...
are what she does when nothing is called, and are not offered to her as names.
Her poses: user/vidavatar/<persona>/poses/<name>.png (home, and any other she can be in).
`wave_sit.mp4` is a take of `wave` made in the pose `sit`; `idle_sit.mp4` is her rest in it.
"""
import re
from pathlib import Path

import requests

from core.paths import PROJECT_ROOT

NAME = "vidavatar"
HEADERS = {"X-VidAvatar": "1"}           # the service takes writes only with this
CLIPS = PROJECT_ROOT / "user" / "vidavatar"
VIDEO = (".mp4", ".webm", ".mov", ".mkv")
_http = [None]
_names = {}                              # persona -> (folder mtime, names)


def slug(name):
    """A persona's or a clip's name as a folder, a file stem and a tag: a-z, 0-9, _."""
    return re.sub(r"[^a-z0-9_]+", "_", str(name or "").strip().lower()).strip("_")[:48]


def settings():
    from core.plugin_loader import plugin_loader
    return plugin_loader.get_plugin_settings(NAME) or {}


def base_url(s=None):
    return f"http://127.0.0.1:{int((s or settings()).get('port') or 5023)}"


def http():
    if _http[0] is None:
        sess = requests.Session()
        sess.trust_env = False
        sess.headers.update(HEADERS)
        _http[0] = sess
    return _http[0]


def persona_of(chat=None, s=None):
    """Whose clips: the persona pinned in settings, else that chat's (the active chat when none is named)."""
    pinned = str((s or settings()).get("persona") or "").strip()
    if pinned:
        return slug(pinned)
    try:
        from core.api_fastapi import get_system
        sm = get_system().llm_chat.session_manager
        return slug((sm.get_settings_for(chat or sm.get_active_chat_name()) or {}).get("persona") or "")
    except Exception:
        return ""


def clips_dir(persona):
    return CLIPS / slug(persona) / "clips"


def poses_dir(persona):
    return CLIPS / slug(persona) / "poses"


def group_of(name, poses=()):
    """The animation a clip is a take of: wave_2 is wave; wave_sit and wave_sit_2 are wave too,
    when sit is one of her poses. (The service folds names the same way: server.Library.group_of.)"""
    g = re.sub(r"_\d+$", "", name) or name
    for p in poses:
        if p != "home" and g.endswith("_" + p) and len(g) > len(p) + 1:
            return g[:-len(p) - 1]
    return g


def names(persona):
    """The animations a persona can be asked for (takes folded, idle left out), sorted.
    Read off the folders themselves, so her prompt is right with the service down."""
    d, pd = clips_dir(persona), poses_dir(persona)
    try:
        stamp = (d.stat().st_mtime_ns, pd.stat().st_mtime_ns if pd.is_dir() else 0)
    except OSError:
        return []
    had = _names.get(persona)
    if had and had[0] == stamp:
        return had[1]
    poses = [slug(p.stem) for p in pd.glob("*.png")] if pd.is_dir() else []
    groups = {group_of(slug(p.stem), poses) for p in d.iterdir() if p.suffix.lower() in VIDEO}
    out = sorted(g for g in groups if g and g != "idle")
    _names[persona] = (stamp, out)
    return out
