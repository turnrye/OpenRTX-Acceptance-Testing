# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
The Icom ID-5100 running OpenRTX, as the bench drives it through its main
CPU's console (oat.console): the console's readouts parsed, the checks
before a key-up, the kits a run may flash, and a simulated radio that
answers as the real one does, so the suites run without hardware.

The radio has three processors: the main (RX610, OpenRTX), the head
(STM32) and the DSP (TI C5517), which demodulates every digital mode and
runs the vocoders (Codec 2 for M17, AMBE+2 for DMR, IMBE for P25, Icom's
AMBE overlay for D-STAR).
"""

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

from oat.console import fields, find_line, SimConsole

# Digital modes the console's `dv txtest` keys; FM and DMR it doesn't
KEYABLE_MODES = ("m17", "p25", "dstar")
# The console's `mode` words, and OpenRTX's opMode numbers it reports
MODES = {"fm": 1, "dmr": 2, "m17": 3, "p25": 4, "dstar": 5, "aprs": 8}
# The power below which the radio keys at Low (Id5100Radio::powerLevel())
LOW_BELOW_MW = 12000


class KeyupRefused(RuntimeError):
    """A key-up the bench won't make."""


# Readouts -------------------------------------------------------------

def parse_st(lines: list[str]) -> dict:
    """`st`: the tuners, each receiver's frequency and squelch, held."""
    out = {}
    line = find_line(lines, "active ")
    if line:
        m = re.match(r"active (\w) dual (\d) held (\d)", line)
        if m:
            out.update(active=m.group(1), dual=int(m.group(2)),
                       held=int(m.group(3)))
    line = find_line(lines, "tuners:")
    if line:
        m = re.search(r"ch (\d+) vfo (\d+) mode (\d+) S\d+ \| alt ch (\d+) "
                      r"vfo (\d+) mode (\d+)", line)
        if m:
            out.update(channel_hz=int(m.group(1)), vfo_hz=int(m.group(2)),
                       alt_channel_hz=int(m.group(4)))
    for band in "AB":
        line = find_line(lines, f"{band} ")
        if line:
            m = re.match(rf"{band} (\d+) sql=(\w+) rssi=(-?\d+)", line)
            if m:
                out[band] = {"hz": int(m.group(1)), "squelch": m.group(2),
                             "rssi": int(m.group(3))}
    line = find_line(lines, "txpwr ")
    if line:
        # A power line, in firmware that reports it: "txpwr <mW> <level>"
        m = re.match(r"txpwr (\d+)(?: mW)? (\w+)", line)
        if m:
            out.update(tx_power_mw=int(m.group(1)), tx_level=m.group(2))
    return out


def parse_mem(lines: list[str]) -> dict:
    """`mem`: the heap free now, its low-water mark since boot, its size."""
    line = find_line(lines, "mem heap")
    if line is None:
        raise ValueError("no mem line: " + " | ".join(lines))
    return fields(line, "mem heap")


def parse_call(line: str) -> dict:
    """`call`: the last call the operating mode heard."""
    head = fields(line.split("'", 1)[0], "call")
    strings = re.findall(r"'([^']*)'", line)
    names = ("src_name", "src_ext", "dst_name", "rpt1", "rpt2", "text")
    head.update(dict(zip(names, strings)))
    return head


def parse_dspfw_check(lines: list[str]) -> dict:
    """`dspfw check`: what answers the DSP's hello, and its Codec 2 overlay."""
    out = {}
    line = find_line(lines, "DSPFW CHECK")
    if line:
        parts = line.split()
        out.update(firmware=parts[2], version=parts[3] if len(parts) > 3
                   else "", proto=parts[4] if len(parts) > 4 else "")
    line = find_line(lines, "codec2 overlay:")
    if line:
        m = re.match(r"codec2 overlay: (\w+) \(dsp (\S+) abi (\d+) crc "
                     r"([0-9A-F]+)\)", line)
        if m:
            out.update(codec2=m.group(1), codec2_state=m.group(2),
                       codec2_abi=int(m.group(3)), codec2_crc=m.group(4))
    return out


def _slashes(text: str) -> list[int]:
    return [int(x) for x in text.split("/")]


