"""The vendored trader-skill scripts, loaded as modules (their folder names have hyphens).

    from scripts import pack
    pack.facts().analyse(companyfacts)
"""

import importlib.util
import os

from . import paths

_SCRIPTS = {"alerts": "trader-alerts", "facts": "trader-analyst", "ticket": "trader-broker",
            "size": "trader-budget", "news": "trader-news", "rebalance": "trader-rebalance",
            "check": "trader-risk", "screen": "trader-screener"}
_loaded = {}


def load(name):
    if name not in _loaded:
        folder = _SCRIPTS[name]
        path = os.path.join(paths.SKILLS, folder, name + ".py")
        spec = importlib.util.spec_from_file_location("pack_" + name, path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _loaded[name] = mod
    return _loaded[name]


def alerts():
    return load("alerts")


def facts():
    return load("facts")


def ticket():
    return load("ticket")


def size():
    return load("size")


def news():
    return load("news")


def rebalance():
    return load("rebalance")


def check():
    return load("check")


def screen():
    return load("screen")
