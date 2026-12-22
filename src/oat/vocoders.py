# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The voice codecs of the digital modes, as commands on this computer: speech
in, what a listener of that mode hears out. The bench file's vocoders section
gives the commands (docs/audio-levels.md); a mode whose codec has none here is
measured on the radio only.
"""

import shlex
import subprocess
import tempfile
from pathlib import Path

import numpy as np

# The codec each mode's voice uses
MODE_CODEC = {
    "m17": "codec2-3200",
    "dmr": "ambe2-2450",
    "ysf": "ambe2-2450",
    "nxdn": "ambe2-2450",
    "p25": "imbe-4400",
    "dstar": "ambe-2400",
    "tetra": "acelp-4567",
}

# {in} and {out} are raw s16le at 8 kHz, {bits} a scratch file
DEFAULT_COMMANDS = {
    "codec2-3200": ["c2enc 3200 {in} {bits}", "c2dec 3200 {bits} {out}"],
}


def commands(bench: dict | None) -> dict:
    return {**DEFAULT_COMMANDS, **((bench or {}).get("vocoders") or {})}


def through(speech: np.ndarray, codec: str, cmds: dict) -> np.ndarray:
    """8 kHz float speech encoded and decoded again."""
    if codec not in cmds:
        raise KeyError(f"no command for the {codec} vocoder: add it to the "
                       "bench file's vocoders section")
    with tempfile.TemporaryDirectory() as d:
        files = {k: str(Path(d) / k) for k in ("in", "bits", "out")}
        pcm = np.clip(np.round(speech * 32768), -32768, 32767)
        pcm.astype("<i2").tofile(files["in"])
        for line in cmds[codec]:
            argv = [str(Path(a).expanduser()) if a.startswith("~") else
                    a.format(**files) for a in shlex.split(line)]
            r = subprocess.run(argv, capture_output=True, text=True,
                               timeout=120)
            if r.returncode != 0:
                raise RuntimeError(f"{codec}: {' '.join(argv)}: "
                                   f"{(r.stderr or r.stdout).strip()[:300]}")
        return np.fromfile(files["out"], "<i2").astype(float) / 32768