def parse_counters(voc: list[str], st: list[str], dsp: list[str],
                   call: list[str], phy: list[str]) -> dict:
    """
    One snapshot of the counters a receive test compares before and after a
    call, from `dsp voc`, `dsp m17 st`, `dsp`, `call` and `phy`.
    """
    out = {}
    line = find_line(voc, "dsp voc overlay")
    if line:
        m = re.match(r"dsp voc overlay (\w+) .* codec (\d+)", line)
        if m:
            out["overlay"], out["codec"] = m.group(1), int(m.group(2))
    line = find_line(voc, "dsp voc route")
    if line:
        out["route"] = fields(line, "dsp voc route")
    line = find_line(voc, "dsp voc dmr frames")
    if line:
        out["dmr"] = fields(line, "dsp voc dmr")
    line = find_line(voc, "dsp voc dstar frames")
    if line:
        m = re.match(r"dsp voc dstar frames (\d+) fec ([\d/]+) gate ([\d/]+) "
                     r"refused (\d+)", line)
        if m:
            out["dstar"] = {"frames": int(m.group(1)),
                            "fec": _slashes(m.group(2)),
                            "gate": _slashes(m.group(3)),
                            "refused": int(m.group(4))}
    line = find_line(voc, "dsp voc p25 locks")
    if line:
        m = re.match(r"dsp voc p25 locks ([\d/]+) stops ([\d/]+) played (\d+) "
                     r"erased (\d+)", line)
        if m:
            locks = _slashes(m.group(1))
            out["p25"] = {"locks": locks[0], "unlocks": locks[1],
                          "stops": _slashes(m.group(2)),
                          "played": int(m.group(3)),
                          "erased": int(m.group(4))}
    line = find_line(st, "dsp st proto")
    if line:
        out["dsp_st"] = fields(line, "dsp st")
    line = find_line(st, "dsp st ringdrops")
    if line:
        out["link"] = fields(line, "dsp st")
    line = find_line(st, "dsp st spk ")
    if line:
        # The DSP's player over the last second (next-v3 8028d13d0 with
        # id5100-dsp 7bd5479): mean square, its dBFS, peak, frames by source
        out["dsp_spk"] = fields(line, "dsp st spk")
        m = re.search(r"\((-?[\d.]+|-inf) dBFS\)", line)
        if m:
            out["dsp_spk"]["dbfs"] = float(m.group(1))
    line = find_line(st, "dsp st dac ")
    if line:
        # What reached the PCM3008 DAC over the last second, per channel
        m = re.search(r"dacL (-?[\d.]+|-inf) dBFS dacR (-?[\d.]+|-inf) dBFS",
                      line)
        if m:
            out["dsp_dac"] = {"left_dbfs": float(m.group(1)),
                              "right_dbfs": float(m.group(2))}
    line = find_line(st, "dsp st flash crc")
    if line:
        out["flash_crc"] = line.split()[-1]
    line = find_line(st, "dsp st phy pol")
    if line:
        m = re.match(r"dsp st phy pol ([0-9A-F]+) found ([0-9A-F]+) flips (\d+)",
                     line)
        if m:
            out["pol"] = {"pol": int(m.group(1), 16),
                          "found": int(m.group(2), 16),
                          "flips": int(m.group(3))}
    for band in "AB":
        line = find_line(st, f"dsp st phy {band} ")
        if line:
            out[f"phy_{band}"] = fields(line, f"dsp st phy {band}")
    line = find_line(dsp, "codec dsp ")
    if line:
        out["codec_dsp"] = fields(line, "codec dsp")
    line = find_line(dsp, "af A ")
    if line:
        a, _, b = line[len("af A "):].partition(" B ")
        out["af"] = {"A": fields(a), "B": fields(b)}
    line = find_line(dsp, "spk wanted")
    if line:
        out["spk"] = fields(line, "spk")
    line = find_line(call, "call mode")
    if line:
        out["call"] = parse_call(line)
    line = find_line(phy, "phy want")
    if line:
        out["phy"] = fields(line, "phy")
    return out


def delta(before, after):
    """
    after - before for every number in two snapshots of the same shape;
    text and anything only one has is left out.
    """
    if isinstance(before, dict) and isinstance(after, dict):
        out = {}
        for k in after:
            if k in before:
                d = delta(before[k], after[k])
                if d is not None and d != {}:
                    out[k] = d
        return out
    if isinstance(before, list) and isinstance(after, list) \
            and len(before) == len(after):
        return [delta(a, b) for a, b in zip(before, after)]
    if isinstance(before, int) and isinstance(after, int) \
            and not isinstance(before, bool):
        return after - before
    return None


def parse_vocoder_selftest2(lines: list[str]) -> dict:
    """
    `dsp voc selftest c2` and `dsp voc selftest2`: the codec's flags,
    hashes and cycles per 20 ms frame (and their share of the C5517).
    """
    line = find_line(lines, "dsp voc selftest2 codec")
    if line is None:
        raise ValueError("no verdict line: " + " | ".join(lines[-3:]))
    m = re.match(r"dsp voc selftest2 codec (\d+) ran (\d) vec (\d) "
                 r"\(([0-9A-F]+) fec (\d+)\) tone (\d) \((\d+)/1000\) "
                 r"ref (\d) \(([0-9A-F]+) ([0-9A-F]+)\)", line)
    if not m:
        raise ValueError(f"unexpected verdict line: {line}")
    out = {"codec": int(m.group(1)), "ran": int(m.group(2)),
           "vec": int(m.group(3)), "vec_hash": m.group(4),
           "vec_fec": int(m.group(5)), "tone": int(m.group(6)),
           "tone_permille": int(m.group(7)), "ref": int(m.group(8)),
           "enc_hash": m.group(9), "dec_hash": m.group(10)}
    line = find_line(lines, "dsp voc selftest2 cycles")
    if line:
        m = re.match(r"dsp voc selftest2 cycles enc (\d+) \((\d+)%\) max (\d+), "
                     r"dec tone (\d+) max (\d+), dec speech (\d+) \((\d+)%\) "
                     r"max (\d+)", line)
        if m:
            out.update(enc_cycles=int(m.group(1)),
                       enc_percent=int(m.group(2)),
                       enc_max_cycles=int(m.group(3)),
                       dec_tone_cycles=int(m.group(4)),
                       dec_speech_cycles=int(m.group(6)),
                       dec_percent=int(m.group(7)),
                       dec_max_cycles=int(m.group(8)))
    return out


def parse_imbe_selftest(lines: list[str]) -> dict:
    """`dsp voc selftest`: IMBE's run, tone, hashes, cycles and fallback."""
    line = find_line(lines, "dsp voc selftest imbe ")
    ref = find_line(lines, "dsp voc selftest imbe ref")
    if line is None or line == ref:
        line = next((x for x in lines if x.startswith("dsp voc selftest imbe ")
                     and "ref C" not in x), None)
    if line is None:
        raise ValueError("no IMBE line: " + " | ".join(lines[-3:]))
    m = re.match(r"dsp voc selftest imbe (\d) tone (\d) \((\d+)/1000\) hash "
                 r"([0-9A-F]+) ([0-9A-F]+) cycles enc (\d+) dec (\d+) "
                 r"fallback (\d)", line)
    if not m:
        raise ValueError(f"unexpected IMBE line: {line}")
    out = {"ran": int(m.group(1)), "tone": int(m.group(2)),
           "tone_permille": int(m.group(3)), "enc_hash": m.group(4),
           "dec_hash": m.group(5), "enc_cycles": int(m.group(6)),
           "dec_cycles": int(m.group(7)), "fallback": int(m.group(8))}
    if ref:
        m = re.match(r"dsp voc selftest imbe ref C hash ([0-9A-F]+) "
                     r"([0-9A-F]+) cycles enc (\d+)", ref)
        if m:
            out.update(ref_enc_hash=m.group(1), ref_dec_hash=m.group(2),
                       ref_enc_cycles=int(m.group(3)))
    # 3.93 M cycles per 20 ms frame on the C5517 (console.cpp's 39322 per %)
    out["enc_percent"] = out["enc_cycles"] // 39322
    out["dec_percent"] = out["dec_cycles"] // 39322
    return out


