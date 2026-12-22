#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Decode a DMR mobile's transmission captured by a HackRF (int8 IQ at
2.4 MS/s) and check when its PA opens and closes around each burst.

    dmrdecode.py <iq> [--shift HZ] [--continuous]

Written from ETSI TS 102 361-1 and sharing no code with the firmware, so a
mistake there does not decode here. Prints key=value fields:

    src dst       the voice LC header's IDs; flco 0 a group call, 3 a private
    lc_bad        LC headers whose Reed-Solomon check fails
    headers terminators superframes
    bursts lost   bursts with their carrier on air, and voice bursts of the
                  superframes seen that have no carrier
    fec_errors    bits corrected in the voice frames' two Golay words
    sync_errors   symbols wrong in the voice syncs
    lead_min_ms lead_max_ms tail_min_ms tail_max_ms
                  the PA's half amplitude before a burst's first symbol and
                  after its last: negative cuts the burst, over 1.25 is in
                  the other slot
    off_db        the carrier in the other slot against a burst's

--continuous: a carrier without slots (a test vector): no PA times.
"""

import argparse
import sys

import numpy as np
from scipy.signal import firwin, resample_poly

RATE = 2400000
FS = 48000
SPS = 10
BURST = 132                     # symbols
SYNC_AT = 54                    # the sync's first symbol in a burst
VOICE = 0x7F7D5DD57DFD
DATA = 0xD5D7F77FD757
LEVEL = {1: 3, 0: 1, 2: -1, 3: -3}      # a dibit's deviation, 648 Hz a step
STEP_HZ = 648.0


def sync_symbols(word: int) -> np.ndarray:
    return np.array([LEVEL[(word >> (46 - 2 * i)) & 3] for i in range(24)],
                    float)


def golay23_table() -> np.ndarray:
    """The 4096 words of Golay (23,12), g(x) = 0xC75, as integers."""
    out = np.zeros(4096, np.int64)
    for v in range(4096):
        r = v << 11
        for b in range(22, 10, -1):
            if r >> b & 1:
                r ^= 0xC75 << (b - 11)
        out[v] = (v << 11) | r
    return out


G23 = golay23_table()
G24 = np.array([(int(w) << 1) | (bin(int(w)).count("1") & 1) for w in G23])
POP = np.array([bin(i).count("1") for i in range(4096)])

# A voice frame's 36 dibits: which vector and bit each one's high and low
# bits belong to (TS 102 361-1 annex E)
RW = [0, 1] * 11 + [0, 2] * 7
RX = [23, 10, 22, 9, 21, 8, 20, 7, 19, 6, 18, 5, 17, 4, 16, 3, 15, 2, 14, 1,
      13, 0, 12, 10, 11, 9, 10, 8, 9, 7, 8, 6, 7, 5, 6, 4]
RY = [0, 2] * 4 + [0, 3] * 2 + [1, 3] * 12
RZ = [5, 3, 4, 2, 3, 1, 2, 0, 1, 13, 0, 12, 22, 11, 21, 10, 20, 9, 19, 8, 18,
      7, 17, 6, 16, 5, 15, 4, 14, 3, 13, 2, 12, 1, 11, 0]


def nearest(table: np.ndarray, word: int):
    d = table ^ word
    n = POP[d & 0xFFF] + POP[d >> 12]
    i = int(np.argmin(n))
    return i, int(n[i])


def voice_errors(dibits) -> int:
    """Bits corrected in a voice frame's Golay words C0 and C1."""
    c = [0, 0, 0, 0]
    for i, d in enumerate(dibits):
        c[RW[i]] |= (int(d) >> 1) << RX[i]
        c[RY[i]] |= (int(d) & 1) << RZ[i]
    u0, e0 = nearest(G24, c[0])
    p, mask = 16 * u0, 0
    for _ in range(23):
        p = (173 * p + 13849) & 0xFFFF
        mask = (mask << 1) | (p >> 15)
    return e0 + nearest(G23, c[1] ^ mask)[1]


