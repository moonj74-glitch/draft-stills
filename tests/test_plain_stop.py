import os
import subprocess
import sys
from pathlib import Path


def test_a_refusal_is_a_sentence(tmp_path):
    here = Path(__file__).resolve().parents[1]
    paths = [str(here), str(here.parent / "local-tape-transcriber"), os.environ.get("PYTHONPATH", "")]
    done = subprocess.run([sys.executable, "-m", "draft_stills", *["--shotlist", str(tmp_path / "not here.json"), "--output", str(tmp_path / "new")]], capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": os.pathsep.join(paths)})
    assert done.returncode == 2
    assert done.stderr.startswith("STOPPED: ") and "Traceback" not in done.stderr