def parse_m17_selftest(lines: list[str]) -> dict:
    """`dsp m17 selftest`: the report's length and its frame counts."""
    out = {}
    line = find_line(lines, "dsp selftest ")
    head = next((x for x in lines if re.match(r"dsp selftest -?\d+ flags", x)),
                None)
    if head:
        out["length"] = int(head.split()[2])
    line = find_line(lines, "dsp selftest frames")
    if line:
        out.update(fields(line, "dsp selftest frames"))
    line = find_line(lines, "dsp selftest peaks")
    if line:
        out.update(fields(line.split("(")[0], "dsp selftest"))
    return out


def run_m17selftest_tool(tool: str, log: Path, timeout_s: float = 300) -> dict:
    """
    id5100-dsp's tools/m17selftest.py on a console log of `dsp m17 selftest`:
    whether the C55x build demodulates its recording as the host does, and
    the run's share of real time.
    """
    tool = Path(tool).expanduser()
    r = subprocess.run([sys.executable, str(tool), str(log)], capture_output=True,
                       text=True, timeout=timeout_s, cwd=tool.parent.parent)
    text = r.stdout + r.stderr
    out = {"identical": "CORE IDENTICAL" in text, "returncode": r.returncode,
           "text": text[-3000:]}
    m = re.search(r"run took (\d+) PCM3008 frames \(([\d.]+) ms\) for "
                  r"([\d.]+) ms of signal: (\d+)% of real time", text)
    if m:
        out.update(run_ms=float(m.group(2)), signal_ms=float(m.group(3)),
                   realtime_percent=int(m.group(4)))
    m = re.search(r"input overruns before the run (\d+)", text)
    if m:
        out["overruns_before"] = int(m.group(1))
    m = re.search(r"flags \d+ samples (\d+)", text)
    if m:
        out["samples"] = int(m.group(1))
    return out


def polarity(counters: dict) -> dict:
    """
    The DSP's polarity per band from a snapshot: inverted in use, and found
    inverted by its search, for receivers A (bit 0) and B (bit 1).
    """
    pol = counters.get("pol", {})
    return {f"{b}_{what}": bool(pol.get(key, 0) & (1 << i))
            for i, b in enumerate("AB")
            for what, key in (("inverted", "pol"), ("found_inverted", "found"))}


# Key-up guard ---------------------------------------------------------

def check_keyup(cfg: dict, bench: dict, mode: str, st: dict) -> None:
    """
    Refuse a key-up unless every one of these holds: the bench's antenna
    load is a pad or a dummy load, the mode is one `dv txtest` keys at Low
    (the firmware's DV rule; the radio file's keyable_modes, by default
    M17, P25 and D-STAR), the selected tuner's channel is in one of the
    radio file's transmit ranges, and, where the firmware reports its power
    setting, it is Low. cfg is the radio file's id5100 section.
    """
    load = str(bench.get("rf_load", "")).lower()
    if load not in ("pad", "dummy-load", "dummy_load"):
        raise KeyupRefused(
            f"the bench file's rf_load is {load or 'missing'}: it must say the "
            "radio transmits into a pad or a dummy load (pad, dummy-load)")
    keyable = cfg.get("keyable_modes", KEYABLE_MODES)
    if mode not in keyable:
        raise KeyupRefused(f"mode {mode}: the bench keys only "
                           f"{', '.join(keyable)}, which key at Low")
    hz = st.get("channel_hz")
    ranges = cfg.get("tx_ranges_hz", [])
    if hz is None or not any(lo <= hz <= hi for lo, hi in ranges):
        raise KeyupRefused(f"the selected channel {hz} Hz is outside the "
                           f"radio file's tx_ranges_hz {ranges}")
    level = st.get("tx_level")
    if level is None and cfg.get("require_power_readback", True):
        raise KeyupRefused("the radio doesn't read its TX power back (`st` "
                           "has no txpwr line): firmware this old can't be "
                           "keyed by the bench")
    if level is not None and level.lower() != "low":
        raise KeyupRefused(f"the radio reports TX power {level}, not Low")
    mw = st.get("tx_power_mw")
    if mw is not None and mw >= LOW_BELOW_MW:
        raise KeyupRefused(f"the radio reports TX power {mw} mW, not Low")


# APRS -----------------------------------------------------------------

def parse_aprs_rx(lines: list[str]) -> tuple[str, bytes] | None:
    """
    `aprs rx`: the receiver (A or B) and the last frame it gave, AX.25
    without the FCS; None when nothing was received since power-on.
    """
    for line in lines:
        m = re.match(r"aprs rx ([AB]) ([0-9A-F]+)$", line.strip())
        if m:
            return m[1], bytes.fromhex(m[2])
    return None


def parse_aprs(lines: list[str]) -> dict:
    """`aprs`: the modem's counters and the link to the head."""
    text = " ".join(lines)
    out = {}
    m = re.search(r"aprs avail (\d+) want (\d+) on (\d+) refused (\d+) "
                  r"bands (\d+) dcd (\d+) rx (\d+)/(\d+) drops (\d+) "
                  r"broken (\d+)", text)
    if m:
        out.update(zip(("available", "wanted", "on", "refused", "bands",
                        "dcd", "rx_a", "rx_b", "drops", "broken"),
                       map(int, m.groups())))
    m = re.search(r"aprs tx frames (\d+) naks (\d+) dones (\d+)", text)
    if m:
        out.update(zip(("tx_frames", "tx_naks", "tx_dones"),
                       map(int, m.groups())))
    m = re.search(r"aprs link rx (\d+) lost (\d+) tx (\d+) failed (\d+)",
                  text)
    if m:
        out.update(zip(("link_rx", "link_lost", "link_tx", "link_failed"),
                       map(int, m.groups())))
    return out