def gf_mul(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = (a << 1) ^ (0x11D if a & 0x80 else 0)
        b >>= 1
    return r


def lc_header(bits, mask: int):
    """The 12 bytes of a BPTC (196,96) burst; None if its RS check fails."""
    raw = list(bits[:98]) + list(bits[166:264])
    m = [raw[(i * 181) % 196] for i in range(196)]
    info = m[4:12]
    for r in range(1, 9):
        info += m[1 + 15 * r:12 + 15 * r]
    lc = [int("".join(str(int(b)) for b in info[8 * i:8 * i + 8]), 2)
          for i in range(12)]
    for i in range(3):
        lc[9 + i] ^= mask
    for root in (2, 4, 8):
        s = 0
        for b in lc:
            s = gf_mul(s, root) ^ b
        if s:
            return None
    return lc


def decode(z: np.ndarray, continuous: bool = False) -> dict:
    """The report of a transmission at 48 kHz, its carrier near 0 Hz."""
    amp = np.abs(z)
    top = np.percentile(amp, 98)
    on = amp > top / 2
    f = np.r_[0, np.angle(z[1:] * np.conj(z[:-1]))] * FS / (2 * np.pi)
    f = np.where(np.convolve(amp, np.ones(9) / 9, "same") > top / 4, f, 0)
    # The symbols: the deviation averaged over the middle of each
    f = np.convolve(f, np.ones(5) / 5, "same") / STEP_HZ

    # Syncs: the correlation at every sample, its offset and gain taken out
    found = []
    for kind, word in (("voice", VOICE), ("data", DATA)):
        s = sync_symbols(word)
        cols = np.stack([f[i * SPS:len(f) - (23 - i) * SPS] for i in range(24)])
        mean = cols.mean(axis=0)
        cols = cols - mean
        c = (s - s.mean()) @ cols
        n = np.sqrt((cols ** 2).sum(axis=0) * ((s - s.mean()) ** 2).sum())
        gain = c / ((s - s.mean()) ** 2).sum()
        c = np.where((gain > 0.6) & (gain < 1.5), c / (n + 1e-9), 0)
        while c.max(initial=0) > 0.9:
            i = int(np.argmax(c))
            near = slice(max(0, i - 4), i + 5)
            w = np.clip(c[near] - 0.9, 0, None)
            at = float((np.arange(near.start, near.start + len(w)) * w).sum()
                       / w.sum())
            sym = np.round((cols[:, i] / gain[i] + s.mean() - 1) / 2) * 2 + 1
            found.append((at - SYNC_AT * SPS, kind,
                          int((np.clip(sym, -3, 3) != s).sum()),
                          float(mean[i] - gain[i] * s.mean()), float(gain[i])))
            c[max(0, i - 1200):i + 1200] = 0
    found.sort()
    r = {"headers": 0, "terminators": 0, "superframes": 0, "lc_bad": 0,
         "bursts": 0, "lost": 0, "fec_errors": 0, "sync_errors": 0}
    if not found:
        return r

    def dibits(start: float, off: float, gain: float):
        """A burst's symbols as dibits."""
        i = np.round(start + np.arange(BURST) * SPS).astype(int)
        v = (f[np.clip(i, 0, len(f) - 1)] - off) / gain
        return np.where(v > 2, 1, np.where(v > 0, 0, np.where(v > -2, 2, 3)))

    starts = []
    for at, kind, errors, off, gain in found:
        if kind == "data":
            d = dibits(at, off, gain)
            bits = np.stack([d >> 1, d & 1], axis=1).reshape(-1)
            dt = int("".join(str(int(b)) for b in bits[102:106]), 2)
            starts.append(at)
            if dt not in (1, 2):
                continue
            r["headers" if dt == 1 else "terminators"] += 1
            lc = lc_header(bits, 0x96 if dt == 1 else 0x99)
            if lc is None:
                r["lc_bad"] += 1
            elif dt == 1:
                r.update(flco=lc[0] & 0x3F, cc=int(
                    "".join(str(int(b)) for b in bits[98:102]), 2),
                    dst=(lc[3] << 16) | (lc[4] << 8) | lc[5],
                    src=(lc[6] << 16) | (lc[7] << 8) | lc[8])
            continue
        r["superframes"] += 1
        r["sync_errors"] += errors
        for n in range(6):
            b = at + n * 0.06 * FS
            mid = int(b + BURST * SPS / 2)
            starts.append(b)
            if mid >= len(on) or not on[mid]:
                r["lost"] += 1
                continue
            d = dibits(b, off, gain)
            v = np.r_[d[:54], d[78:]]
            r["fec_errors"] += sum(voice_errors(v[36 * i:36 * i + 36])
                                   for i in range(3))
    r["first_ms"] = round(starts[0] * 1000 / FS, 1)

    # The PA around each burst: from the half amplitude either side of its
    # middle. The first symbol starts half a symbol before its centre
    lead, tail, off_db = [], [], []
    for b in starts:
        mid = int(b + BURST * SPS / 2)
        if continuous or mid >= len(on) or not on[mid]:
            continue
        r["bursts"] += 1
        up, down = mid, mid
        while up > 0 and on[up - 1]:
            up -= 1
        while down < len(on) - 1 and on[down + 1]:
            down += 1
        lead.append((b - SPS / 2 - up) * 1000 / FS)
        tail.append((down - (b + (BURST - 0.5) * SPS)) * 1000 / FS)
        o = amp[mid + 1440 - 480:mid + 1440 + 480]
        if len(o):
            off_db.append(20 * np.log10(np.median(o) / top + 1e-6))
    if lead:
        r.update(lead_min_ms=round(min(lead), 2), lead_max_ms=round(max(lead), 2),
                 tail_min_ms=round(min(tail), 2), tail_max_ms=round(max(tail), 2),
                 off_db=round(float(max(off_db)), 1))
    return r


def load(path: str, shift_hz: float) -> np.ndarray:
    """An int8 IQ capture's channel at 48 kHz, in parts: they are large."""
    raw = np.memmap(path, np.int8, "r")
    raw = raw[:len(raw) // 2 * 2]
    z = raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)
    z *= np.exp(-2j * np.pi * shift_hz / RATE
                * np.arange(len(z))).astype(np.complex64)
    return resample_poly(z, 1, RATE // FS, window=firwin(1201, 9000, fs=RATE))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("iq")
    ap.add_argument("--shift", type=float, default=200000)
    ap.add_argument("--continuous", action="store_true")
    a = ap.parse_args()
    r = decode(load(a.iq, a.shift), a.continuous)
    print(" ".join(f"{k}={v}" for k, v in r.items()))
    return 0 if r["headers"] or r["superframes"] else 1


if __name__ == "__main__":
    sys.exit(main())
