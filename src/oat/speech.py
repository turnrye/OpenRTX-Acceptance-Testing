# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Speech levels and intelligibility, the same for every mode and radio: the
active speech level (a simplified ITU-T P.56), the alignment of a vocoder's
output with its source, and STOI (short-time objective intelligibility).
Everything is 8 kHz float audio, 1.0 full scale.

The figures are those of the M17 mic chain campaigns (docs/
emulator-mic-campaign.md on mic-tuning), so results compare.
"""

import numpy as np
from scipy.signal import resample_poly

RATE = 8000


def db(x: float) -> float:
    return float(20 * np.log10(x + 1e-12))


def levels(x: np.ndarray, rate: int = RATE) -> dict:
    """
    The active level (20 ms frames within 30 dB of the loudest, above
    -60 dBFS), the peak, and the fraction of samples at full scale.
    """
    n = rate // 50
    frames = x[: len(x) // n * n].reshape(-1, n)
    if not len(frames):
        return {"active_dbfs": db(0), "peak_dbfs": db(0), "clip_fraction": 0.0}
    rms = np.sqrt(np.mean(frames ** 2, axis=1))
    rms_db = 20 * np.log10(rms + 1e-12)
    active = rms_db > max(rms_db.max() - 30, -60)
    act = np.sqrt(np.mean(frames[active] ** 2)) if active.any() else 0.0
    return {"active_dbfs": db(act), "peak_dbfs": db(np.max(np.abs(x))),
            "clip_fraction": float(np.mean(np.abs(x) >= 32766 / 32768))}


def at_level(x: np.ndarray, active_dbfs: float) -> np.ndarray:
    """x scaled to an active level and clipped at full scale, as an ADC does."""
    gain = 10 ** ((active_dbfs - levels(x)["active_dbfs"]) / 20)
    return np.clip(x * gain, -1, 32767 / 32768)


def _envelope(x: np.ndarray, hop: int) -> np.ndarray:
    n = len(x) // hop * hop
    e = 10 * np.log10(np.mean(x[:n].reshape(-1, hop) ** 2, axis=1) + 1e-10)
    e = np.maximum(e, e.max() - 40)
    return e - e.mean()


def align(ref: np.ndarray, x: np.ndarray, max_lag_s: float = 0.5,
          rate: int = RATE) -> tuple[np.ndarray, np.ndarray]:
    """
    Both cut to where they overlap. A vocoder doesn't keep the waveform, so
    the delay comes from the correlation of 2.5 ms log-energy envelopes, over
    lags that overlap at least half the shorter signal.
    """
    hop = rate // 400
    er, ex = _envelope(ref, hop), _envelope(x, hop)
    m = int(max_lag_s * rate / hop)
    best, lag = -np.inf, 0
    for k in range(-m, m + 1):
        a, b = er[max(0, -k):], ex[max(0, k):]
        n = min(len(a), len(b))
        if n < max(100, min(len(er), len(ex)) // 2):
            continue
        c = float(np.dot(a[:n], b[:n]) / n)
        if c > best:
            best, lag = c, k
    ref, x = ref[max(0, -lag) * hop:], x[max(0, lag) * hop:]
    n = min(len(ref), len(x))
    return ref[:n], x[:n]


def stoi(clean: np.ndarray, heard: np.ndarray, max_lag_s: float = 0.5) -> float:
    """
    0 to 1; it normalises the level, so a quiet result scores as a loud one:
    judge the level apart, or with listening_stoi().
    """
    from pystoi import stoi as _stoi
    a, b = align(clean, heard, max_lag_s)
    return float(_stoi(a, b, RATE, extended=False))


def pink_noise(n: int, rms_dbfs: float, seed: int = 11) -> np.ndarray:
    f = np.fft.rfftfreq(n, 1 / RATE)
    s = np.random.default_rng(seed).normal(size=(2, len(f)))
    s = (s[0] + 1j * s[1]) / np.sqrt(np.maximum(f, 50.0))
    x = np.fft.irfft(s, n)
    return x * 10 ** (rms_dbfs / 20) / np.sqrt(np.mean(x ** 2))


def listening_stoi(clean: np.ndarray, heard: np.ndarray,
                   noise_dbfs: float = -35.0, max_lag_s: float = 0.5) -> float:
    """
    STOI at a fixed volume in a noisy place: noise of a fixed level is added
    to the voice at its own level, so speech that comes out quiet loses.
    """
    from pystoi import stoi as _stoi
    a, b = align(clean, heard, max_lag_s)
    return float(_stoi(a, b + pink_noise(len(b), noise_dbfs), RATE,
                       extended=False))


def to_8k(x: np.ndarray, rate: int) -> np.ndarray:
    if rate == RATE:
        return x
    g = int(np.gcd(rate, RATE))
    return resample_poly(x, RATE // g, rate // g)