def parse_atest(text: str) -> list[str]:
    """The TNC2 lines of the frames Dire Wolf's atest decoded."""
    text = re.sub(r"\x1b\[[0-9;]*[mJ]", "", text)
    return [m[1] for m in re.finditer(r"^\[[\d.]+\] (\S+>.*)$", text, re.M)]


# Kits -----------------------------------------------------------------

def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_kit(kit: Path) -> dict:
    """
    Check every file a kit's SHA256SUMS lists against its hash. Returns
    {file: hash} for the files that match; raises on any that don't, or
    when the kit has no SHA256SUMS.
    """
    kit = Path(kit).expanduser()
    sums = kit / "SHA256SUMS"
    if not sums.exists():
        raise ValueError(f"{kit.name}: no SHA256SUMS")
    good, bad = {}, []
    for line in sums.read_text().splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        want, name = parts[0], parts[1].lstrip("*")
        path = kit / name
        if not path.exists():
            bad.append(f"{name} missing")
            continue
        got = sha256(path)
        if got != want:
            bad.append(f"{name} is {got[:12]}, SHA256SUMS says {want[:12]}")
        else:
            good[name] = got
    if bad:
        raise ValueError(f"{kit.name}: " + "; ".join(bad))
    return good


def _section(text: str, word: str) -> str:
    """A README's section whose heading names word, or ''."""
    out, inside, level = [], False, 0
    for line in text.splitlines():
        m = re.match(r"^(#+)\s+(.*)", line)
        if m:
            if inside and len(m.group(1)) <= level:
                break
            if word.lower() in m.group(2).lower():
                inside, level = True, len(m.group(1))
                continue
        if inside:
            out.append(line)
    return "\n".join(out)


# Words a README uses to say a failure is understood
EXPLAINED = re.compile(r"known|pre-?existing|predates|flaky|same check|"
                       r"open\b|as on |fails the same", re.I)
UNEXPLAINED = re.compile(r"unexplained|not understood|new failure|regression",
                         re.I)


def qemu_gate(readme: str, min_ratio: float = 0.98) -> dict:
    """
    The flash gate for a kit with a main or head image: its README's QEMU
    section reports N/M with N/M at least min_ratio, and names each failure
    as known or pre-existing (a bullet with an explaining word); a failure
    left unexplained blocks the flash.
    """
    section = _section(readme, "QEMU")
    if not section:
        # A list item naming QEMU, with the lines indented under it, or
        # else the lines naming QEMU
        lines = readme.splitlines()
        for i, line in enumerate(lines):
            m = re.match(r"^(\s*)[-*] .*QEMU", line)
            if m:
                indent = len(m.group(1))
                block = [line]
                for nxt in lines[i + 1:]:
                    if nxt.strip() and (len(nxt) - len(nxt.lstrip())) <= indent:
                        break
                    block.append(nxt)
                section = "\n".join(block)
                if re.search(r"\d+\s*/\s*\d+", section):
                    break
        if not re.search(r"\d+\s*/\s*\d+", section or ""):
            section = "\n".join(line for line in lines if "QEMU" in line)
    m = re.search(r"(\d+)\s*/\s*(\d+)", section)
    if not m:
        return {"ok": False, "reason": "the README reports no QEMU result"}
    passed, total = int(m.group(1)), int(m.group(2))
    ratio = passed / total if total else 0.0
    out = {"passed": passed, "total": total, "ratio": round(ratio, 4),
           "section": section.strip()}
    if ratio < min_ratio:
        return {**out, "ok": False,
                "reason": f"QEMU {passed}/{total} is under {min_ratio:.0%}"}
    if passed < total:
        bullets = [b for b in re.split(r"\n\s*[-*] ", "\n" + section)[1:]]
        # Failures named in bullets, each explained, or in prose that
        # explains them ("it predates this round")
        explained = [b for b in bullets if EXPLAINED.search(b)] if bullets \
            else ([section] if EXPLAINED.search(section) else [])
        if not explained or UNEXPLAINED.search(section):
            return {**out, "ok": False,
                    "reason": f"{total - passed} QEMU failure(s) not named as "
                              "known or pre-existing in the README"}
    return {**out, "ok": True, "reason": f"QEMU {passed}/{total}"}


def readme_flash_crc(readme: str) -> str | None:
    """The DSP image's flash CRC a kit's README names, as 8 hex digits."""
    m = re.search(r"flash CRC[- ]?(?:32)?[^0-9A-F]{0,6}([0-9A-F]{8})", readme)
    return m.group(1) if m else None


def readme_selftest_hashes(readme: str) -> dict:
    """The host self-test hashes a DSP kit's README lists, per codec."""
    out = {}
    m = re.search(r"c2\s+(?:frames \d+ )?vec ([0-9A-F]{8}) enc ([0-9A-F]{8}) "
                  r"dec ([0-9A-F]{8})", readme)
    if m:
        out["c2"] = m.groups()
    m = re.search(r"ambe2\s+(?:frames \d+ )?vec ([0-9A-F]{8})(?: fec \d+)? "
                  r"enc ([0-9A-F]{8}) dec ([0-9A-F]{8})", readme)
    if m:
        out["ambe2"] = m.groups()
    m = re.search(r"imbe\s+(?:frames \d+ )?enc ([0-9A-F]{8}) dec ([0-9A-F]{8})",
                  readme)
    if m:
        out["imbe"] = m.groups()
    return out


