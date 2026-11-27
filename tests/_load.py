"""Load a script from a skill folder (the folder names have hyphens).

Re-rooted for this repo: the skills live in .claude/skills/ (see .claude/skills/UPSTREAM.md).
"""

import atexit
import importlib.util
import os
import shutil
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.join(REPO, ".claude", "skills")
FIX = os.path.join(REPO, "tests", "fixtures")

if REPO not in sys.path:  # lets this repo's own tests import the scripts package
    sys.path.insert(0, REPO)

# Every temporary folder a test makes goes under one folder that is removed when the run ends (the suite used to
# leave about a hundred folders in /tmp on each run).
TMP = tempfile.mkdtemp(prefix="trader-tests-")
tempfile.tempdir = TMP
atexit.register(shutil.rmtree, TMP, True)


def load(folder, name):
    path = os.path.join(ROOT, folder, name + ".py")
    spec = importlib.util.spec_from_file_location("trader_" + name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod
