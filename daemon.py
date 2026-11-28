"""The plugin's one loop that runs on its own: the reader that hands her picture to core's avatar
feed. It also tells core which chats show this body (a chat whose persona has clips), so the 3D
avatar leaves her prompt alone there."""
from plugins.vidavatar import lib, maker, screens


def _mine(chat):
    return bool(lib.names(lib.persona_of(chat)))


def start(plugin_loader, settings):
    try:
        from core import avatar_feed
        avatar_feed.body_claim(lib.NAME, _mine)
    except Exception:
        pass
    screens.start(plugin_loader, settings)
    try:
        maker.resume()                # a batch of clips that was being made goes on
    except Exception:
        pass


def stop():
    maker.shutdown()
    screens.stop()
    try:
        from core import avatar_feed
        avatar_feed.body_claim(lib.NAME, None)
    except Exception:
        pass


def on_settings_saved(settings):
    screens.on_settings_saved(settings)