def dsp_gate(readme: str) -> dict:
    """
    The flash gate for a DSP-only kit: its README names the image's flash
    CRC (checked on the radio after flashing) and lists the host self-test
    hashes (the on-radio self-tests check them).
    """
    crc = readme_flash_crc(readme)
    hashes = readme_selftest_hashes(readme)
    if crc is None:
        return {"ok": False, "reason": "the README names no flash CRC"}
    missing = [c for c in ("c2", "ambe2", "imbe") if c not in hashes]
    if missing:
        return {"ok": False, "flash_crc": crc,
                "reason": f"the README lists no host hashes for "
                          f"{', '.join(missing)}"}
    return {"ok": True, "flash_crc": crc, "hashes": hashes,
            "reason": f"flash CRC {crc}, host hashes listed"}


KIT_PARTS = {
    "main": ("openrtx_id5100_main_tx_app.bin",),
    "head": ("openrtx_id5100_head.bin",),
    "dsp": ("id5100-dsp-image-b.bin",),
}


def kit_parts(kit: Path) -> dict:
    """Which images a kit holds: {part: path}."""
    kit = Path(kit).expanduser()
    return {part: kit / names[0] for part, names in KIT_PARTS.items()
            if (kit / names[0]).exists()}


def flash_command(flasher: dict, part: str, image: Path, port: str) -> list:
    """
    The flasher CLI's command line for one image: flasher is the bench
    file's id5100.flasher section (command, updater).
    """
    cmd = list(flasher["command"]) if isinstance(flasher["command"], list) \
        else str(flasher["command"]).split()
    cmd = [str(Path(c).expanduser()) if str(c).startswith("~") else str(c)
           for c in cmd]
    updater = str(Path(flasher.get("updater", "")).expanduser())
    if part == "main":
        args = ["id5100", "flash-main", str(image), "--enter-loader", "cat",
                "--port", port, "--updater", updater]
    elif part == "head":
        args = ["id5100", "flash-head", str(image), "--via-main",
                "--port", port, "--updater", updater]
    elif part == "dsp":
        args = ["id5100", "flash-dsp", str(image), "--port", port]
    else:
        raise ValueError(f"unknown part {part}")
    return cmd + args + ["--write", "--experimental", "--yes"]


# Simulated radio ------------------------------------------------------

