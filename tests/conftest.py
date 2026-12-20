"""Run the whole suite against a throwaway clone of the project, never the live data.

Stages write to paths.ROOT/data/build. Before any pv1920 module is imported, PV_ROOT is pointed at a
temporary copy of the repository's data and sources (copy-on-write clones on APFS, so it is instant and
takes no space until a test writes). The clone is removed when the session ends.
"""

import atexit
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
COPIED = ("data", "src", "scripts", "Resources", "bin", "docs", "tasks")

if not os.environ.get("PV_ROOT"):
    clone = Path(tempfile.mkdtemp(prefix="pv1920-tests-")).resolve()  # /var -> /private/var on macOS
    for name in COPIED:
        source = REPO / name
        if not source.exists():
            continue
        if subprocess.run(["cp", "-cR", str(source), str(clone / name)], capture_output=True).returncode:
            shutil.copytree(source, clone / name, symlinks=True)  # no copy-on-write clones on this filesystem
    os.environ["PV_ROOT"] = str(clone)
    # Import the code from the clone as well, so that paths derived from __file__ (stage provenance)
    # lie under the same root as the data.
    sys.path.insert(0, str(clone / "src"))
    atexit.register(shutil.rmtree, clone, True)
