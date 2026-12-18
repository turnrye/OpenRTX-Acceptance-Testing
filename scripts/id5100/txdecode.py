#!/usr/bin/env python3
# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Decode an ID-5100 key-up captured by a HackRF (int8 IQ at 2.4 MS/s, the
channel 200 kHz above the centre): FM-demodulate it to the radio's symbol
deviation at 24 kHz and run the call vectors' receiver on it
(callgen rx, built by build-callgen.sh), which prints the call's fields.

    txdecode.py <iq> p25|dstar|dmr|dmr_bs <out> [--callgen PATH]
        [--ambe2-ref PATH] [--invert]

Writes <out>.rx24k (the deviation, s16) and <out>.rxout (the frames);
P25 also <out>.imbe. DMR's voice frames go through id5100-dsp's AMBE+2 on
the host (ambe2_ref) to <out>.ambe2.s16, when one is found. The callgen
and ambe2_ref paths can come from CALLGEN and AMBE2_REF instead.
"""

import argparse
import glob
import math
import os
import subprocess
import sys

import numpy as np
from scipy.signal import firwin, lfilter

RATE = 2400000
SHIFT_HZ = 200000
# Deviation per count of each mode's demodulator input
HZ_PER_COUNT = {"p25": 0.1125, "dstar": 0.075, "dmr": 0.109905020,
                "dmr_bs": 0.109905020}
DEFAULT_CALLGEN = "~/workspace/id5100-bench-tools/bin/callgen"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("iq")
    ap.add_argument("mode", choices=sorted(HZ_PER_COUNT))
    ap.add_argument("out")
    ap.add_argument("--callgen", default=os.environ.get("CALLGEN",
                                                         DEFAULT_CALLGEN))
    ap.add_argument("--ambe2-ref", default=os.environ.get("AMBE2_REF"))
    ap.add_argument("--invert", action="store_true",
                    default=bool(os.environ.get("INV")),
                    help="negate the deviation")
    a = ap.parse_args()
    callgen = os.path.expanduser(a.callgen)
    if not os.path.exists(callgen):
        sys.exit(f"no callgen at {callgen}: build it with build-callgen.sh "
                 "or pass --callgen")

    x = np.fromfile(a.iq, np.int8).astype(np.float32).reshape(-1, 2)
    z = x[:, 0] + 1j * x[:, 1]
    z = z * np.exp(-2j * np.pi * SHIFT_HZ / RATE * np.arange(len(z)))
    z = lfilter(firwin(301, 9000, fs=RATE), 1, z)[::50]       # 48 kHz
    p = np.abs(z)
    on = p > p.max() * 0.3
    print("keyed %.2f s" % (on.sum() / 48000))
    f = np.angle(z[1:] * np.conj(z[:-1])) * 48000 / (2 * math.pi)
    if on.any():
        f = f - np.median(f[on[1:]])
    f = np.where(on[1:], f, 0)
    if a.invert:
        f = -f
    counts = np.clip(np.round(f / HZ_PER_COUNT[a.mode]), -32768, 32767)
    counts.astype("<i2")[0::2].tofile(a.out + ".rx24k")

    args = [callgen, "rx", a.mode, a.out + ".rx24k", a.out + ".rxout"]
    if a.mode == "p25":
        args.append(a.out + ".imbe")
    r = subprocess.run(args, capture_output=True, text=True)
    print(r.stdout[-1500:], r.stderr[-400:])

    # DMR: the voice payloads callgen wrote (9 bytes a frame, on air) through
    # id5100-dsp's AMBE+2 on the host (tools/ambe2_ref.cc), to speech and
    # FEC counts; the newest kit's ambe2_ref unless given
    if a.mode.startswith("dmr"):
        ref = a.ambe2_ref or (sorted(glob.glob(os.path.expanduser(
            "~/workspace/id5100-kits/*/ambe2_ref")) + sorted(glob.glob(
                os.path.expanduser("~/workspace/id5100-kits/*/tools/"
                                   "ambe2_ref")))) or [None])[-1]
        if ref:
            r = subprocess.run([ref, "dec", a.out + ".rxout",
                                a.out + ".ambe2.s16"],
                               capture_output=True, text=True)
            print("ambe2_ref:", r.stdout.strip(), r.stderr.strip()[-300:])
            print("speech in", a.out + ".ambe2.s16", "(8 kHz s16le); frames in",
                  a.out + ".rxout")
        else:
            print("no ambe2_ref: pass --ambe2-ref")
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
