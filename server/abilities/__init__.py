"""Importing this package registers every ability. Add your own .py file here and it loads automatically."""
import importlib
import logging
import pkgutil

log = logging.getLogger("abilities")


def load_all():
    for m in pkgutil.iter_modules(__path__):
        try:
            importlib.import_module(f"{__name__}.{m.name}")
        except Exception as e:  # one broken ability shouldn't take down Jarvis
            log.error("Couldn't load ability %s: %s", m.name, e)