class SimID5100:
    """
    A radio answering the console as the ID-5100 on next-v3 ed96f46be with
    DSP 9b03e31 did on the bench (2026-12-18): its tuners, mode, counters
    and self-tests. Hearing a call vector moves the counters as a clean
    call did.
    """

    def __init__(self):
        self.mode = "fm"
        self.selected = "a"
        self.freq = {"a": 446000000, "b": 446000000}
        self.tx_freq = dict(self.freq)
        self.dmr = 0
        self.dstar = [0, 0, 0, 0, 0]
        self.p25 = [0, 0, 0, 0]
        self.codec_dsp = [0, 0]
        self.route_played = 0
        self.heap_low = 33792
        self.call = "call mode 1 seq 0 flags 00 src 0 dst 0 access 0 '' '' '' " \
                    "'' '' '' modes 3E"
        self.found = 0x01
        self.ts = 2
        self.txpwr = 0

    def hear(self, vector: str, freq_hz: int) -> None:
        """A call vector played on freq_hz: counters move if it's heard."""
        if self.freq[self.selected] != freq_hz:
            return
        if vector.startswith("dmr") and self.mode == "dmr":
            if vector == "dmr_call_bs" and self.ts != 1:
                return
            self.dmr += 504
            self.route_played += 504
            self.call = ("call mode 2 seq 0 flags 02 src 1234567 dst 9 "
                         "access 1 '' '' '' '' '' '' modes 3E")
        elif vector == "dstar_call" and self.mode == "dstar":
            self.dstar[0] += 504
            self.dstar[1] += 504
            self.route_played += 503
            self.call = ("call mode 5 seq 0 flags 00 src 0 dst 0 access 0 "
                         "'N0CALL' 'TEST' 'CQCQCQ' 'DIRECT' 'DIRECT' "
                         "'OPENRTX ID5100 TEST' modes 3E")
        elif vector == "p25_call" and self.mode == "p25":
            self.p25[0] += 1
            self.p25[1] += 1
            self.p25[2] += 486
            self.route_played += 482
            self.call = ("call mode 4 seq 0 flags 02 src 1234567 dst 1234 "
                         "access 659 '' '' '' '' '' '' modes 3E")
        elif vector == "m17_call" and self.mode == "m17":
            self.codec_dsp[0] += 1
            self.call = ("call mode 3 seq 0 flags 00 src 0 dst 0 access 0 "
                         "'N0CALL' '' '' '' '' '' modes 3E")
        self.heap_low = min(self.heap_low, 8040)

    def reply(self, command: str):
        w = command.split()
        if w[0] == "st":
            sel = self.selected
            other = "b" if sel == "a" else "a"
            return [f"active {sel.upper()} dual 1 held "
                    f"{int(self.mode != 'fm')}  selected changed 2 times, "
                    "last at 395 s",
                    f"tuners: ch {self.freq[sel]} vfo {self.freq[sel]} mode 0 "
                    f"S3 | alt ch {self.freq[other]} vfo 146545000 mode 1 S2",
                    f"A {self.freq['a']} sql=closed rssi=-120",
                    f"B {self.freq['b']} sql=closed rssi=-120",
                    f"txpwr {self.txpwr or 50000} "
                    f"{'Low' if 0 < self.txpwr < 12000 else 'High'}", "ok"]
        if w[0] == "mode" and len(w) > 1 and w[1] in MODES:
            self.mode = w[1]
            return ["mode set", "ok"]
        if w[0] == "freq" and len(w) > 1:
            self.freq[self.selected] = int(w[1])
            self.tx_freq[self.selected] = int(w[2] if len(w) > 2 else w[1])
            return ["freq set", "ok"]
        if w[0] == "sel" and len(w) > 1 and w[1] in "ab":
            same = self.selected == w[1]
            self.selected = w[1]
            return ["sel same" if same else "sel ok", "ok"]
        if w[:2] == ["dmr", "tx"]:
            if len(w) > 2 and w[2] in ("on", "off"):
                self.dmr_tx = w[2]
            return [f"dmr tx {getattr(self, 'dmr_tx', 'off')} slot 1 ok"]
        if w[0] == "txpwr" and len(w) > 1:
            self.txpwr = int(w[1], 0)
            return ["txpwr ok", "ok"]
        if w[0] == "ids":
            if len(w) > 2 and w[1] == "ts":
                self.ts = int(w[2])
            return [f"ids dmr 3100001 tg 9 cc 1 ts {self.ts} p25 1234567 1234 "
                    "nac 293 dstar '' 'CQCQCQ' 'DIRECT' 'DIRECT' 'OpenRTX' "
                    "tot 12"]
        if command == "mem":
            return [f"mem heap free 62832 low {self.heap_low} size 95008"]
        if command == "call":
            return [self.call]
        if command == "phy":
            return ["phy want 0 on 0 refused 0 avail 1 band A msgs 894 locks 4 "
                    "gaps 0 drops 0 kind 4 q 28 tx 0 naks 0"]
        if command == "dsp":
            return ["dsp present ready=1 resets=1 status=00 last=00 00 00 00",
                    f"codec dsp starts={self.codec_dsp[0]} "
                    f"fails={self.codec_dsp[1]} err=0",
                    "spk wanted=0 voice=0 playing=0 band=A",
                    "firmware ORTX-DSP proto 0.8 m17=0"]
        if command in ("dsp voc", "dsp voc st"):
            codec = {"dmr": 3, "m17": 4, "dstar": 1, "p25": 2}.get(self.mode, 0)
            overlay = "out" if codec == 4 else "ready"
            d, p = self.dstar, self.p25
            return [f"dsp voc overlay {overlay} src 111 lib 5780F9D2 codec "
                    f"{codec} flags 0 enc 0 dec 0",
                    "codec2 overlay: ok (dsp idle abi 1 crc 7EC97D56)",
                    f"dsp voc route flags 00 starts 4 fails 0 err 0 played "
                    f"{self.route_played} (fails 0) recorded 0",
                    f"dsp voc dstar frames {d[0]} fec {d[1]}/0/0/0 gate "
                    f"{d[0]}/0/0 refused 0",
                    f"dsp voc p25 locks {p[0]}/{p[1]} stops 0/0/0/0/{p[0]} "
                    f"played {p[2]} erased 0",
                    f"dsp voc dmr frames {self.dmr} refused 0 dropped 0 played "
                    f"{self.dmr} routes 4 ready 4 ms queued 0"]
        if command == "dsp m17 st":
            return ["dsp st proto 0.8 mode 0 flags 0B i2s2 47990 Hz linkerr 0 "
                    "ovr 0 udr 0",
                    "dsp st ringdrops 0 rxsdrops 0 txsgaps 0 pol 5",
                    "dsp st flash crc B2190CB9",
                    "dsp st phy A mode 0 heard 0 kind 0 locks 0 auto 0",
                    "dsp st phy B mode 0 heard 0 kind 0 locks 0 auto 0",
                    f"dsp st phy pol {self.found:02X} found {self.found:02X} "
                    "flips 3 drops 0 tx 5",
                    "dsp st fsk state 0 end 0 played 0 table 0 udr 0 rxdrops 0"]
        if command.startswith("dsp m17 pol"):
            return ["m17 pol=5 (rxA 1 rxB 0 tx 1) 0"]
        if command == "dspfw check":
            return ["DSPFW CHECK ORTX 9b03e31 0.8",
                    "codec2 overlay: ok (dsp idle abi 1 crc 7EC97D56)"]
        if command == "dsp voc selftest c2":
            return ["dsp voc selftest2 53",
                    "dsp voc selftest2 codec 4 ran 1 vec 1 (960A228E fec 0) "
                    "tone 1 (301/1000) ref 1 (F5008595 F286C344)",
                    "dsp voc selftest2 cycles enc 720696 (18%) max 791958, dec "
                    "tone 1140971 max 1306034, dec speech 1201921 (30%) max "
                    "1224844"]
        if command == "dsp voc selftest2":
            return ["dsp voc selftest2 53",
                    "dsp voc selftest2 codec 3 ran 1 vec 1 (690B6D67 fec 0) "
                    "tone 1 (650/1000) ref 1 (E64B86B8 1E5A8F41)",
                    "dsp voc selftest2 cycles enc 1644697 (41%) max 1750936, "
                    "dec tone 798110 max 829588, dec speech 760966 (19%) max "
                    "1015404"]
        if command == "dsp voc selftest":
            return ["dsp voc selftest 195",
                    "dsp voc selftest ready 0 null 0 vector 0 (0/1000) loop 0 "
                    "(0/1000) fec 0 cycles enc 0 dec 0",
                    "dsp voc selftest imbe 1 tone 1 (892/1000) hash E23DA007 "
                    "892340D0 cycles enc 1257415 dec 506987 fallback 0",
                    "dsp voc selftest imbe ref C hash E23DA007 892340D0 cycles "
                    "enc 2692257 (kernels must match)"]
        if command == "dsp m17 selftest":
            return ["dsp selftest 240 flags 1",
                    "dsp selftest frames lsf 0 stream 3 none 0 lost 0 acquired "
                    "2 verified 1",
                    "dsp selftest peaks 187 scored 9 locked 3423 (host flags 1: "
                    "stream 3 verified 1 peaks 187)"]
        if w[:2] == ["dv", "txtest"]:
            if self.mode == "dmr":
                return ["dv txtest ERR dmr (no DMR transmit on this radio yet)",
                        "ok"]
            if self.mode not in KEYABLE_MODES:
                return ["dv txtest ERR mode (m17, p25 or dstar)", "ok"]
            ms = int(w[-1]) if len(w) > 2 else 1000
            return [f"dv txtest mode {MODES[self.mode] + 1} {ms} ms keyed 1",
                    f"tx {self.tx_freq[self.selected]} locked after 35 ms",
                    "tx reg6=255 reg7=121", "ok"]
        return ["?"]


