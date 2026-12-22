# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Keywords for the audio level suites (acceptance/audio)."""

import glob
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import yaml
from robot.api import logger
from robot.api.deco import keyword, library
from robot.libraries.BuiltIn import BuiltIn

from . import audio, speech, vocoders, voice_air

# A recording is clipped when more than this share of its samples sits within
# 2 % of its highest: speech gets there for a few samples only
CLIPPED_SHARE = 1e-4
# Recorded before and after the transmission
MARGIN_S = 0.7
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


def flat_top_share(x: np.ndarray) -> float:
    """The share of the samples within 2 % of the highest."""
    a = np.abs(x)
    return float(np.mean(a > 0.98 * a.max())) if len(a) else 0.0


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

    # Receive -------------------------------------------------------------

    def _limit(self, name: str, default: float) -> float:
        return float((self.radio.get("voice") or {}).get(name, default))

    @keyword
    def radio_volume(self, name: str):
        """
        The radio file's voice.volumes entry: `even`, where the modes are
        compared, `loud`, where nothing may clip yet. None without one.
        """
        volumes = (self.radio.get("voice") or {}).get("volumes") or {}
        return volumes.get(name)

    def _bench(self):
        """The bench's keywords: its transmitter, audio and radio console."""
        return BuiltIn().get_library_instance(
            "oat.robot_library.OpenRTXAcceptance")

    def _said(self, level_dbfs: float) -> np.ndarray:
        """Two of the talkers, each at level_dbfs, one after the other."""
        clips = self._clips()
        n = int(self.seconds / 2 * speech.RATE)
        return np.concatenate([speech.at_level(x[:n], level_dbfs)
                               for x in (clips[0], clips[len(clips) // 2])])

    def _iq(self, mode: str, said: np.ndarray, rate: float, offset: float):
        if mode not in voice_air.MAKERS:
            BuiltIn().skip(f"No generator for {mode} yet (oat.voice_air)")
        args = []
        if mode in voice_air.ENCODER:
            codec = voice_air.ENCODER[mode]
            cmd = (self.bench.get("vocoder_encoders") or {}).get(codec)
            if not cmd:
                BuiltIn().skip(f"No {codec} encoder on this computer (the "
                               "bench file's vocoder_encoders)")
            args = [cmd.split()]
        return voice_air.MAKERS[mode](said, rate, *args, offset_hz=offset)

    @keyword
    def measure_received_speech(self, mode: str, volume=None,
                                level_dbfs: float = -20.0) -> dict:
        """
        The bench says the same speech in `mode` on the bench's frequency and
        records the radio's speaker. level_dbfs is the speech at the vocoder;
        FM is deviated the same whatever it is. With a volume, and a radio
        whose console takes one, it is held there through the call, else the
        volume stays where the operator left it. Returns the level of the
        speech, its peak, how much of it is clipped and STOI against what was
        said.
        """
        oat = self._bench()
        interface = oat._need_audio()
        said = self._said(float(level_dbfs))
        tx = oat.bench["transmitter"]
        iq = self._iq(mode, said, tx["rate"], oat._tx_baseband_offset(0.0))
        seconds = len(iq) / tx["rate"]
        path = oat._audio_path(f"rx-{mode}-{volume or 'as-set'}")
        rec = threading.Thread(target=interface.record,
                               args=(path, seconds + 2 * MARGIN_S))
        rec.start()
        time.sleep(MARGIN_S / 2)
        oat._play(iq, f"voice-{mode}", None, repeat=False, mode=mode)
        end = time.monotonic() + seconds
        try:
            while time.monotonic() < end:
                if volume not in (None, "", "None"):
                    oat.control.command(f"vol a {int(volume)}", check=False)
                time.sleep(0.5)
            rec.join()
        finally:
            oat.stop_transmitting()
        x, rate = audio.read_wav(Path(path))
        # The volume takes a poll or two to arrive: judge what follows
        x = x[int((MARGIN_S + 1.5) * rate):]
        heard = speech.to_8k(x, rate)
        r = {"mode": mode, "volume": volume, "file": Path(path).name,
             **speech.levels(heard), "flat_top_share": flat_top_share(x),
             "stoi": speech.stoi(said, heard, max_lag_s=3.0)}
        oat._record("received-speech", **r)
        oat.record_value(f"{mode} speech at the speaker", r["active_dbfs"],
                         "dBFS")
        logger.info(json.dumps(r), also_console=True)
        return r

    @keyword
    def received_speech_should_match(self, heard: dict, reference: dict):
        """
        As loud as the reference mode within the radio file's
        voice.rx_spread_db; the message gives the gain that would level them.
        """
        gap = heard["active_dbfs"] - reference["active_dbfs"]
        limit = self._limit("rx_spread_db", 3.0)
        text = (f"{heard['mode']} is {abs(gap):.1f} dB "
                f"{'louder' if gap > 0 else 'quieter'} than "
                f"{reference['mode']}")
        BuiltIn().set_test_message(text)
        self._bench()._record("limit", field="rx level against reference",
                              mode=heard["mode"], value=round(gap, 1),
                              expected=[-limit, limit], ok=abs(gap) <= limit)
        if abs(gap) > limit:
            raise AssertionError(f"{text}: give it {-gap:+.1f} dB "
                                 f"(limit {limit:g} dB)")

    @keyword
    def received_speech_should_be_clean(self, heard: dict):
        """Not clipped, and with the STOI of voice.rx_min_stoi or better."""
        least = self._limit("rx_min_stoi", 0.7)
        bad = []
        if heard["flat_top_share"] > CLIPPED_SHARE:
            bad.append(f"clipped: {1e4 * heard['flat_top_share']:.1f} samples "
                       "in 10,000 at the top")
        if heard["stoi"] < least:
            bad.append(f"STOI {heard['stoi']:.2f} (at least {least:g})")
        self._bench()._record("limit", field="rx speech clean",
                              mode=heard["mode"], value=heard["stoi"],
                              expected=least, ok=not bad)
        if bad:
            raise AssertionError(f"{heard['mode']}: " + "; ".join(bad))
