# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Keywords for the audio level suites (acceptance/audio)."""

import glob
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import yaml
from robot.api import logger
from robot.api.deco import keyword, library
from robot.libraries.BuiltIn import BuiltIn

from . import audio, speech, vocoders

SWEEP_DBFS = tuple(range(-56, -2, 4))


def best_window(rows: list[dict], loss: float = 0.02) -> dict:
    """
    The input levels a vocoder is best at: those within `loss` of the best
    STOI, on the mean of the talkers, without a gap around the best one.
    """
    rows = sorted(rows, key=lambda r: r["level_dbfs"])
    s = [r["stoi"] for r in rows]
    top = int(np.argmax(s))
    lo = hi = top
    while lo > 0 and s[lo - 1] >= s[top] - loss:
        lo -= 1
    while hi < len(s) - 1 and s[hi + 1] >= s[top] - loss:
        hi += 1
    return {"best_dbfs": rows[top]["level_dbfs"], "stoi": s[top],
            "low_dbfs": rows[lo]["level_dbfs"],
            "high_dbfs": rows[hi]["level_dbfs"]}


@library(scope="SUITE", auto_keywords=False)
class VoiceLevels:
    """
    `radio` and `bench` are the run's radio and bench files, `speech_files` a
    glob of the recordings to talk with (WAV, one talker each).
    """

    def __init__(self, radio: str = "", bench: str = "",
                 speech_files: str = "", seconds: float = 12.0):
        def load(p):
            return yaml.safe_load(Path(p).read_text()) if p else {}
        self.radio, self.bench = load(radio), load(bench)
        self.files = sorted(glob.glob(os.path.expanduser(speech_files)))
        self.seconds = float(seconds)
        self.rows = {}

    def _modes(self) -> dict:
        """The radio's voice section: its modes, "rx" and "tx" each on."""
        modes = (self.radio.get("voice") or {}).get("modes") or {}
        return {m: {"rx": True, "tx": True, **(v or {})}
                for m, v in modes.items()}

    def _clips(self) -> list[np.ndarray]:
        if not self.files:
            BuiltIn().skip("No speech: -v SPEECH:<glob of WAV files>")
        clips = []
        for f in self.files:
            x, rate = audio.read_wav(Path(f))
            clips.append(speech.to_8k(x, rate)[:int(self.seconds
                                                    * speech.RATE)])
        return clips

    @keyword("Radio Should Talk In")
    def radio_should_talk_in(self, mode: str, way: str):
        """Skip unless the radio file has this mode, and it "rx"s or "tx"s."""
        m = self._modes().get(mode)
        if m is None:
            BuiltIn().skip(f"{mode} is not in the radio file's voice.modes")
        if not m[way]:
            BuiltIn().skip(f"the radio file has {mode} without {way}")

    @keyword
    def measure_vocoder_levels(self, mode: str) -> dict:
        """
        Speech at each level of the sweep through the mode's vocoder and back
        on this computer. Returns best_window() of it and logs the table.
        """
        codec = vocoders.MODE_CODEC[mode]
        cmds = vocoders.commands(self.bench)
        if codec not in cmds:
            BuiltIn().skip(f"No {codec} on this computer (the bench file's "
                           "vocoders): measure it on the radio")
        clips = self._clips()

        def take(job):
            level, x = job
            said = speech.at_level(x, level)
            heard = vocoders.through(said, codec, cmds)
            return (level, speech.stoi(x, heard),
                    speech.listening_stoi(x, heard),
                    speech.levels(heard)["active_dbfs"] - level)
        with ThreadPoolExecutor(os.cpu_count() // 2 or 1) as pool:
            takes = list(pool.map(take, [(lv, x) for lv in SWEEP_DBFS
                                         for x in clips]))
        rows = []
        for level in SWEEP_DBFS:
            t = np.array([k[1:] for k in takes if k[0] == level])
            rows.append({"level_dbfs": level, "stoi": float(t[:, 0].mean()),
                         "stoi_worst": float(t[:, 0].min()),
                         "listening_stoi": float(t[:, 1].mean()),
                         "gain_db": float(t[:, 2].mean())})
        self.rows[codec] = rows
        lines = [f"{'speech dBFS':>11} {'STOI':>6} {'worst':>6} {'in noise':>9}"
                 f" {'out-in dB':>10}"]
        lines += [f"{r['level_dbfs']:11} {r['stoi']:6.3f} "
                  f"{r['stoi_worst']:6.3f} {r['listening_stoi']:9.3f} "
                  f"{r['gain_db']:10.1f}" for r in rows]
        w = {"mode": mode, "codec": codec, **best_window(rows)}
        lines.append(f"{codec}: best at {w['best_dbfs']} dBFS, within 0.02 "
                     f"from {w['low_dbfs']} to {w['high_dbfs']} dBFS")
        logger.info("\n".join(lines), also_console=True)
        out = Path(BuiltIn().get_variable_value("${OUTPUT DIR}"))
        (out / "vocoder-levels.json").write_text(json.dumps(self.rows,
                                                            indent=1))
        BuiltIn().set_test_message(lines[-1])
        return w

    @keyword
    def vocoder_target_should_suit(self, window: dict, target_dbfs: float):
        """The speech level aimed for is in the vocoder's best window."""
        t = float(target_dbfs)
        if not window["low_dbfs"] <= t <= window["high_dbfs"]:
            raise AssertionError(
                f"{window['codec']}: {t:g} dBFS is outside its best "
                f"{window['low_dbfs']} to {window['high_dbfs']} dBFS")
