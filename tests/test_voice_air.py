# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The speech transmissions of oat.voice_air, without a vocoder."""

import numpy as np
import pytest

from oat import p25_fec, voice_air
from oat.analysis import fm_demodulate
from oat.voice_library import flat_top_share

RATE = 240000


def talk(seconds=1.0):
    t = np.arange(int(seconds * 8000)) / 8000
    return 0.2 * np.sin(2 * np.pi * 700 * t) * (1 + np.sin(2 * np.pi * 3 * t))


def test_fm_peaks_at_the_deviation_asked_for():
    dev = fm_demodulate(voice_air.fm_iq(talk(), RATE, peak_hz=4500), RATE)
    peak = np.abs(dev[5000:-5000]).max()
    assert peak == pytest.approx(4500, rel=0.05)


def test_imbe_words_split_as_the_standard_packs_them():
    u = p25_fec.IMBE_TONE
    v = 0
    for x, n in zip(u, voice_air.IMBE_WIDTHS):
        v = v << n | x
    assert voice_air.imbe_words(v.to_bytes(11, "big")) == tuple(u)


def fake_encoder(tmp_path, octets):
    """A vocoder that sends a frame's number `octets` times."""
    p = tmp_path / "enc.py"
    p.write_text("import sys\n"
                 "n = len(open(sys.argv[1], 'rb').read()) // 320\n"
                 f"open(sys.argv[2], 'wb').write(b''.join("
                 f"bytes([i & 255]) * {octets} for i in range(n)))\n")
    import sys
    return [sys.executable, str(p), "{in}", "{out}"]


def test_dmr_call_lasts_as_long_as_the_speech(tmp_path):
    iq = voice_air.dmr_iq(talk(1.08), RATE, fake_encoder(tmp_path, 9))
    # 54 frames: 3 superframes of 6 bursts, 3 headers and the terminator,
    # and a burst's period of margin
    assert len(iq) / RATE == pytest.approx(0.06 * (3 + 18 + 1 + 1), abs=0.002)


def test_p25_call_holds_the_frames(tmp_path):
    iq = voice_air.p25_iq(talk(0.72), RATE, fake_encoder(tmp_path, 11))
    # 36 frames: 4 LDUs of 180 ms, the HDU and the TDU
    assert len(iq) / RATE == pytest.approx(0.72 + 0.0825 + 0.015, abs=0.02)


def test_flat_tops_show_clipping():
    rng = np.random.default_rng(3)
    x = rng.normal(size=100000)
    assert flat_top_share(x) < 1e-4
    assert flat_top_share(np.clip(x, -3, 3)) > 1e-3