class SimID5100Console(SimConsole):
    """The console of a SimID5100."""

    def __init__(self):
        self.radio = SimID5100()
        super().__init__({"": None})
        self.replies = {}

    def _send(self, text: str) -> None:
        self.sent.append(text)
        for line in self.radio.reply(text):
            self._add_line(line)


# Captures and decoders --------------------------------------------------

def _keyed_power(z: np.ndarray, rate: int, threshold_db: float):
    """Power per ms, its floor, and which ms are over floor + threshold."""
    k = max(1, int(rate) // 1000)
    p = (np.abs(z[: len(z) // k * k]).reshape(-1, k) ** 2).mean(axis=1)
    floor = max(float(np.percentile(p, 10)), 1e-6)
    return p, floor, p > floor * 10 ** (threshold_db / 10), k


def keyed_level(path: Path, rate: int = 2400000, shift_hz: int = 200000,
                threshold_db: float = 12.0) -> dict:
    """
    A key-up's carrier in an int8 IQ capture: its median power over the
    keyed span in dBFS (full scale 127), the floor and their difference,
    and how long it was keyed.
    """
    raw = np.fromfile(path, dtype=np.int8).astype(np.float32)
    z = raw[0::2] + 1j * raw[1::2]
    p, floor, on, k = _keyed_power(z, rate, threshold_db)
    carrier = float(np.median(p[on])) if on.any() else float(p.max())
    return {"keyed_s": round(float(on.sum()) * k / rate, 3),
            "carrier_dbfs": round(float(10 * np.log10(carrier / 127 ** 2)), 1),
            "floor_dbfs": round(float(10 * np.log10(floor / 127 ** 2)), 1),
            "snr_db": round(float(10 * np.log10(carrier / floor)), 1)}


def cut_keyed(path: Path, out: Path, threshold_db: float,
              rate: int = 2400000) -> float:
    """
    Write the keyed span of an int8 IQ capture (power over the floor by
    threshold_db) to out; returns its length in seconds. Raises when there
    is none.
    """
    raw = np.fromfile(path, dtype=np.int8)
    z = raw[0::2].astype(np.float32) + 1j * raw[1::2].astype(np.float32)
    p, floor, on, k = _keyed_power(z, rate, threshold_db)
    idx = np.nonzero(on)[0]
    if not len(idx):
        raise AssertionError(f"no carrier {threshold_db:g} dB over the floor "
                             f"in {Path(path).name}")
    a, b = idx[0] * k, (idx[-1] + 1) * k
    raw[2 * a: 2 * b].tofile(out)
    return round((b - a) / rate, 3)


def _kv(text: str) -> dict:
    out = {}
    for k, v in re.findall(r'(\w+)=("[^"]*"|\S+)', text):
        if v.startswith('"'):
            out[k] = v[1:-1]
        elif re.fullmatch(r"-?\d+", v):
            out[k] = int(v)
        else:
            out[k] = v
    return out


def parse_txdecode(text: str) -> dict:
    """txdecode.py's or dmrdecode.py's report: its key=value fields."""
    out = _kv(text)
    for k, v in out.items():
        if isinstance(v, str) and re.fullmatch(r"-?\d+\.\d+", v):
            out[k] = float(v)
    m = re.search(r"keyed ([\d.]+) s", text)
    if m:
        out["keyed_s"] = float(m.group(1))
    return out


def parse_m17_tx_check(text: str) -> dict:
    """m17_tx_check.py's report: carrier, offset, bandwidth, levels, LSF."""
    out = {}
    pats = {
        "carrier_db": r"carrier ([\d.]+) dB over the floor",
        "offset_hz": r"carrier offset ([+-]?\d+) Hz",
        "occupied_bandwidth_hz": r"99% occupied bandwidth (\d+) Hz",
        "outer_hz": r"outer (\d+) Hz, inner",
        "inner_hz": r"inner (\d+) Hz",
        "ratio": r"ratio ([\d.]+) \(M17",
    }
    for k, p in pats.items():
        m = re.search(p, text)
        if m:
            out[k] = float(m.group(1))
    m = re.search(r"LSF source (\S+)", text)
    out["source"] = m.group(1).rstrip(",") if m else None
    out["no_carrier"] = "no carrier" in text
    return out


def tone_share(x: np.ndarray, rate: int, tone_hz: float, start_s: float,
               end_s: float, frame_s: float = 0.02,
               min_dbfs: float = -45.0) -> dict:
    """
    The largest share of a tone (+-50 Hz) in the 100-7000 Hz power of any
    20 ms frame between start_s and end_s, among frames loud enough to
    hear (min_dbfs), and when it was.
    """
    n = int(frame_s * rate)
    a, b = max(0, int(start_s * rate)), min(len(x), int(end_s * rate))
    best, at, frames = 0.0, None, 0
    win = np.hanning(n)
    f = np.fft.rfftfreq(n, 1 / rate)
    band = (f > 100) & (f < 7000)
    near = np.abs(f - tone_hz) < 50
    for i in range(a, b - n + 1, n):
        s = x[i:i + n]
        if 10 * np.log10(np.mean(s ** 2) + 1e-12) < min_dbfs:
            continue
        frames += 1
        sp = np.abs(np.fft.rfft(s * win)) ** 2
        share = float(sp[near].sum() / max(sp[band].sum(), 1e-20))
        if share > best:
            best, at = share, i / rate
    return {"max_share": round(best, 4), "at_s": at, "loud_frames": frames}


def tone_over_band(x: np.ndarray, rate: int, tone_hz: float) -> float:
    """
    How far the tone (+-30 Hz) stands above the average power per bin of
    the rest of 300-3400 Hz, in dB, over the whole recording.
    """
    n = 1 << 14
    if len(x) < n:
        x = np.pad(x, (0, n - len(x)))
    segs = [x[i:i + n] for i in range(0, len(x) - n + 1, n // 2)]
    sp = np.mean([np.abs(np.fft.rfft(s * np.hanning(n))) ** 2 for s in segs],
                 axis=0)
    f = np.fft.rfftfreq(n, 1 / rate)
    near = np.abs(f - tone_hz) < 30
    rest = (f > 300) & (f < 3400) & ~near
    return round(float(10 * np.log10(sp[near].max()
                                      / max(np.mean(sp[rest]), 1e-20))), 1)


def room_dbfs(x: np.ndarray, rate: int, quiet_s: float = 0.5,
              frame_s: float = 0.02) -> float:
    """The room's level: the median 20 ms frame of a recording's start."""
    n = int(frame_s * rate)
    k = max(1, min(len(x) // n, int(quiet_s / frame_s)))
    lv = 10 * np.log10(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1) + 1e-12)
    return float(np.median(lv))


def onset(x: np.ndarray, rate: int, rise_db: float = 15.0,
          frame_s: float = 0.02, quiet_s: float = 0.5) -> float | None:
    """
    When sound starts in a recording: the first 20 ms frame rise_db over
    the room's level (the median of its first quiet_s), in seconds.
    """
    n = int(frame_s * rate)
    frames = len(x) // n
    if frames < 2:
        return None
    lv = 10 * np.log10(np.mean(x[: frames * n].reshape(frames, n) ** 2, axis=1)
                       + 1e-12)
    room = float(np.median(lv[: max(1, int(quiet_s / frame_s))]))
    loud = np.nonzero(lv > room + rise_db)[0]
    return float(loud[0] * frame_s) if len(loud) else None


def cu8_to_cs8(paths, out: Path) -> None:
    """An RTL-SDR's unsigned IQ files as one signed int8 file."""
    with open(out, "wb") as f:
        for p in paths:
            if Path(p).exists():
                x = np.fromfile(p, dtype=np.uint8).astype(np.int16) - 127
                np.clip(x, -127, 127).astype(np.int8).tofile(f)


def parse_ids(line: str) -> dict:
    """`ids`: DMR's ID, talkgroup, colour code and timeslot, P25's IDs."""
    m = re.match(r"ids dmr (\d+) tg (\d+) cc (\d+) ts (\d+) p25 (\d+) (\d+) "
                 r"nac ([0-9A-F]+)", line)
    if not m:
        raise ValueError(f"unexpected ids line: {line}")
    keys = ("dmr", "tg", "cc", "ts", "p25", "p25_tg")
    out = {k: int(v) for k, v in zip(keys, m.groups()[:6])}
    out["nac"] = m.group(7)
    return out


def rise_over_room(x: np.ndarray, rate: int, quiet_s: float = 0.5,
                   frame_s: float = 0.25) -> dict:
    """
    How far a recording rises over the room: the room is its first quiet_s
    (before the call), the call its loudest tenth of 250 ms frames.
    """
    room = room_dbfs(x, rate, quiet_s)
    n = int(frame_s * rate)
    k = len(x) // n
    lv = 10 * np.log10(np.mean(x[: k * n].reshape(k, n) ** 2, axis=1) + 1e-12)
    loud = float(np.percentile(lv, 90)) if k else room
    return {"room_dbfs": round(room, 1), "call_dbfs": round(loud, 1),
            "rise_db": round(loud - room, 1)}


def parse_apc_level(lines: list[str]) -> str | None:
    """
    The power level `txd` says the last key-up used ("tx apc level 2
    (Low)"), in firmware that reports it; None otherwise.
    """
    for line in lines:
        m = re.match(r"tx apc level (\d+)(?: \((\w+)\))?", line)
        if m:
            return m.group(2) or {"0": "High", "1": "Mid", "2": "Low"}.get(
                m.group(1), m.group(1))
    return None


def band_levels(x: np.ndarray, rate: int, lo_hz: float = 300.0,
                hi_hz: float = 3000.0, frame_s: float = 0.1,
                quiet_s: float = 0.5) -> dict:
    """
    A recording's level in the voice band: the room (the median 100 ms frame
    of its first quiet_s) and the sound (the 90th percentile frame), dBFS.
    """
    from scipy.signal import butter, sosfilt
    y = sosfilt(butter(4, [lo_hz, hi_hz], btype="band", fs=rate,
                       output="sos"), x)
    n = int(frame_s * rate)
    k = len(y) // n
    if k < 2:
        return {"room_dbfs": None, "peak_dbfs": None}
    lv = 10 * np.log10(np.mean(y[: k * n].reshape(k, n) ** 2, axis=1) + 1e-12)
    q = max(1, int(quiet_s / frame_s))
    return {"room_dbfs": round(float(np.median(lv[:q])), 1),
            "peak_dbfs": round(float(np.percentile(lv, 90)), 1)}


def volume_tracking(points: list) -> dict:
    """
    How the speaker's level follows the volume code from (code, level dBFS)
    pairs: the code spread, and the level at the loudest setting (lowest
    code: it is an attenuation) over the quietest.
    """
    pts = sorted((int(c), float(v)) for c, v in points
                 if c is not None and v is not None)
    if len(pts) < 2:
        return {"spread_codes": 0, "rise_db": None}
    (c_lo, v_lo), (c_hi, v_hi) = pts[0], pts[-1]
    return {"spread_codes": c_hi - c_lo, "rise_db": round(v_lo - v_hi, 1),
            "points": pts}
