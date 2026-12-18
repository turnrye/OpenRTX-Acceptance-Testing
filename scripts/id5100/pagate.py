#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
PA gating of an ID-5100 key-up (the console's `pa gate`), from a HackRF
capture (int8 IQ at 2.4 MS/s, the channel 200 kHz above the centre).

    pagate.py <iq>

Prints JSON: the bursts found, their on level, the level between them in dB
below on (median, 5th and 95th percentiles, and the capture's own floor:
an off level at the floor means "under the floor"), 10-90 % rise and fall
of the amplitude, the on-time at half amplitude, the period, the largest
frequency jump in each burst's first and last 2 ms against its middle
(chirp), and the power in the adjacent channels (12.5 kHz wide at +-12.5
and +-25 kHz) in dBc, steady and over 4 ms at the rising and falling edges.
Checked on synthetic raised-cosine bursts: a 600 us ramp reads 354 us
10-90 %.
"""
import sys, math, json
import numpy as np
from scipy.signal import firwin, lfilter

RATE = 2400000
path = sys.argv[1]
raw = np.fromfile(path, np.int8).astype(np.float32)
z = raw[0::2] + 1j * raw[1::2]
z = z * np.exp(-2j * np.pi * 200000 / RATE * np.arange(len(z)))
peak_int8 = float(np.abs(raw).max())
# Envelope: +-25 kHz, decimated to 240 kS/s (4.17 us)
D = 10
h = firwin(255, 25000, fs=RATE)
zl = lfilter(h, 1, z)[127::D]
fs = RATE / D
a = np.abs(zl)
on_level = np.percentile(a, 95)
floor = np.percentile(a, 5)
mid = on_level / 2
on = a > mid
edges = np.diff(on.astype(int))
rises = np.nonzero(edges == 1)[0]
falls = np.nonzero(edges == -1)[0]
bursts = []
for r in rises:
    f = falls[falls > r]
    if not len(f):
        break
    f = f[0]
    if (f - r) / fs < 0.005:
        continue
    seg_on = a[r + int(0.004 * fs): f - int(0.004 * fs)]
    lvl = np.median(seg_on) if len(seg_on) else a[r:f].max()
    # 10-90 % on the rising edge, searching +-3 ms around the 50 % crossing
    w = int(0.003 * fs)
    up = a[max(0, r - w): r + w]
    t10 = np.argmax(up > 0.1 * lvl); t90 = np.argmax(up > 0.9 * lvl)
    dn = a[f - w: f + w]
    d90 = np.argmax(dn < 0.9 * lvl); d10 = np.argmax(dn < 0.1 * lvl)
    # Chirp: instantaneous frequency in the first/last 2 ms vs the burst's middle
    ph = np.angle(zl[r:f])
    inst = np.diff(np.unwrap(ph)) * fs / (2 * math.pi)
    n2 = int(0.002 * fs)
    middle = np.median(inst[n2:-n2]) if len(inst) > 3 * n2 else np.median(inst)
    bursts.append({"start_s": r / fs, "on_ms": (f - r) / fs * 1e3,
                   "rise_us": (t90 - t10) / fs * 1e6, "fall_us": (d10 - d90) / fs * 1e6,
                   "on_dbfs": 20 * math.log10(lvl / 127),
                   "chirp_start_hz": float(np.max(np.abs(inst[:n2] - middle))) if len(inst) > n2 else None,
                   "chirp_end_hz": float(np.max(np.abs(inst[-n2:] - middle))) if len(inst) > n2 else None,
                   "freq_hz": float(middle), "r": int(r), "f": int(f)})
# Off: between bursts, away from the edges
offs = []
for b1, b2 in zip(bursts, bursts[1:]):
    s = b1["f"] + int(0.004 * fs); e = b2["r"] - int(0.004 * fs)
    if e > s:
        offs.append(a[s:e])
off_all = np.concatenate(offs) if offs else np.array([floor])
on_med = np.median([10 ** (b["on_dbfs"] / 20) * 127 for b in bursts]) if bursts else on_level
# The capture's own floor: the 2nd percentile of the whole envelope before the first burst
pre = a[: bursts[0]["r"] - int(0.01 * fs)] if bursts and bursts[0]["r"] > int(0.02 * fs) else a[:1000]
floor_db = 20 * math.log10(max(np.median(pre), 1e-6) / on_med)
off_db = 20 * math.log10(max(np.median(off_all), 1e-6) / on_med)
off_p95_db = 20 * math.log10(max(np.percentile(off_all, 95), 1e-6) / on_med)
off_p5_db = 20 * math.log10(max(np.percentile(off_all, 5), 1e-6) / on_med)
# Adjacent channel power at the edges, full rate, 4 ms windows centred on each edge
N = int(0.004 * RATE)
def acp(centres):
    specs = []
    for c in centres:
        c *= D
        s = z[max(0, c - N // 2): c + N // 2]
        if len(s) < N:
            continue
        specs.append(np.abs(np.fft.fftshift(np.fft.fft(s * np.hanning(N)))) ** 2)
    if not specs:
        return {}
    p = np.mean(specs, axis=0)
    f = (np.arange(N) - N // 2) * RATE / N
    return p, f
def band(p, f, lo, hi):
    return p[(f >= lo) & (f < hi)].sum()
# Reference: steady on, mid-burst windows
mids = [(b["r"] + b["f"]) // 2 for b in bursts]
pm, fm = acp(mids)
ref = band(pm, fm, -6250, 6250)
out = {}
for name, cs in (("steady", mids), ("rise", [b["r"] for b in bursts]), ("fall", [b["f"] for b in bursts])):
    p, f = acp(cs)
    out[name] = {f"{k}": round(10 * math.log10(max(band(p, f, lo, hi), 1e-20) / ref), 1)
                 for k, lo, hi in (("-25k", -31250, -18750), ("-12.5k", -18750, -6250),
                                   ("+12.5k", 6250, 18750), ("+25k", 18750, 31250))}
res = {"bursts": len(bursts), "peak_int8": peak_int8,
       "on_dbfs_median": round(float(np.median([b["on_dbfs"] for b in bursts])), 1) if bursts else None,
       "off_db_below_on_median": round(off_db, 1), "off_db_p5_p95": [round(off_p5_db, 1), round(off_p95_db, 1)],
       "capture_floor_db_below_on": round(floor_db, 1),
       "on_ms": [round(float(np.median([b["on_ms"] for b in bursts])), 2), round(min(b["on_ms"] for b in bursts), 2), round(max(b["on_ms"] for b in bursts), 2)] if bursts else None,
       "period_ms": round(float(np.median(np.diff([b["start_s"] for b in bursts]))) * 1e3, 2) if len(bursts) > 1 else None,
       "rise_us_median": round(float(np.median([b["rise_us"] for b in bursts])), 0) if bursts else None,
       "fall_us_median": round(float(np.median([b["fall_us"] for b in bursts])), 0) if bursts else None,
       "chirp_start_hz_max": round(max(b["chirp_start_hz"] or 0 for b in bursts), 0) if bursts else None,
       "chirp_end_hz_max": round(max(b["chirp_end_hz"] or 0 for b in bursts), 0) if bursts else None,
       "carrier_offset_hz": round(float(np.median([b["freq_hz"] for b in bursts])), 0) if bursts else None,
       "acp_dbc": out}
print(json.dumps(res, indent=1))
