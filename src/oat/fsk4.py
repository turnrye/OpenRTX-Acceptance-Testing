# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
4-level FSK at 4800 symbols/s, as DMR and P25 send it: the symbols of
dibits, transmit signals for the simulated bench and the tests, and the
receive side oat.dmr and oat.p25 share: a transmission brought to its
frequency deviation at 48 kHz, its sync bursts found by correlation, and
its symbols read at the instants each sync gives, so a TDMA burst needs no
clock of its own. A measured transmission can also be played back, as
its deviation gated by its carrier.

Both standards map dibits the same way (ETSI TS 102 361-1 section 10.2.1,
TIA-102.BAAA section 6): 01 is +3, 00 is +1, 10 is -1, 11 is -3.
"""

import bisect
from dataclasses import dataclass

import numpy as np
from scipy import signal

from oat.analysis import find_transmissions, fm_demodulate
from oat.m17.phy import resample, rrc_taps
from oat.signals import IQ_AMPLITUDE

SYMBOL_RATE = 4800
BASEBAND_RATE = 48000
SAMPLES_PER_SYMBOL = BASEBAND_RATE // SYMBOL_RATE  # 10
DIBIT_TO_SYMBOL = {0b01: 3, 0b00: 1, 0b10: -1, 0b11: -3}
SYMBOL_TO_DIBIT = {v: k for k, v in DIBIT_TO_SYMBOL.items()}
# Channel filter before the discriminator, one-sided: deviation up to about
# 2 kHz plus the symbol rate, with room for a carrier off by a kHz or two
CHANNEL_HZ = 7000.0
# Lowpass on the deviation for the formats read without a matched filter
DEVIATION_LOWPASS_HZ = 5000.0
# Filter spans, in symbols
FILTER_SPAN = 8
# C4FM's pulse rings for longer than a raised cosine's: cut at 8 symbols, a
# steady symbol reads 5% off its level between instants
C4FM_SPAN = 16
# How well a stretch must match a sync burst, as a correlation coefficient
SYNC_MATCH = 0.85
# A carrier that drops for no longer than this belongs to one transmission:
# a TDMA transmitter is silent for 32.5 ms between its 27.5 ms bursts
MAX_GAP_S = 0.1
# Shortest transmission measured
MIN_DURATION_S = 0.1
# Rise and fall of a burst played back, in seconds
RAMP_S = 0.0005


def bits(value: int, count: int) -> np.ndarray:
    """The `count` bits of a number, most significant first."""
    return np.array([(value >> (count - 1 - i)) & 1 for i in range(count)],
                    dtype=np.uint8)


def number(b) -> int:
    """The number bits stand for, most significant first."""
    value = 0
    for bit in b:
        value = (value << 1) | int(bit)
    return value


def bits_to_symbols(b) -> np.ndarray:
    """Symbols of a bit string, two bits each, first bit most significant."""
    b = np.asarray(b, dtype=np.uint8)
    dibits = (b[0::2] << 1) | b[1::2]
    return np.array([DIBIT_TO_SYMBOL[int(d)] for d in dibits], dtype=np.int8)


def symbols_to_bits(symbols) -> np.ndarray:
    """Bits of a symbol stream, two per symbol."""
    out = np.empty(2 * len(symbols), dtype=np.uint8)
    for i, s in enumerate(symbols):
        d = SYMBOL_TO_DIBIT[int(s)]
        out[2 * i], out[2 * i + 1] = d >> 1, d & 1
    return out


def sync_symbols(value: int, count: int = 48) -> np.ndarray:
    """Symbols of a sync word given as a number of `count` bits."""
    return bits_to_symbols(bits(value, count))


# Transmission ---------------------------------------------------------------

def raised_cosine_taps(alpha: float, span: int = FILTER_SPAN,
                       sps: int = SAMPLES_PER_SYMBOL) -> np.ndarray:
    """Raised cosine of peak 1: symbol instants read the symbols' levels."""
    t = np.arange(-span * sps // 2, span * sps // 2 + 1) / sps
    h = np.sinc(t)
    denom = 1 - (2 * alpha * t) ** 2
    with np.errstate(divide="ignore", invalid="ignore"):
        h = h * np.where(np.abs(denom) < 1e-9, np.pi / 4,
                         np.cos(np.pi * alpha * t) / denom)
    return h / h[len(h) // 2]


def c4fm_taps(alpha: float, span: int = C4FM_SPAN,
              sps: int = SAMPLES_PER_SYMBOL) -> np.ndarray:
    """
    C4FM's transmit pulse (TIA-102.BAAA-B sections 8.3 and 8.4): a raised
    cosine times a shaping filter, the inverse of a one-symbol sinc, up to
    where the raised cosine ends. The shaping undoes the receiver's
    integrate and dump (integrate_and_dump), so the symbol instants read
    the levels only after it; before it they read each symbol with some
    of its neighbours taken off. Scaled to a gain of 1 at 0 Hz, so a
    steady symbol reads its level. Made from its frequency response.
    """
    t = np.arange(-span * sps // 2, span * sps // 2 + 1) / sps
    # In symbol rates, up to the band's edge
    f = np.linspace(0.0, (1 + alpha) / 2, 4096)
    flat = (1 - alpha) / 2
    rc = np.where(f <= flat, 1.0,
                  0.5 + 0.5 * np.cos(np.pi * (f - flat) / alpha))
    shaping = np.ones_like(f)
    shaping[1:] = np.pi * f[1:] / np.sin(np.pi * f[1:])
    # The inverse Fourier transform by the trapezoid rule: the response is
    # even, and 0 at the band's edge
    response = rc * shaping
    response[0] /= 2
    h = np.cos(2 * np.pi * t[:, None] * f[None, :]) @ response
    return h * sps / np.sum(h)


def deviation(symbols, outer_deviation_hz: float, shaping: str = "rc",
              alpha: float = 0.2) -> np.ndarray:
    """
    Frequency deviation at BASEBAND_RATE of a symbol stream. "rc" shapes
    with a raised cosine, so symbol instants read the levels; "rrc" with a
    root raised cosine, which a matched filter in the receiver completes;
    "c4fm" with P25's raised cosine and inverse sinc (c4fm_taps), which an
    integrate and dump in the receiver completes. A steady outer symbol
    reads outer_deviation_hz at the symbol instants in each.
    """
    sym = np.asarray(symbols, dtype=float)
    impulses = np.zeros(len(sym) * SAMPLES_PER_SYMBOL)
    impulses[::SAMPLES_PER_SYMBOL] = sym * outer_deviation_hz / 3
    if shaping == "rrc":
        h = rrc_taps(SAMPLES_PER_SYMBOL, alpha, FILTER_SPAN)
        h = h * np.sum(h) / np.sum(h ** 2)
    elif shaping == "c4fm":
        h = c4fm_taps(alpha)
    else:
        h = raised_cosine_taps(alpha)
    return np.convolve(impulses, h, mode="same")


def to_iq(dev_hz: np.ndarray, rate: float, offset_hz: float = 0.0,
          envelope: np.ndarray | None = None) -> np.ndarray:
    """
    Complex baseband at `rate` of a deviation at BASEBAND_RATE, carrier at
    offset_hz and IQ_AMPLITUDE; `envelope`, at BASEBAND_RATE, switches the
    carrier on (1) and off (0).
    """
    dev = resample(np.asarray(dev_hz, dtype=float), BASEBAND_RATE, rate)
    phase = 2 * np.pi * np.cumsum(offset_hz + dev) / rate
    iq = IQ_AMPLITUDE * np.exp(1j * phase)
    if envelope is not None:
        env = np.clip(resample(np.asarray(envelope, dtype=float),
                               BASEBAND_RATE, rate), 0.0, 1.0)
        iq = iq * np.resize(env, len(iq))
    return iq.astype(np.complex64)


def burst_envelope(starts: list[int], length: int, total: int) -> np.ndarray:
    """
    A carrier on for `length` samples from each of `starts`, at
    BASEBAND_RATE, with short raised-cosine ramps, `total` samples long.
    """
    env = np.zeros(total)
    ramp = max(1, int(RAMP_S * BASEBAND_RATE))
    edge = 0.5 - 0.5 * np.cos(np.pi * np.arange(ramp) / ramp)
    for s in starts:
        a, b = max(0, s), min(total, s + length)
        if b <= a:
            continue
        env[a:b] = 1.0
        n = min(ramp, b - a)
        env[a:a + n] *= edge[:n]
        env[b - n:b] *= edge[::-1][-n:]
    return env


# Reception ------------------------------------------------------------------

def find_keyed_spans(iq: np.ndarray, rate: float, offset_hz: float,
                     min_duration_s: float = MIN_DURATION_S,
                     max_gap_s: float = MAX_GAP_S) -> list[tuple[int, int]]:
    """
    Sample ranges of the transmissions in a capture, the bursts of one TDMA
    transmission joined into one: carriers less than max_gap_s apart.
    """
    spans = find_transmissions(iq, rate, min_duration_s=0.005, settle_s=0.0,
                               offset_hz=offset_hz)
    joined: list[list[int]] = []
    for a, b in spans:
        if joined and a - joined[-1][1] <= max_gap_s * rate:
            joined[-1][1] = b
        else:
            joined.append([a, b])
    return [(a, b) for a, b in joined if b - a >= min_duration_s * rate]


# How far under its peak power a carrier is still up
CARRIER_DROP_DB = 10.0


@dataclass
class Channel:
    """A transmission brought to its frequency deviation."""

    deviation_hz: np.ndarray  # at BASEBAND_RATE, carrier at 0 Hz
    carrier: np.ndarray  # at BASEBAND_RATE, 1 where the carrier is up
    carrier_offset_hz: float  # from the capture's nominal offset, added
    centred: np.ndarray  # IQ at the capture's rate, carrier at 0 Hz
    power_db: float  # of the carrier while up


def demodulate(iq: np.ndarray, rate: float, start: int, stop: int,
               nominal_offset_hz: float) -> Channel:
    """
    The deviation of iq[start:stop] near nominal_offset_hz. The carrier
    frequency is the power-weighted mean of the deviation, so the gaps
    of a TDMA transmission, noise, don't pull it.
    """
    seg = iq[start:stop]
    n = np.arange(len(seg))
    mixed = seg * np.exp(-2j * np.pi * nominal_offset_hz * n / rate)
    sos = signal.butter(8, CHANNEL_HZ, fs=rate, output="sos")
    narrow = signal.sosfiltfilt(sos, mixed)
    power = np.abs(narrow[1:]) ** 2
    coarse = nominal_offset_hz + float(
        np.sum(fm_demodulate(narrow, rate) * power) / np.sum(power))
    centred = seg * np.exp(-2j * np.pi * coarse * n / rate)
    channel = signal.sosfiltfilt(sos, centred)
    dev = resample(fm_demodulate(channel, rate), rate, BASEBAND_RATE)
    # The carrier: power halfway, in dB, between the floor and the peak, the
    # gaps of a TDMA transmission being the floor; a transmission without
    # gaps has its floor at its peak, so never less than CARRIER_DROP_DB
    # under the peak
    win = max(1, int(0.001 * rate))
    smooth = np.convolve(np.abs(channel) ** 2, np.ones(win) / win, "same")
    floor, peak = np.percentile(smooth, 5), np.percentile(smooth, 99.5)
    up = smooth > min(np.sqrt(max(floor, 1e-20) * peak),
                      peak * 10 ** (-CARRIER_DROP_DB / 10))
    carrier = resample(up.astype(float), rate, BASEBAND_RATE)[:len(dev)] > 0.5
    carrier = np.pad(carrier, (0, max(0, len(dev) - len(carrier))))
    level = np.mean(np.abs(seg[up]) ** 2) if np.any(up) else 1e-20
    return Channel(dev, carrier, coarse, centred,
                   float(10 * np.log10(max(level, 1e-20))))


def lowpass(dev: np.ndarray, cutoff_hz: float = DEVIATION_LOWPASS_HZ
            ) -> np.ndarray:
    """The deviation through a lowpass at cutoff_hz, without delay."""
    sos = signal.butter(6, cutoff_hz, fs=BASEBAND_RATE, output="sos")
    return signal.sosfiltfilt(sos, dev)


def matched(dev: np.ndarray, alpha: float) -> np.ndarray:
    """The deviation through a root-raised-cosine matched filter."""
    h = rrc_taps(SAMPLES_PER_SYMBOL, alpha, FILTER_SPAN)
    return np.convolve(dev, h / np.sum(h), mode="same")


def integrate_and_dump(dev: np.ndarray) -> np.ndarray:
    """
    The deviation averaged over the SAMPLES_PER_SYMBOL samples of one
    symbol: the integrate and dump filter of P25's receiver (TIA-102.BAAA-B
    section 8.6), whose sinc response C4FM's transmit shaping filter
    inverts (section 8.4). Only after it do a C4FM signal's symbol
    instants read their levels free of their neighbours. An even number
    of samples has no middle one, so it reads half a sample late: the
    timing each sync gives takes that up.
    """
    h = np.ones(SAMPLES_PER_SYMBOL) / SAMPLES_PER_SYMBOL
    return np.convolve(dev, h, mode="same")


@dataclass
class Sync:
    """A sync burst found in a deviation."""

    name: str
    instant: float  # sample of its first symbol instant, at BASEBAND_RATE
    sign: int  # +1 as sent, -1 for a transmission inverted
    match: float  # correlation coefficient, 1 for a perfect match


def find_syncs(dev: np.ndarray, patterns: dict[str, np.ndarray],
               threshold: float = SYNC_MATCH) -> list[Sync]:
    """
    Every sync burst of `patterns` (name to symbols) in a deviation, in time
    order: the stretches whose symbols, read at each of the symbol's sample
    phases, correlate with a pattern by `threshold` or more, either way up.
    Overlapping finds keep the best.
    """
    found = []
    for name, pattern in patterns.items():
        p = np.asarray(pattern, dtype=float)
        p = (p - p.mean()) / np.linalg.norm(p - p.mean())
        size = len(p)
        for phase in range(SAMPLES_PER_SYMBOL):
            s = dev[phase::SAMPLES_PER_SYMBOL]
            if len(s) < size:
                continue
            w = np.lib.stride_tricks.sliding_window_view(s, size)
            w = w - w.mean(axis=1, keepdims=True)
            norms = np.linalg.norm(w, axis=1)
            norms[norms == 0] = np.inf
            corr = (w @ p) / norms
            for k in np.flatnonzero(np.abs(corr) >= threshold):
                found.append(Sync(name, phase + SAMPLES_PER_SYMBOL * float(k),
                                  int(np.sign(corr[k])), float(abs(corr[k]))))
    found.sort(key=lambda f: -f.match)
    kept: list[Sync] = []
    at: list[float] = []  # instants kept, in order
    clash = 12 * SAMPLES_PER_SYMBOL
    for f in found:
        i = bisect.bisect_left(at, f.instant)
        if (i == 0 or f.instant - at[i - 1] > clash) and \
                (i == len(at) or at[i] - f.instant > clash):
            at.insert(i, f.instant)
            kept.append(f)
    return sorted(kept, key=lambda f: f.instant)


def read_symbols(dev: np.ndarray, first_instant: float, count: int
                 ) -> np.ndarray:
    """
    The deviation at `count` symbol instants from first_instant, a sample
    index at BASEBAND_RATE; instants outside the deviation read NaN.
    """
    t = first_instant + SAMPLES_PER_SYMBOL * np.arange(count)
    i = np.floor(t).astype(np.int64)
    inside = (t >= 0) & (t <= len(dev) - 1)
    i = np.clip(i, 0, max(len(dev) - 2, 0))
    frac = t - i
    values = np.full(count, np.nan)
    if len(dev) >= 2:
        values[inside] = (dev[i] * (1 - frac) + dev[i + 1] * frac)[inside]
    return values


def fit_levels(values: np.ndarray, units: np.ndarray) -> tuple[float, float]:
    """
    Centre and scale (Hz per unit) that best map known symbols (units, -3
    to 3) to the values read at their instants.
    """
    a = np.vstack([np.ones_like(units, dtype=float), units]).T
    (centre, scale), *_ = np.linalg.lstsq(a, values, rcond=None)
    return float(centre), float(scale)


def decide(values: np.ndarray, centre: float, scale: float) -> np.ndarray:
    """The nearest symbol, -3, -1, 1 or 3, to each value."""
    u = (np.asarray(values) - centre) / scale
    return np.clip(2 * np.floor(u / 2) + 1, -3, 3).astype(np.int8)


def deviation_levels(values: np.ndarray, decided: np.ndarray
                     ) -> tuple[float, float]:
    """
    The outer and inner deviation, half the distance between the mean
    levels of the outer symbols and of the inner ones.
    """
    def mean(level):
        v = values[decided == level]
        return float(np.mean(v)) if len(v) else float("nan")
    return ((mean(3) - mean(-3)) / 2, (mean(1) - mean(-1)) / 2)
