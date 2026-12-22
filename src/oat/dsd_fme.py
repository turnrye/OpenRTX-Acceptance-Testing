# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
DSD-FME (https://github.com/lwvmobile/dsd-fme) as a second opinion on a
DMR capture's calls: an independent decoder run over the same IQ, its log
read back into calls, and those compared with oat.dmr_calls'.

DSD-FME reads a 48 kHz mono WAV of an FM discriminator's output, as an
SDR program's audio would give it; the capture is demodulated to that
(oat.fsk4) and written out. It prints what it decodes on stderr, a line
per burst: the sync with its slot and colour code, then a link control
(SLOT n TGT= SRC=), talker alias or embedded GPS line under it. A call is
the run of one link control on one slot until its terminator.

It is optional: nothing here needs it unless asked, and find() says
whether it is there (OAT_DSD_FME names the executable, or a wrapper
script, when it isn't on the PATH as dsd-fme). Its log names IDs and
talker aliases: a capture of other people's traffic is compared here, and
only the counts kept.
"""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from scipy.io import wavfile

from oat import fsk4
from oat.analysis import to_analysis_rate

# The environment variable naming the executable
EXECUTABLE_ENV = "OAT_DSD_FME"
# Its WAV input's rate
WAV_RATE = fsk4.BASEBAND_RATE
# int16 per Hz of deviation: DMR's outer symbols, 1944 Hz, at about half
# of full scale; DSD-FME follows the level, so this need only keep clear
# of clipping
WAV_SCALE = 8.0
# Longest a run may take, in seconds of real time per second of capture,
# and at least
TIMEOUT_PER_S = 5.0
MIN_TIMEOUT_S = 30.0
# How far apart two readings of one GPS Info may be, in degrees: DSD-FME
# prints five decimals and rounds a negative value one step (under 2e-5)
# off ours
GPS_TOLERANCE_DEG = 1e-4
# Sync lines a colour code must be on to be a call's: DSD-FME prints the
# last colour code it decoded on every voice burst's line, and now and then
# that is one read wrong; one on fewer lines counts only when it is the
# only one
CC_MIN_LINES = 2
# The bits of a source ID that Motorola's Capacity Plus LC (FID 0x10, FLCO
# 4 and 7) carries, as DSD-FME reads it
CAP_PLUS_SOURCE_MASK = 0xFFFF

_ANSI = re.compile(rb"\x1b\[[0-9;]*m")
_SYNC = re.compile(r"Sync: ([+-])DMR\s+(.*?)\| Color Code=(\d+|XX) \|\s*(.*)")
_LC = re.compile(r"^\s*SLOT (\d) TGT=(\d+) SRC=(\d+) (.*)")
_TA_HEADER = re.compile(r"Talker Alias LC Header; Format (\d)")
_TA = re.compile(r"Talker Alias Block Num: \d+; Valid Block; Talker Alias: "
                 r"(.*)$")
_GPS = re.compile(r"Embedded GPS:.*\((-?[\d.]+), (-?[\d.]+)\)")
_CAP_STATUS = re.compile(r"Capacity Plus Channel Status - FL: (\d) TS: (\d) "
                         r"RS: (\d) - Rest LSN: (\d+)")
_CAP_SLCO = re.compile(r"SLCO Capacity Plus Site: (\d+) - Rest LSN: (\d+)")


def find() -> str | None:
    """The DSD-FME executable: OAT_DSD_FME, or dsd-fme on the PATH."""
    named = os.environ.get(EXECUTABLE_ENV)
    if named:
        return named if os.access(named, os.X_OK) else None
    return shutil.which("dsd-fme")


def discriminator_wav(iq, rate: float, path, nominal_offset_hz: float = 0.0
                      ) -> float:
    """
    Write a capture, an array or blocks, as DSD-FME reads it: the
    deviation of the signal near nominal_offset_hz, at WAV_RATE, int16.
    Returns its length in seconds.
    """
    iq, rate, offset = to_analysis_rate(iq, rate, nominal_offset_hz)
    if not len(iq):
        dev = np.zeros(0)
    else:
        dev = fsk4.demodulate(iq, rate, 0, len(iq), offset).deviation_hz
    wavfile.write(str(path), WAV_RATE,
                  np.clip(dev * WAV_SCALE, -32767, 32767).astype(np.int16))
    return len(dev) / WAV_RATE


def run(wav, executable: str | None = None,
        timeout_s: float | None = None, mode: str = "-fs") -> bytes:
    """
    DSD-FME's log of a WAV from discriminator_wav(): DMR only (-fs) unless
    `mode` says otherwise (-f1, P25 Phase 1 only), no audio out. Its
    stderr, raw: a talker alias in ISO 8-bit is printed in that encoding,
    the rest in UTF-8.
    """
    exe = executable or find()
    if exe is None:
        raise FileNotFoundError("DSD-FME isn't installed: put dsd-fme on "
                                f"the PATH or name it in {EXECUTABLE_ENV}")
    if timeout_s is None:
        rate, data = wavfile.read(str(wav), mmap=True)
        timeout_s = max(MIN_TIMEOUT_S, TIMEOUT_PER_S * len(data) / rate)
    env = {**os.environ, "LC_ALL": "C.UTF-8"}
    done = subprocess.run([exe, mode, "-i", str(wav), "-o", "null"],
                          stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=timeout_s, env=env, cwd=Path(wav).parent)
    return done.stderr


class _Reader:
    """DSD-FME's log, followed a line at a time into calls."""

    def __init__(self):
        self.calls: list[dict] = []
        self.cap_plus: list[dict] = []
        self.open: dict[int, dict] = {}  # by slot
        self.slot, self.cc, self.burst, self.direct = 1, -1, "", False
        self.alias_format: dict[int, int] = {}

    def line(self, raw: bytes) -> None:
        latin = self.alias_format.get(self.slot) == 1 \
            and b"Talker Alias:" in raw
        text = raw.decode("latin-1" if latin else "utf-8", errors="replace")
        m = _SYNC.search(text)
        if m:
            self._sync(m)
            return
        m = _LC.match(text)
        if m:
            self._lc(int(m[1]), int(m[2]), int(m[3]), m[4])
            return
        call = self.open.get(self.slot)
        m = _TA_HEADER.search(text)
        if m:
            self.alias_format[self.slot] = int(m[1])
        m = _TA.search(text)
        if m and call is not None:
            call["talker_alias"] = m[1].rstrip()
        m = _GPS.search(text)
        if m and call is not None:
            call["gps"] = {"latitude": float(m[1]),
                           "longitude": float(m[2])}
        m = _CAP_STATUS.search(text)
        if m:
            self.cap_plus.append({"kind": "channel_status",
                                  "fl": int(m[1]), "ts": int(m[2]),
                                  "rs": int(m[3]), "rest_lsn": int(m[4])})
        m = _CAP_SLCO.search(text)
        if m:
            self.cap_plus.append({"kind": "slco", "site": int(m[1]),
                                  "rest_lsn": int(m[2])})

    def _sync(self, m) -> None:
        lights = m[2]
        self.direct = "MS/DM" in lights
        if "[slot2]" in lights.lower():
            self.slot = 2
        elif "[slot1]" in lights.lower():
            self.slot = 1
        self.burst = m[4].strip()
        # A burst whose FEC failed names a colour code it didn't check
        self.cc = int(m[3]) if m[3] != "XX" and "ERR" not in self.burst \
            else -1
        call = self.open.get(self.slot)
        if call is not None and self.cc >= 0:
            seen = call["_cc_lines"]
            seen[self.cc] = seen.get(self.cc, 0) + 1
        if self.burst.startswith("TLC") and call is not None:
            call["terminated"] = True

    def _lc(self, slot: int, target: int, source: int, rest: str) -> None:
        # The slot of the sync line before it: in direct mode (MS/DM)
        # DSD-FME numbers every call slot 1
        slot = self.slot
        cap_plus = rest.startswith("Cap+")
        kind = "private" if "Private" in rest else "group"
        call = self.open.get(slot)
        # The Capacity Plus LC carries 16 bits of the source
        same = call is not None and call["destination_id"] == target \
            and (call["source_id"] == source or (cap_plus or call["cap_plus"])
                 and call["source_id"] & CAP_PLUS_SOURCE_MASK
                 == source & CAP_PLUS_SOURCE_MASK)
        terminator = self.burst.startswith("TLC")
        if same and (not call["terminated"] or terminator):
            call["lc_lines"] += 1
            if call["cap_plus"] and not cap_plus:
                # The standard LC names the whole source
                call["cap_plus"], call["source_id"] = False, source
            if terminator:
                call["terminated"] = True
            return
        call = {"timeslot": None if self.direct else slot,
                "source_id": source, "destination_id": target,
                "group_call": kind == "group", "cap_plus": cap_plus,
                "colour_codes": [], "_cc_lines": {self.cc: 1}
                if self.cc >= 0 else {},
                "terminated": terminator, "lc_lines": 1,
                "talker_alias": None, "gps": None}
        self.open[slot] = call
        self.calls.append(call)


def parse_log(log: bytes | str) -> dict:
    """
    The calls in DSD-FME's log, in the order they started: each with its
    timeslot (None in direct mode, where DSD-FME doesn't tell them),
    source_id, destination_id, group_call, colour_codes, whether its
    terminator was seen, and its talker_alias and gps (latitude,
    longitude) when its embedded LCs carried them. cap_plus marks a call
    seen only in Motorola's Capacity Plus LC (16 bits of the source). Also
    the Capacity Plus channel status and site Short LC lines (cap_plus).
    """
    if isinstance(log, str):
        log = log.encode()
    reader = _Reader()
    for raw in _ANSI.sub(b"", log).splitlines():
        reader.line(raw)
    for call in reader.calls:
        seen = call.pop("_cc_lines")
        sure = [cc for cc, n in seen.items() if n >= CC_MIN_LINES]
        call["colour_codes"] = sorted(sure or seen)
    return {"calls": reader.calls, "cap_plus": reader.cap_plus}


def _ours(call) -> dict:
    c = call if isinstance(call, dict) else call.as_dict()
    told = c.get("timeslot_source") in ("cach", "sync")
    return {"timeslot": c["timeslot"] if told else None,
            "source_id": c["source_id"],
            "destination_id": c["destination_id"],
            "colour_codes": list(c.get("colour_codes") or []),
            "talker_alias": c.get("talker_alias"), "gps": c.get("gps")}


def _same_call(a: dict, b: dict) -> bool:
    slots = a["timeslot"] is None or b["timeslot"] is None \
        or a["timeslot"] == b["timeslot"]
    mask = CAP_PLUS_SOURCE_MASK if b.get("cap_plus") else 0xFFFFFF
    return slots and a["source_id"] & mask == b["source_id"] & mask \
        and a["destination_id"] == b["destination_id"]


def _gps_agrees(a, b) -> bool:
    if not a or not b:
        return not a and not b
    return abs(a["latitude"] - b["latitude"]) <= GPS_TOLERANCE_DEG \
        and abs(a["longitude"] - b["longitude"]) <= GPS_TOLERANCE_DEG


def compare(ours: list, theirs: list[dict]) -> dict:
    """
    oat.dmr_calls' voice calls (DmrCall or their dictionaries) against
    DSD-FME's (parse_log), matched in order by source, destination and,
    where both tell it, timeslot. Counts: calls each found, matched, found
    by one only; of the matched, how many agree on colour code, talker
    alias and position where either has one. Lists the disagreements. A
    call DSD-FME saw only Capacity Plus LCs of is matched on the 16 bits
    of the source they carry.
    """
    mine = [_ours(c) for c in ours
            if (c if isinstance(c, dict) else c.as_dict())["kind"] == "voice"
            and (c if isinstance(c, dict) else c.as_dict())["source_id"]
            >= 0]
    dsd = list(theirs)
    used: set[int] = set()
    pairs = []
    for i, a in enumerate(mine):
        for j, b in enumerate(dsd):
            if j not in used and _same_call(a, b):
                used.add(j)
                pairs.append((i, j))
                break
    paired = {i for i, _ in pairs}
    out = {"ours": len(mine), "dsd_fme": len(dsd), "matched": len(pairs),
           "only_ours": len(mine) - len(pairs),
           "only_dsd_fme": len(dsd) - len(pairs),
           "colour_code": {"compared": 0, "agree": 0},
           "talker_alias": {"compared": 0, "agree": 0},
           "gps": {"compared": 0, "agree": 0},
           "disagreements": []}
    for i, j in pairs:
        a, b = mine[i], dsd[j]
        checks = {
            "colour_code": (bool(a["colour_codes"] and b["colour_codes"]),
                            set(a["colour_codes"]) == set(b["colour_codes"])),
            "talker_alias": (bool(a["talker_alias"] or b["talker_alias"]),
                             (a["talker_alias"] or "").rstrip()
                             == (b["talker_alias"] or "").rstrip()),
            "gps": (bool(a["gps"] or b["gps"]),
                    _gps_agrees(a["gps"], b["gps"])),
        }
        for name, (compared, agree) in checks.items():
            if not compared:
                continue
            out[name]["compared"] += 1
            out[name]["agree"] += int(agree)
            if not agree:
                out["disagreements"].append(
                    {"field": name, "ours": a[name if name != "colour_code"
                                              else "colour_codes"],
                     "dsd_fme": b[name if name != "colour_code"
                                  else "colour_codes"],
                     "source_id": a["source_id"],
                     "destination_id": a["destination_id"]})
    for i, a in enumerate(mine):
        if i not in paired:
            out["disagreements"].append({"field": "call", "ours": a,
                                         "dsd_fme": None})
    for j, b in enumerate(dsd):
        if j not in used:
            out["disagreements"].append({"field": "call", "ours": None,
                                         "dsd_fme": b})
    total = max(len(mine), len(dsd))
    out["agreement"] = len(pairs) / total if total else 1.0
    return out


def cross_check(iq, rate: float, ours: list,
                nominal_offset_hz: float = 0.0,
                executable: str | None = None, workdir=None) -> dict:
    """
    Run DSD-FME over a capture (an array or blocks) and compare its calls
    with `ours`, oat.dmr_calls' of the same capture (compare()). Adds
    DSD-FME's calls and Capacity Plus lines under dsd_fme_calls and
    cap_plus. The WAV goes in `workdir`, or a temporary directory.
    """
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(workdir or tmp) / "dsd-fme-input.wav"
        discriminator_wav(iq, rate, wav, nominal_offset_hz)
        parsed = parse_log(run(wav, executable))
    return {**compare(ours, parsed["calls"]),
            "dsd_fme_calls": parsed["calls"],
            "cap_plus": parsed["cap_plus"]}


# P25 Phase 1 (-f1) ---------------------------------------------------------

_P25_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_P25_SYNC = re.compile(r"Sync: [+-]P25p1\s+NAC/CC: ([0-9A-Fa-f]+);\s*(\w+)")
_P25_GROUP = re.compile(r"(Emergency )?(Encrypted )?Group Voice Channel "
                        r"User - Group (\d+) Source (\d+)")
_P25_UNIT = re.compile(r"(Emergency )?(Encrypted )?Unit to Unit Voice "
                       r"Channel User - Target (\d+) Source (\d+)")
_P25_ES = re.compile(r"(HDU|LDU2)\s+ALG ID: 0x([0-9A-Fa-f]+) KEY ID: "
                     r"0x([0-9A-Fa-f]+)")
_P25_TSBK = re.compile(r"^\s*([A-Z][A-Za-z /-]+)$")


def parse_p25_log(log: bytes | str) -> dict:
    """
    DSD-FME's log of P25 Phase 1 (-f1): the data units in order (name and
    NAC), the link controls it read (group or unit to unit, source,
    destination, emergency and encrypted flags as it prints them), the
    encryption syncs (where, ALGID, key ID), and the TSBK names after
    each TSBK.
    """
    if isinstance(log, bytes):
        log = log.decode("utf-8", errors="replace")
    out = {"units": [], "nacs": [], "link_controls": [], "encryption": [],
           "tsbks": []}
    last = None
    for raw in log.splitlines():
        line = _P25_ANSI.sub("", raw).strip()
        m = _P25_SYNC.search(line)
        if m:
            nac = int(m.group(1), 16)
            last = m.group(2)
            out["units"].append({"name": last, "nac": nac})
            if nac not in out["nacs"]:
                out["nacs"].append(nac)
            continue
        m = _P25_GROUP.search(line) or _P25_UNIT.search(line)
        if m:
            group = "Group Voice" in line
            out["link_controls"].append({
                "unit": last, "group_call": group,
                "emergency": bool(m.group(1)), "encrypted": bool(m.group(2)),
                "destination_id": int(m.group(3)),
                "source_id": int(m.group(4))})
            continue
        m = _P25_ES.search(line)
        if m:
            out["encryption"].append({"unit": m.group(1),
                                      "algid": int(m.group(2), 16),
                                      "kid": int(m.group(3), 16)})
            continue
        m = _P25_TSBK.match(line)
        if m and last == "TSBK":
            out["tsbks"].append(m.group(1).strip())
            last = None
    return out
