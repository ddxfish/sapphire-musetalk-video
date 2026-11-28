"""Tell her about her video avatar: the animations this chat's persona has clips for.

The tag is core's own (`<<avatar: name>>`): her speech pump takes it out of her spoken
words and hands hooks/voice.py where in the sentence it sat. A persona with no clips is
told nothing. The list changes only when her clips do, so her prompt holds still
between turns."""
from plugins.vidavatar import lib


def prompt_inject(event):
    names = lib.names(lib.persona_of(getattr(event, "chat_name", None)))
    if not names:
        return
    event.context_parts.append(
        "\n[Avatar]\n"
        "You have a video avatar visible to the user. Play an animation with <<avatar: name>>: "
        "it plays once and you go back to idling. Add `loop` to hold it until your next tag: "
        f"<<avatar: {names[0]} loop>>. ONLY use names from this list, do not invent new ones: "
        f"{', '.join(names)}. The tags are visible in chat as part of your expression. Don't overuse them."
    )
