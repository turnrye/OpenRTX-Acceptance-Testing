# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
Keywords for a radio the bench drives through its console (the bench
file's `control:` section), and for the ID-5100's own checks: its DSP
self-tests, calls received from recorded call vectors, transmissions keyed
from the console and decoded, the laptop microphone by the speaker, and
flashing a kit. OpenRTXAcceptance takes them in; they use its bench,
records and transmitter.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
from robot.api import logger
from robot.api.deco import keyword
from robot.libraries.BuiltIn import BuiltIn
from scipy.io import wavfile

from oat import aprs, id5100
from oat.console import ConsoleTimeout, make_console
from oat.signals import fm_tone

# The call vectors' layout (~/workspace/id5100-kits/callvectors/README.md):
# int8 IQ at 2.4 MS/s with the channel 200 kHz above the HackRF's centre
VECTOR_RATE = 2400000
# Channels from here up take the radio file's id5100.tx_uhf limits
UHF_FROM_HZ = 300_000_000
VECTOR_SHIFT_HZ = 200000
# This repository's ID-5100 scripts (txdecode.py, pagate.py, build-callgen.sh)
SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "id5100"
# How long a vector may take to play: the longest is 13.4 s
VECTOR_TIMEOUT_S = 40.0
# The capture of a key-up: 6 s at 2.4 MS/s, started this long before it
TX_CAPTURE_S = 6.0
TX_LEAD_S = 1.5


def _expand(path) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(path))))


class ControlKeywords:
    """Keywords for a radio driven through its console."""

    control = None

    # Bench --------------------------------------------------------------

    def _open_control(self):
        """Open the bench's control console, logging to console.log."""
        self.control = make_console(self.bench.get("control"),
                                    self.run_dir / "console.log")
        self.keyups = []
        if self.control is not None:
            BuiltIn().set_suite_metadata(
                "Control", self.bench["control"]["type"], top=True)
            margin = self.bench.get("safety_margin_db")
            if margin is not None:
                BuiltIn().set_suite_metadata(
                    "Safety margin", f"{float(margin):g} dB below the "
                    "receiver's maximum input", top=True)

    def _close_control(self):
        if self.control is not None:
            self.control.close()

    def _need_control(self):
        if self.control is None:
            BuiltIn().skip("The bench drives no radio: add a control "
                           "section, or run with --exclude needs:control")
        return self.control

    def _cfg(self) -> dict:
        return self.radio.get("id5100", {})

    def _tool(self, name: str, required: bool = True):
        path = (self.bench.get("id5100") or {}).get(name)
        if path is None:
            if required:
                BuiltIn().skip(f"The bench file names no id5100.{name}")
            return None
        return _expand(path)

    def _sim(self) -> bool:
        return isinstance(self.control, id5100.SimID5100Console)

    @keyword
    def bench_drives_the_radio(self) -> bool:
        """Whether the bench sets the radio up through its console."""
        return self.control is not None

    # The console --------------------------------------------------------

    @keyword
    def radio_console(self, command: str, timeout_s=None, end=None) -> list:
        """
        Send a console command and return its lines. Fails when it doesn't
        end in time or the radio answers "?". Each exchange is in the log
        and in the run's console.log.
        """
        c = self._need_control()
        try:
            lines = c.command(command, timeout_s=timeout_s, end=end)
        except ConsoleTimeout as e:
            logger.info("\n".join(e.lines))
            raise AssertionError(str(e)) from None
        logger.info(f">>> {command}\n" + "\n".join(lines))
        return lines

    @keyword
    def set_up_radio(self, mode: str, frequency_hz=None, tx_hz=None,
                     tuner: str = "a", settle_s: float = 1.5) -> dict:
        """
        Select a tuner (a or b), tune it (frequency_hz, and tx_hz for a
        repeater split) and set its mode, as the head would, then check the
        radio reports it. Without frequency_hz, the current band's.
        Returns `st` parsed.
        """
        if mode not in id5100.MODES:
            raise ValueError(f"mode {mode}: one of {', '.join(id5100.MODES)}")
        hz = int(float(frequency_hz)) if frequency_hz not in (None, "", "None") \
            else int(self._frequency())
        try:
            self.radio_console(f"sel {tuner}")
        except ValueError:
            # Firmware before `sel` (next-v3 dbe0c197f): only the tuner
            # that's already selected can be set up; tuner B is left on
            # the channel it has, which must be this one
            st = id5100.parse_st(self.radio_console("st"))
            if st.get("active", "").lower() == tuner:
                pass
            elif st.get("alt_channel_hz") == hz:
                logger.warn(f"No `sel` in this firmware: tuner {tuner} left "
                            f"as it is, on {hz} Hz; its mode not set")
                self._record("radio-setup", mode=None, frequency_hz=hz,
                             tuner=tuner, note="no sel: left as it was")
                return st
            else:
                raise AssertionError(
                    f"no `sel` in this firmware to select tuner {tuner}, "
                    f"and it isn't on {hz} Hz") from None
        tx = f" {int(float(tx_hz))}" if tx_hz not in (None, "", "None") else ""
        self.radio_console(f"freq {hz}{tx}")
        self.radio_console(f"mode {mode}")
        time.sleep(float(settle_s))
        st = id5100.parse_st(self.radio_console("st"))
        if st.get("channel_hz") != hz:
            raise AssertionError(f"tuned {hz} Hz, the radio reports "
                                 f"{st.get('channel_hz')} Hz")
        self.radio_mode = mode
        # Where a key-up goes: the split's, else the channel's
        self.radio_tx_hz = int(float(tx_hz)) if tx else hz
        self._record("radio-setup", mode=mode, frequency_hz=hz,
                     tx_hz=int(float(tx_hz)) if tx else hz, tuner=tuner)
        return st

    @keyword("Set Radio IDs")
    def set_radio_ids(self, *settings: str):
        """
        Set the digital modes' identities, each as the console's ids takes
        it: "dmr 3100001 9", "ts 1", "cc 1", "p25 1234567 1234".
        """
        for s in settings:
            lines = self.radio_console(f"ids {s}")
            if any("ERR" in x for x in lines):
                raise AssertionError(f"ids {s}: " + " ".join(lines))

    @keyword
    def radio_counters(self) -> dict:
        """A snapshot of the counters receive tests compare."""
        return id5100.parse_counters(self.radio_console("dsp voc"),
                                     self.radio_console("dsp m17 st"),
                                     self.radio_console("dsp"),
                                     self.radio_console("call"),
                                     self.radio_console("phy"))

    @keyword
    def reboot_radio(self, timeout_s: float = 30.0) -> bool:
        """
        Restart the main and the DSP as at power-on (the console's `reboot`,
        in firmware that has it), then wait for the console and the DSP to
        answer. Returns False, changing nothing, where the console doesn't
        know the command.
        """
        c = self._need_control()
        if self._sim():
            self.control.radio.dmr = 0
            return True
        lines = c.command("reboot", timeout_s=5, check=False,
                          end=r"^\?$|OpenRTX radio")
        if lines and lines[-1] == "?":
            return False
        deadline = time.monotonic() + float(timeout_s)
        while time.monotonic() < deadline:
            time.sleep(1.0)
            try:
                fw = id5100.parse_dspfw_check(c.command("dspfw check"))
            except Exception:
                continue
            if fw.get("firmware") == "ORTX":
                self._record("reboot", dsp=fw.get("version"))
                return True
        raise AssertionError(f"the radio didn't come back within "
                             f"{timeout_s:g} s of reboot")

    @keyword("Radio IDs")
    def radio_ids(self) -> dict:
        """`ids`: the digital modes' identities, as name/value pairs."""
        line = self.radio_console("ids")[-1]
        return id5100.parse_ids(line)

    # Self-tests and guards ---------------------------------------------

    @keyword("DSP PHY Self-Tests Should Match Host")
    def dsp_phy_self_tests_should_match_host(self, flags: str,
                                             host: str = "") -> dict:
        """
        Run the DSP's PHY self-tests (`dsp m17 selftest <flag>` for each of
        flags, comma separated, such as 0x85,0x89) and compare each core with
        the host's through physelftest.py (the bench's id5100.physelftest),
        against host, the host's reports (a DSP kit's
        phy-selftest-host.txt). Every core must be identical.
        """
        lines = []
        for flag in [f.strip() for f in flags.split(",") if f.strip()]:
            lines += self.radio_console(f"dsp m17 selftest {flag}",
                                        timeout_s=60)
        log = self.run_dir / "phy-selftest.log"
        log.write_text("\n".join(lines) + "\n")
        if self._sim():
            BuiltIn().skip("No simulated PHY self-test")
        tool = self._tool("physelftest")
        cmd = [sys.executable, str(tool), str(log)]
        if host:
            cmd += ["--host", str(_expand(host))]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                           cwd=tool.parent.parent)
        text = r.stdout + r.stderr
        logger.info(text)
        same = text.count("CORE IDENTICAL")
        differ = text.count("CORE DIFFERS")
        runs = len([f for f in flags.split(",") if f.strip()])
        result = {"flags": flags, "identical": same, "differ": differ,
                  "runs": runs, "returncode": r.returncode,
                  "report": text[-4000:]}
        self._record("selftest", codec="phy", result=result,
                     ok=same == runs and differ == 0)
        if same != runs or differ:
            raise AssertionError(f"PHY self-tests: {same} of {runs} cores "
                                 f"identical, {differ} differ")
        return result


    @keyword("DSP Vocoder Self-Test Should Match")
    def dsp_vocoder_self_test_should_match(self, codec: str) -> dict:
        """
        Run a vocoder's self-test on the DSP and check its hashes against the
        radio file's (the host's, bit for bit): c2 (Codec 2), ambe2 (AMBE+2)
        or imbe. Records the cycles per 20 ms frame as metrics.
        """
        want = self._cfg()["selftest"][codec]
        if codec == "imbe":
            r = id5100.parse_imbe_selftest(
                self.radio_console("dsp voc selftest"))
            checks = {"ran": 1, "tone": 1, "fallback": 0,
                      "enc_hash": want["enc"], "dec_hash": want["dec"]}
        else:
            command = "dsp voc selftest c2" if codec == "c2" \
                else "dsp voc selftest2"
            r = id5100.parse_vocoder_selftest2(self.radio_console(command))
            checks = {"codec": want["codec"], "ran": 1, "vec": 1, "ref": 1,
                      "vec_hash": want["vec"], "enc_hash": want["enc"],
                      "dec_hash": want["dec"]}
        bad = {k: (r.get(k), v) for k, v in checks.items() if r.get(k) != v}
        self._record("selftest", codec=codec, result=r, expected=checks,
                     ok=not bad)
        for k in ("enc_cycles", "dec_cycles", "dec_speech_cycles",
                  "enc_percent", "dec_percent"):
            if k in r:
                self.record_value(f"{codec} {k.replace('_', ' ')}", r[k],
                                  "%" if k.endswith("percent") else "cycles")
        if bad:
            raise AssertionError(f"{codec} self-test: " + ", ".join(
                f"{k} {got} (want {w})" for k, (got, w) in bad.items()))
        return r

    @keyword("DSP M17 Self-Test Should Match Host")
    def dsp_m17_self_test_should_match_host(self, flags: str = "") -> dict:
        """
        Run the DSP's M17 self-test and compare its report with the host's
        through id5100-dsp's tools/m17selftest.py (the bench file's
        id5100.m17selftest), which must say CORE IDENTICAL. Records the run's
        share of real time and the report's frame counts.
        """
        command = f"dsp m17 selftest {flags}".strip()
        lines = self.radio_console(command)
        r = id5100.parse_m17_selftest(lines)
        log = self.run_dir / "m17-selftest.log"
        log.write_text("\n".join(lines) + "\n")
        if self._sim():
            tool = {"identical": True, "realtime_percent": 19,
                    "run_ms": 32.7, "samples": 4096}
        else:
            tool = id5100.run_m17selftest_tool(self._tool("m17selftest"), log)
            logger.info(tool.get("text", ""))
        r.update({k: v for k, v in tool.items() if k != "text"})
        self._record("selftest", codec="m17-phy", result=r,
                     ok=bool(tool["identical"]))
        for k, unit in (("realtime_percent", "%"), ("run_ms", "ms")):
            if k in r:
                self.record_value(f"m17 phy {k.replace('_', ' ')}", r[k], unit)
        if r.get("length", 0) <= 0:
            raise AssertionError(f"the DSP's self-test failed: {lines[:1]}")
        if not tool["identical"]:
            raise AssertionError("m17selftest.py: not CORE IDENTICAL\n"
                                 + tool.get("text", "")[-800:])
        return r

    @keyword("DSP Codec 2 Overlay Should Be OK")
    def dsp_codec2_overlay_should_be_ok(self) -> dict:
        """`dspfw check`: our DSP firmware answers, its Codec 2 overlay ok."""
        r = id5100.parse_dspfw_check(self.radio_console("dspfw check"))
        self._record("dspfw", **r)
        BuiltIn().set_suite_metadata("DSP firmware", f"{r.get('firmware')} "
                                     f"{r.get('version')} {r.get('proto')}",
                                     top=True)
        if r.get("firmware") != "ORTX":
            raise AssertionError(f"the DSP runs {r.get('firmware')}, not ours")
        if r.get("codec2") != "ok":
            raise AssertionError(f"codec2 overlay: {r.get('codec2')}")
        return r

    @keyword("DSP Flash CRC Should Be")
    def dsp_flash_crc_should_be(self, crc: str = "", kit: str = ""):
        """
        The DSP's own CRC of its Image B area (`dsp m17 st`) is crc, or the
        flash CRC a DSP kit's README names. Skips without either.
        """
        if not crc and kit:
            readme = _expand(kit) / "README.md"
            crc = id5100.readme_flash_crc(readme.read_text()) or ""
        if not crc:
            BuiltIn().skip("No flash CRC to check: pass DSP_FLASH_CRC or "
                           "DSP_KIT")
        got = self.radio_counters().get("flash_crc")
        self._record("limit", field="dsp_flash_crc", value=got,
                     expected=crc.upper(), ok=got == crc.upper())
        if got != crc.upper():
            raise AssertionError(f"DSP flash CRC {got}, the kit's {crc}")

    @keyword("Heap Low-Water Mark Should Be At Least")
    def heap_low_water_mark_should_be_at_least(self, minimum=None) -> dict:
        """`mem`: the heap's least free since boot, against the radio file."""
        minimum = int(minimum if minimum not in (None, "") else
                      self._cfg()["min_heap_low_bytes"])
        m = id5100.parse_mem(self.radio_console("mem"))
        self._record("limit", field="heap_low_bytes", value=m["low"],
                     minimum=minimum, ok=m["low"] >= minimum)
        self.record_value("heap free", m["free"], "B")
        self.record_value("heap low-water mark", m["low"], "B")
        if m["low"] < minimum:
            raise AssertionError(f"heap low-water mark {m['low']} B, under "
                                 f"{minimum} B")
        return m

    # Receive ------------------------------------------------------------

    def _vector_path(self, name: str) -> Path:
        if name == "m17_call":
            return self._m17_vector()
        return self._tool("callvectors") / f"{name}.iq"

    def _m17_vector(self) -> Path:
        """
        The M17 call: the kit's m17_hackrf_iq.py on its 10 s speech, made
        once into the bench's cache folder (it's large, and never
        published).
        """
        cache = _expand((self.bench.get("id5100") or {}).get(
            "cache", "~/.cache/oat-id5100"))
        cache.mkdir(parents=True, exist_ok=True)
        out = cache / "m17_call.iq"
        if out.exists() and out.stat().st_size:
            return out
        tool = self._tool("m17_iq")
        speech = self._tool("m17_speech")
        r = subprocess.run(
            [sys.executable, str(tool), "--src", "N0CALL", "--wav", str(speech),
             "--seconds", "10", "--repeat", "1", "--freq", "446000000",
             "--out", str(out)], capture_output=True, text=True, timeout=600)
        logger.info(r.stdout[-1500:] + r.stderr[-800:])
        if r.returncode != 0 or not out.exists():
            raise RuntimeError(f"m17_hackrf_iq.py failed: {r.stderr[-400:]}")
        return out

    def _play_vector(self, name: str, hz: int, watch=None) -> float:
        """Play a call vector once on hz; returns its duration."""
        if self._sim():
            self.control.radio.hear(name, hz)
            return 0.0
        path = self._vector_path(name)
        if not path.exists():
            raise FileNotFoundError(path)
        start = time.monotonic()
        self.transmitter.start(path, hz - VECTOR_SHIFT_HZ, VECTOR_RATE,
                               repeat=False)
        try:
            while not self.transmitter.wait(0.5):
                if watch is not None:
                    watch()
                if time.monotonic() - start > VECTOR_TIMEOUT_S:
                    raise RuntimeError(f"{name} still playing after "
                                       f"{VECTOR_TIMEOUT_S:g} s")
        finally:
            self.transmitter.stop()
        return time.monotonic() - start

    @keyword
    def receive_call_vector(self, name: str, frequency_hz=None,
                            settle_s: float = 1.5, hold_volume=None) -> dict:
        """
        Play one recorded call (dmr_call, dmr_call_bs, p25_call, dstar_call,
        or m17_call) into the radio with the bench's transmitter on
        frequency_hz (the current band's without it), and return the
        counters' change over it (delta), the counters after (after), the
        call the radio reports, and, for M17, the vocoder codecs seen
        mid-call and the speaker's state. With hold_volume, band A's volume
        is set with `vol a <hold_volume>` at every mid-call poll (the
        console's scale, not the attenuation code `dsp` reports). Records it
        all.
        """
        self._need_control()
        hz = int(float(frequency_hz)) if frequency_hz not in (None, "", "None") \
            else int(self._frequency())
        before = self.radio_counters()
        codecs, overlays, speaker = set(), set(), []

        def watch():
            if name != "m17_call":
                return
            try:
                if hold_volume not in (None, "", "None"):
                    self.control.command(f"vol a {int(hold_volume)}",
                                         check=False)
                voc = self.control.command("dsp voc", check=False)
                dsp = self.control.command("dsp", check=False)
                m17 = self.control.command("dsp m17", check=False,
                                           end=r"^m17 rtx call ")
                st = self.control.command("dsp m17 st", check=False)
            except Exception:
                return
            c = id5100.parse_counters(voc, st, dsp, [], [])
            if "codec" in c:
                codecs.add(c["codec"])
                overlays.add(c.get("overlay"))
            # The speaker mid-call: wanted, playing, and the AF switches
            speaker.append({
                "spk": c.get("spk"), "af": c.get("af"),
                "route": c.get("route"), "codec": c.get("codec"),
                "voc_now": next((x for x in voc
                                 if x.startswith("dsp voc now")), None),
                "m17": [x for x in m17 if x.startswith("m17 ")],
                "dsp_spk": c.get("dsp_spk"), "dsp_dac": c.get("dsp_dac")})

        seconds = self._play_vector(name, hz, watch)
        if self._sim() and name == "m17_call":
            codecs.add(4)
            overlays.add("out")
        time.sleep(float(settle_s))
        after = self.radio_counters()
        result = {"vector": name, "frequency_hz": hz,
                  "seconds": round(seconds, 2),
                  "delta": id5100.delta(before, after), "after": after,
                  "call": after.get("call", {}),
                  "codecs_seen": sorted(codecs),
                  "speaker_seen": speaker,
                  "overlays_seen": sorted(o for o in overlays if o)}
        self._record("rx-call", **result)
        logger.info(json.dumps({k: result[k] for k in ("delta", "call",
                                                       "codecs_seen")},
                               indent=1))
        return result

    @keyword
    def call_should_have_been_received(self, result: dict, mode: str):
        """
        Check a received call against the radio file's expectations for its
        mode (id5100.rx.<mode>), and that the DSP's input never overran or
        underran and its link receive ring dropped nothing over the call.
        Records each check.
        """
        want = self._cfg()["rx"][mode]
        d, after, call = result["delta"], result["after"], result["call"]
        checks = []

        def check(name, value, ok, expected):
            checks.append((name, value, ok, expected))

        if mode == "dmr":
            check("dmr frames", d.get("dmr", {}).get("frames"),
                  d.get("dmr", {}).get("frames") == want["frames"],
                  want["frames"])
            check("dmr dropped", d.get("dmr", {}).get("dropped"),
                  d.get("dmr", {}).get("dropped") == 0, 0)
        elif mode == "dstar":
            ds = d.get("dstar", {})
            fec = ds.get("fec", [None])
            check("dstar frames", ds.get("frames"),
                  ds.get("frames") == want["frames"], want["frames"])
            check("dstar frames FEC clean", fec[0], fec[0] == want["frames"],
                  want["frames"])
        elif mode == "p25":
            p = d.get("p25", {})
            check("p25 locks", p.get("locks"), (p.get("locks") or 0) >= 1,
                  ">= 1")
            check("p25 played", p.get("played"),
                  (p.get("played") or 0) >= want["min_played"],
                  f">= {want['min_played']}")
            check("p25 erased", p.get("erased"), p.get("erased") == 0, 0)
        elif mode == "m17":
            cd = d.get("codec_dsp", {})
            check("codec dsp starts", cd.get("starts"),
                  (cd.get("starts") or 0) >= 1, ">= 1")
            check("codec dsp fails", cd.get("fails"), cd.get("fails") == 0, 0)
            check("codec on the DSP", result.get("codecs_seen"),
                  want["codec"] in result.get("codecs_seen", []),
                  want["codec"])
        for k, v in (want.get("call") or {}).items():
            check(f"call {k}", call.get(k), call.get(k) == v, v)
        st = d.get("dsp_st", {})
        for k in ("ovr", "udr"):
            check(f"dsp {k}", st.get(k), st.get(k) == 0, 0)
        link = d.get("link", {})
        if "ringdrops" in link:
            check("dsp ringdrops", link["ringdrops"], link["ringdrops"] == 0,
                  0)
        failed = []
        for name, value, ok, expected in checks:
            self._record("limit", field=name, value=value, expected=expected,
                         ok=bool(ok), mode=mode)
            if not ok:
                failed.append(f"{name} {value} (want {expected})")
        if failed:
            raise AssertionError(f"{mode} call: " + "; ".join(failed))

    @keyword
    def record_polarity(self, label: str) -> dict:
        """
        Record the DSP's polarity per receiver now (after a call), as data:
        in use and found inverted, for A and B.
        """
        c = self.radio_counters()
        p = id5100.polarity(c)
        self._record("polarity", label=label, **p, raw=c.get("pol"))
        logger.info(f"{label}: {p}")
        return p

    def _dmr_tx_state(self) -> str | None:
        """`dmr tx`'s state, on or off, or None where the firmware lacks it."""
        lines = self.control.command("dmr tx", timeout_s=3, check=False,
                                     end=r"^ok$|^\?$|^dmr tx (on|off)")
        for line in lines:
            m = re.match(r"dmr tx (on|off)\b", line)
            if m:
                return m.group(1)
        return None

    @keyword("Turn DMR Transmit Off")
    def turn_dmr_transmit_off(self) -> str | None:
        """
        Where the firmware has A's `dmr tx` switch (an OpenRTX setting, kept
        in the EEPROM, off without a record): read it; if it is on, and the
        radio file's dmr_tx_switch_writable allows writing it, set it off,
        reboot the radio and read it back, so the setting persisted;
        otherwise fail, asking for a main without DMR transmit. Returns the state, or None where there is no switch (the
        firmware must then refuse DMR transmit by itself).
        """
        self._need_control()
        state = self._dmr_tx_state()
        if state is None:
            return None
        if state == "off":
            # Off already: confirm it holds across a restart
            if self.reboot_radio():
                state = self._dmr_tx_state()
            self._record("dmr-tx-switch", state=state, written=False,
                         after_reboot=True)
            if state != "off":
                raise AssertionError(f"`dmr tx` reads {state} after a reboot")
            return state
        if not self._cfg().get("dmr_tx_switch_writable", False):
            # Writing it is held until its EEPROM record is confirmed clear
            # of Icom's calibration (the radio file's dmr_tx_switch_writable)
            self._record("dmr-tx-switch", state=state, written=False)
            raise AssertionError(
                "`dmr tx` is on, and the suite may not write it yet: flash a "
                "main without DMR transmit (next-v3 ed96f46be) before the "
                "radio leaves the bench")
        self.control.command("dmr tx off", timeout_s=3, check=False,
                             end=r"^ok$|^\?$|^dmr tx")
        if self.reboot_radio():
            state = self._dmr_tx_state()
        self._record("dmr-tx-switch", state=state, written=True,
                     after_reboot=True)
        if state != "off":
            raise AssertionError(f"`dmr tx` reads {state} after setting it "
                                 "off and rebooting: it didn't persist")
        return state

    @keyword("DMR Transmit Should Be Refused")
    def dmr_transmit_should_be_refused(self) -> list:
        """
        The firmware on the radio refuses DMR transmit: in mode dmr, after
        the same checks as a key-up (rf_load, the channel's range, txpwr
        Low), `dv txtest` must answer ERR. Run before the radio leaves the
        bench while DMR transmit hasn't passed there: a radio that keys DMR
        with its PA on through the other slot jams a repeater.
        """
        self._need_control()
        cfg = {**self._cfg(), "keyable_modes": ["dmr"]}
        self._record("dmr-tx-switch", state=self._dmr_tx_state())
        self.radio_console(f"txpwr {int(cfg['low_power_mw'])}")
        st = id5100.parse_st(self.radio_console("st"))
        id5100.check_keyup(cfg, self.bench, "dmr", st)
        lines = self.control.command("dv txtest 500", timeout_s=8,
                                     check=False)
        refused = any("ERR" in x for x in lines)
        self._record("limit", field="dmr_tx_refused", value=refused,
                     expected=True, ok=refused, console=lines)
        if not refused:
            raise AssertionError("DMR transmit wasn't refused: "
                                 + " | ".join(lines))
        return lines

    # Transmit -----------------------------------------------------------

    @keyword("Radio Should Be Ready To Key Up At Low Power")
    def radio_should_be_ready_to_key_up_at_low_power(self, mode: str) -> dict:
        """
        The checks before every key-up, which refuse it unless all hold: the
        bench's rf_load is a pad or a dummy load, the mode keys at Low (M17,
        P25 or D-STAR through dv txtest), the channel is in the radio file's
        transmit ranges, the power setting is Low (set with txpwr and
        acknowledged, and, where `st` reports it, read back Low), and the
        bench's receiver is safe at Low through the calibrated path.
        """
        cfg = self._cfg()
        lines = self.radio_console(f"txpwr {int(cfg['low_power_mw'])}")
        if "txpwr ok" not in lines:
            raise id5100.KeyupRefused("the radio didn't acknowledge txpwr")
        st = id5100.parse_st(self.radio_console("st"))
        id5100.check_keyup(cfg, self.bench, mode, st)
        check = {"mode": mode, "channel_hz": st.get("channel_hz"),
                 "rf_load": self.bench.get("rf_load"),
                 "txpwr_mw": int(cfg["low_power_mw"]),
                 "power_readback": st.get("tx_level", "not reported")}
        self._record("keyup-check", **check)
        if "tx_level" not in st:
            logger.warn("The firmware doesn't report its TX power in st: "
                        "Low rests on txpwr's acknowledgement and the "
                        "firmware's DV rule (digital key-ups at Low)")
        return check

    def _offair(self):
        """The bench's off-air RTL-SDR (offair section), made on first use."""
        cfg = self.bench.get("offair")
        if not cfg:
            BuiltIn().skip("The bench has no off-air receiver: run with "
                           "--exclude needs:rtlsdr-offair")
        if getattr(self, "_offair_rx", None) is None:
            from oat.sdr.rtlsdr import RtlSdrReceiver
            self._offair_rx = RtlSdrReceiver(cfg.get("gain_db", 0.9),
                                             cfg.get("device", 0),
                                             cfg.get("sync", False))
        return self._offair_rx, cfg

    @keyword("Capture Radio DV Transmission")
    def capture_radio_dv_transmission(self, mode: str, ms: int = 3000,
                                      receiver: str = "bench") -> dict:
        """
        Key the radio in its digital mode for ms (dv txtest, at most 3 s)
        after the Low power checks, capturing it from TX_LEAD_S before with
        the bench's receiver, or with receiver=offair the off-air RTL-SDR
        (uncalibrated: decoding and relative levels only), then decode it
        (P25 and D-STAR with txdecode.py, DMR with dmrdecode.py, M17 with
        m17_tx_check.py and oat's own decoder). Returns the console's report and the decode.
        """
        self._need_control()
        if self._sim():
            BuiltIn().skip("No simulated transmission to decode")
        if receiver == "offair":
            rx_dev, rx = self._offair()
        else:
            rx_dev, rx = self.receiver, self.bench["receiver"]
        check = self.radio_should_be_ready_to_key_up_at_low_power(mode)
        hz = int(check["channel_hz"])
        split = getattr(self, "radio_tx_hz", hz) != hz
        if split:
            hz = self.radio_tx_hz
            id5100.check_keyup(self._cfg(), self.bench, mode,
                               {"channel_hz": hz, "tx_level": "Low"})
        n = len(self.keyups) + 1
        raw = self.run_dir / (f"tx{n}-{mode}-{receiver}"
                              + (".cu8" if receiver == "offair" else ".cs8"))
        rx_dev.start(hz - VECTOR_SHIFT_HZ, rx["rate"], raw)
        if receiver != "offair":
            self._open_capture = True
        try:
            time.sleep(TX_LEAD_S)
            report = self.radio_console(f"dv txtest {int(ms)}", timeout_s=20)
            time.sleep(max(0.0, TX_CAPTURE_S - TX_LEAD_S - int(ms) / 1000))
        finally:
            capture = rx_dev.stop()
            self._open_capture = None
        path = raw
        if receiver == "offair":
            # The tools read int8 IQ: the RTL-SDR's unsigned samples, centred
            path = raw.with_suffix(".cs8")
            id5100.cu8_to_cs8(capture.paths, path)
        self.keyups.append(path)
        keyed = next((x for x in report if x.startswith("dv txtest mode")),
                     None)
        if keyed is None or not keyed.endswith("keyed 1"):
            raise AssertionError("the radio didn't key: " + " | ".join(report))
        apc = id5100.parse_apc_level(report)
        if apc is not None and apc.lower() != "low":
            raise AssertionError(f"the key-up ran at {apc}, not Low "
                                 "(txd's apc level): stop and check the bench")
        level = id5100.keyed_level(path)
        result = {"mode": mode, "receiver": receiver, "channel_hz": hz,
                  "split": split, "console": report, "capture": path.name, "apc_level": apc, **level}
        if mode == "m17":
            result["decode"] = self._decode_m17(path)
        elif mode == "dmr":
            result["decode"] = self._decode_dmr(path)
        else:
            result["decode"] = self._decode_txdecode(path, mode)
        self._record("tx-dv", **result)
        logger.info(json.dumps(result, indent=1, default=str))
        self.record_value(f"{mode} TX carrier over floor",
                          level["snr_db"], "dB")
        self.record_value(f"{mode} TX carrier level", level["carrier_dbfs"],
                          "dBFS")
        limit = self.bench.get("low_power_max_dbfs")
        if receiver != "offair" and limit is not None \
                and level["carrier_dbfs"] > float(limit):
            raise AssertionError(
                f"the capture reads {level['carrier_dbfs']:.1f} dBFS, above "
                f"the bench's Low level {limit} dBFS: not Low power?")
        del capture
        return result

    def _decode_dmr(self, path: Path) -> dict:
        """scripts/id5100/dmrdecode.py: the call and the PA's burst times."""
        r = subprocess.run([sys.executable, str(SCRIPTS / "dmrdecode.py"),
                            str(path)], capture_output=True, text=True,
                           timeout=600)
        logger.info(r.stdout + r.stderr)
        return id5100.parse_txdecode(r.stdout)

    def _decode_txdecode(self, path: Path, mode: str) -> dict:
        """
        scripts/id5100/txdecode.py (or the bench's id5100.txdecode) with the
        bench's callgen (id5100.callgen; build it with build-callgen.sh).
        """
        tool = self._tool("txdecode", required=False) or SCRIPTS / "txdecode.py"
        out = self.run_dir / path.stem
        cmd = [sys.executable, str(tool), str(path), mode, str(out)]
        callgen = self._tool("callgen", required=False)
        if callgen is not None:
            cmd += ["--callgen", str(callgen)]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        text = r.stdout + r.stderr
        logger.info(text)
        return id5100.parse_txdecode(text)

    def _decode_m17(self, path: Path) -> dict:
        """
        m17_tx_check.py on the keyed span (cut with the bench's carrier
        threshold, id5100.m17_carrier_db, since the tool's own 20 dB misses
        a capture about 19 dB over the floor), and oat's M17 decoder on the
        whole capture.
        """
        threshold = float((self.bench.get("id5100") or {}).get(
            "m17_carrier_db", 12))
        cut = self.run_dir / f"{path.stem}-keyed.cs8"
        span = id5100.cut_keyed(path, cut, threshold)
        tool = self._tool("m17_tx_check")
        r = subprocess.run([sys.executable, str(tool), str(cut)],
                           capture_output=True, text=True, timeout=600)
        text = r.stdout + r.stderr
        logger.info(text)
        out = {"threshold_db": threshold, "keyed_s": span,
               **id5100.parse_m17_tx_check(text)}
        try:
            from oat.m17.phy import measure_m17_capture
            from oat.iq import IqFormat, read_iq
            iq = read_iq(cut, IqFormat.CS8)
            ms = measure_m17_capture(iq, VECTOR_RATE, VECTOR_SHIFT_HZ)
            if ms:
                m = ms[0]
                out["oat"] = {k: getattr(m, k) for k in (
                    "source", "lsf_crc_ok", "stream_frames", "eot",
                    "outer_deviation_hz", "deviation_ratio", "evm_percent")
                    if hasattr(m, k)}
        except Exception as e:  # an independent check, not the verdict
            out["oat_error"] = str(e)
        cut.unlink(missing_ok=True)
        return out

    @keyword("DV Transmission Should Decode")
    def dv_transmission_should_decode(self, result: dict):
        """
        Check a decoded key-up against the radio file's id5100.tx.<mode>,
        with id5100.tx_uhf.<mode> over it on 70 cm simplex: the IDs it must carry
        and no FEC errors. A list of two numbers there is a range.
        """
        mode = result["mode"]
        want = dict(self._cfg()["tx"][mode])
        if result.get("channel_hz", 0) >= UHF_FROM_HZ \
                and not result.get("split"):
            want.update(self._cfg().get("tx_uhf", {}).get(mode, {}))
        d = result["decode"]
        failed = []
        for k, v in want.items():
            got = d.get(k)
            if isinstance(v, list):
                ok = got is not None and v[0] <= got <= v[1]
            else:
                ok = got == v
            self._record("limit", field=f"tx {k}", value=got, expected=v,
                         ok=ok, mode=mode)
            if not ok:
                failed.append(f"{k} {got} (want {v})")
        if failed:
            raise AssertionError(f"{mode} TX: " + "; ".join(failed))

    @keyword
    def hear_repeater(self, vector: str = "dmr_call_bs"):
        """
        Play a DMR repeater's downlink into the radio, then stop it: the
        bench's one SDR can't send it and capture the key-up at once. The
        radio is told to trust the timing for 10 s (`dmr tx hold`, 1 s as it
        comes); Forget Repeater puts that back.
        """
        self._need_control()
        self._dmr_tx("dmr tx hold 100")
        st = id5100.parse_st(self.radio_console("st"))
        self._play_vector(vector, int(st["channel_hz"]))

    def _dmr_tx(self, command: str) -> list:
        """`dmr tx`: one line, without the ok other commands end with."""
        return self.radio_console(command, end=r"dmr tx slot .* dropped \d+")

    @keyword
    def forget_repeater(self):
        """`dmr tx hold` as the firmware has it, 1 s."""
        self._dmr_tx("dmr tx hold 10")

    @keyword("Bursts Should Be On The Repeater's Timeslot")
    def bursts_should_be_on_repeaters_timeslot(self) -> dict:
        """
        The DSP timed the last key-up on the timeslot heard: its last burst
        is flagged aligned, none late. The radio's own word: the slot's place
        on the air takes a second receiver to measure.
        """
        text = " ".join(self._dmr_tx("dmr tx"))
        m = re.search(r"flags ([0-9A-F]{2}) .*?placed (\d+) late (\d+)", text)
        if m is None:
            raise AssertionError(f"dmr tx: {text}")
        got = {"flags": int(m[1], 16), "placed": int(m[2]), "late": int(m[3])}
        ok = bool(got["flags"] & 1) and not got["flags"] & 6 \
            and got["placed"] > 0 and got["late"] == 0
        self._record("limit", field="dmr tx timeslot", value=got,
                     expected="aligned, none late", ok=ok, console=text)
        if not ok:
            raise AssertionError("the bursts weren't on the repeater's "
                                 f"timeslot: {text}")
        return got

    # Laptop microphone ---------------------------------------------------

    def _mic(self) -> dict:
        mic = self.bench.get("mic")
        if not mic:
            BuiltIn().skip("The bench has no mic: run with --exclude needs:mic")
        if self._sim():
            BuiltIn().skip("No simulated microphone")
        return mic

    @keyword
    def start_mic_recording(self, seconds: float, name: str = "mic") -> str:
        """
        Start recording the radio's speaker with the bench's microphone (the
        mic section: a sox coreaudio device by name, as the index moves when
        a phone connects) for seconds, in the background.
        """
        mic = self._mic()
        sox = shutil.which("sox")
        if sox is None:
            raise RuntimeError("sox not found")
        path = self.run_dir / f"{name}.wav"
        self._mic_proc = subprocess.Popen(
            [sox, "-q", "-t", mic.get("type", "coreaudio"), mic["device"],
             "-c", "1", "-r", str(int(mic.get("rate", 48000))), "-b", "16",
             str(path), "trim", "0", str(float(seconds))],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self._mic_started = time.monotonic()
        return str(path)

    @keyword
    def wait_mic_recording(self) -> str:
        """Wait for the microphone's recording to end; returns its path."""
        proc = self._mic_proc
        _, err = proc.communicate(timeout=120)
        if proc.returncode != 0:
            raise RuntimeError(f"sox: {err.decode(errors='replace')[-300:]}")
        return proc.args[-4]

    @keyword
    def mic_seconds_since_start(self) -> float:
        """Seconds since the microphone's recording started."""
        return time.monotonic() - self._mic_started

    @keyword
    def call_start_should_have_no_preamble_tone(self, wav: str, call_s="auto",
                                                window_s=None):
        """
        No 2.4 kHz tone (M17's preamble played as FM) in the first window_s
        of the call heard by the microphone, from when the call began at
        call_s into the recording, or, with auto, the first sound 15 dB over
        the room. A call the microphone doesn't hear fails: silence can't
        show the start is clean. Records the tone's largest share of the
        audio in any 20 ms frame.
        """
        window = float(window_s or self._cfg()["chirp"]["window_s"])
        limit = float(self._cfg()["chirp"]["max_tone_share"])
        rate, x = wavfile.read(wav)
        x = np.asarray(x, dtype=float) / 32768
        if str(call_s) == "auto":
            call_s = id5100.onset(x, rate)
        if call_s is None:
            # Silence proves nothing about the chirp: a call the speaker
            # never played fails, with the room's level and the speaker's
            # state mid-call (Receive Call Vector's speaker_seen) on record
            room = id5100.room_dbfs(x, rate)
            self._record("chirp", call_heard=False, room_dbfs=room, ok=False,
                         file=Path(wav).name)
            raise AssertionError(
                f"the microphone heard no call over the room ({room:.0f} "
                "dBFS): the radio didn't play it, or played it too quietly "
                "to check its start")
        r = id5100.tone_share(x, rate, 2400.0, float(call_s) - 0.2,
                              float(call_s) + window)
        self._record("chirp", **r, call_s=call_s, call_heard=True,
                     window_s=window, limit=limit,
                     ok=r["max_share"] <= limit, file=Path(wav).name)
        self.record_value("2.4 kHz share at call start",
                          100 * r["max_share"], "%")
        if r["max_share"] > limit:
            raise AssertionError(
                f"a 2.4 kHz tone at the call's start: {100 * r['max_share']:.0f}%"
                f" of a 20 ms frame at {r['at_s']:.2f} s (limit "
                f"{100 * limit:.0f}%)")

    def _band(self, wav: str) -> dict:
        rate, x = wavfile.read(wav)
        return id5100.band_levels(np.asarray(x, dtype=float) / 32768, rate)

    @keyword
    def measure_speaker_references(self) -> dict:
        """
        The speaker's level references, by the microphone, with the radio's
        volume as it is: a 1 kHz FM tone at 3 kHz deviation from the bench's
        transmitter (the analog path) and a 1 kHz tone the DSP plays itself
        (`tone 1000 2000`, the DSP's path to the speaker). Later audibility
        checks compare a call with them as well as with the room, so a quiet
        call and a missing one read differently. Records the volume code.
        """
        self._mic()
        refs = {}
        self.set_up_radio("fm")
        self.start_transmitting_fm_tone(3000, 1000)
        try:
            time.sleep(1.0)
            wav = self.start_mic_recording(3, "ref-fm-tone")
            self.wait_mic_recording()
        finally:
            self.stop_transmitting()
        refs["fm_tone"] = self._band(wav)
        time.sleep(1.0)
        wav = self.start_mic_recording(3.5, "ref-dsp-tone")
        time.sleep(0.5)
        reply = self.control.command("tone 1000 2000", check=False,
                                     timeout_s=4, end=r"^ok$|^\?$|ERR|tone")
        af = id5100.parse_counters([], [], self.control.command(
            "dsp", check=False), [], []).get("af", {})
        self.wait_mic_recording()
        refs["dsp_tone"] = {**self._band(wav), "reply": reply,
                            "af_a": af.get("A")}
        self._speaker_refs = refs
        self._record("speaker-reference", **refs)
        for k, v in refs.items():
            if v.get("peak_dbfs") is not None:
                self.record_value(f"{k.replace('_', ' ')} reference",
                                  v["peak_dbfs"], "dBFS")
        return refs

    @keyword
    def call_should_be_audible(self, wav: str, min_db=None) -> dict:
        """
        The radio's speaker played the call: the microphone's recording
        rises at least min_db (the radio file's audible_min_db) over the
        room it heard before the call, and, once Measure Speaker References
        has run, comes within audible_max_below_ref_db of the DSP's own
        tone (else of the FM tone). The message tells a call nobody heard
        from one played too quietly.
        """
        cfg = self._cfg()
        min_db = float(min_db or cfg["audible_min_db"])
        rate, x = wavfile.read(wav)
        x = np.asarray(x, dtype=float) / 32768
        r = id5100.rise_over_room(x, rate)
        band = id5100.band_levels(x, rate)
        refs = getattr(self, "_speaker_refs", None) or {}
        ref_name = next((k for k in ("dsp_tone", "fm_tone")
                         if (refs.get(k) or {}).get("peak_dbfs") is not None),
                        None)
        below = None
        if ref_name:
            below = round(refs[ref_name]["peak_dbfs"] - band["peak_dbfs"], 1)
        max_below = float(cfg.get("audible_max_below_ref_db", 15))
        ok_room = r["rise_db"] >= min_db
        ok_ref = below is None or below <= max_below
        self._record("limit", field="call_rise_over_room_db",
                     value=r["rise_db"], minimum=min_db, ok=ok_room,
                     file=Path(wav).name, band=band, reference=ref_name,
                     below_reference_db=below, max_below_db=max_below, **r)
        self.record_value("call over the room", r["rise_db"], "dB")
        if below is not None:
            self.record_value(f"call below the {ref_name.replace('_', ' ')}",
                              below, "dB")
        if not (ok_room and ok_ref):
            what = ("absent: no rise over the room" if r["rise_db"] < 3
                    else "quiet")
            ref = (f", {below:.1f} dB under the {ref_name.replace('_', ' ')} "
                   f"reference (limit {max_below:g} dB)"
                   if below is not None else "")
            raise AssertionError(
                f"the call is {what}: {r['rise_db']:.1f} dB over the room "
                f"({r['room_dbfs']:.0f} dBFS; limit {min_db:g} dB){ref}")
        return r

    @keyword
    def speaker_level_should_track_volume(self, settings=None) -> dict:
        """
        The speaker's level follows the volume: an M17 call is received at
        each of band A's volume settings (`vol a <n>`, comma separated, the
        console's scale), held through the call, and the microphone's level
        at the loudest setting must exceed the quietest by the radio file's
        volume_tracking.min_db when the attenuation codes `dsp` reports are
        min_code_spread apart. Audio that only leaks past the speaker
        amplifier doesn't follow the volume and fails.
        """
        cfg = self._cfg()["volume_tracking"]
        settings = [s.strip() for s in str(settings or cfg["settings"])
                    .split(",") if s.strip()]
        points = []
        for n in settings:
            self.set_up_radio("m17")
            wav = self.start_mic_recording(16, f"volume-{n}")
            time.sleep(1.0)
            r = self.receive_call_vector("m17_call", hold_volume=n)
            wav = self.wait_mic_recording()
            codes = [((s.get("af") or {}).get("A") or {}).get("vol")
                     for s in r.get("speaker_seen", [])
                     if ((s.get("spk") or {}).get("playing"))]
            code = max(set(codes), key=codes.count) if codes else None
            band = self._band(wav)
            points.append((code, band["peak_dbfs"]))
            self._record("volume-point", setting=n, code=code, **band,
                         file=Path(wav).name)
        t = id5100.volume_tracking(points)
        need = t["spread_codes"] >= int(cfg["min_code_spread"])
        ok = (not need) or (t["rise_db"] is not None
                            and t["rise_db"] >= float(cfg["min_db"]))
        self._record("limit", field="volume_tracking_db", value=t["rise_db"],
                     minimum=float(cfg["min_db"]), ok=ok, **t)
        if t["rise_db"] is not None:
            self.record_value("level over the volume range", t["rise_db"],
                              "dB")
        if not need:
            BuiltIn().skip(f"the volume codes only spread "
                           f"{t['spread_codes']}: pick settings further apart")
        if not ok:
            raise AssertionError(
                f"the speaker's level moved {t['rise_db']} dB over "
                f"{t['spread_codes']} volume codes (want at least "
                f"{cfg['min_db']} dB): it doesn't follow the volume")
        return t

    @keyword
    def recording_should_have_tone(self, wav: str, tone_hz: float = 1000.0,
                                   min_db=None):
        """
        The tone stands min_db above the rest of the audio band in the
        microphone's recording: the radio's speaker played it.
        """
        min_db = float(min_db or self._cfg()["fm_tone_min_db"])
        rate, x = wavfile.read(wav)
        db = id5100.tone_over_band(np.asarray(x, dtype=float) / 32768, rate,
                                   float(tone_hz))
        self._record("limit", field="tone_over_band_db", value=db,
                     minimum=min_db, ok=db >= min_db, file=Path(wav).name)
        self.record_value(f"{tone_hz:g} Hz over the band", db, "dB")
        if db < min_db:
            raise AssertionError(f"{tone_hz:g} Hz only {db:.1f} dB above the "
                                 f"band (want {min_db:g} dB)")

    # Analog FM ----------------------------------------------------------

    @keyword("Radio CAT")
    def radio_cat(self, command: str, wait_s: float = 0.4) -> str:
        """
        Send a CAT command (FT-991A subset, "CT0;") on the console's port
        and return the answer without its semicolon, empty for a set.
        """
        c = self._need_control()
        if self._sim():
            BuiltIn().skip("The simulated console has no CAT")
        c._partial = b""
        for b in command.encode("ascii"):
            os.write(c._fd, bytes([b]))
        time.sleep(float(wait_s))
        answer = c._partial.decode("ascii", "replace")
        c._partial = b""
        logger.info(f"CAT >>> {command}  <<< {answer!r}")
        return answer.rstrip(";")

    @keyword
    def radio_status(self) -> dict:
        """
        `st` parsed: the tuners, each receiver's squelch and RSSI. `audio`
        is each receiver's audio gate (`dsp`'s afmute, 1 muted), which is
        what the squelch does; `st`'s own sql is the raw noise detector and
        reads open with no signal (2026-12-21).
        """
        st = id5100.parse_st(self.radio_console("st"))
        line = next((x for x in self.radio_console("dsp")
                     if x.startswith("af A")), "")
        gates = re.findall(r"afmute=(\d)", line)
        for band, gate in zip("AB", gates):
            if band in st:
                st[band]["audio"] = "closed" if gate == "1" else "open"
        return st

    @keyword
    def transmit_carrier_at(self, level_db: float):
        """
        Loop a 1 kHz tone at 3 kHz deviation, level_db relative to the
        bench's transmitter gain, until Stop Transmitting.
        """
        tx = self.bench["transmitter"]
        iq = fm_tone(1000.0, 3000.0, 1.0, tx["rate"],
                     self._tx_baseband_offset())
        self._play(iq, f"carrier{int(float(level_db))}db",
                   level_db=float(level_db))

    @keyword("Capture FM Key-Up")
    def capture_fm_keyup(self, seconds: float = 3.0, tone_hz=1000,
                         tone_dbfs: float = -20.0, count: int = 1,
                         tone_index=None) -> list:
        """
        Key the radio in FM through the audio interface's PTT, at Low and
        only after the checks every key-up gets (rf_load, the transmit
        ranges, power read back Low), with a tone at the mic (tone_hz none
        for silence), and measure the capture. tone_index sends that CTCSS
        tone (CAT CN and CT, set after the checks: a reconfiguration drops
        them); without it the tone stays as the radio has it.
        """
        cfg = dict(self._cfg(), keyable_modes=["fm"])
        lines = self.radio_console(f"txpwr {int(cfg['low_power_mw'])}")
        if "txpwr ok" not in lines:
            raise id5100.KeyupRefused("the radio didn't acknowledge txpwr")
        time.sleep(0.5)
        st = self.radio_status()
        id5100.check_keyup(cfg, self.bench, "fm", st)
        if self.ptt is None:
            BuiltIn().skip("The bench has no PTT line (audio section)")
        if tone_index not in (None, "", "None"):
            self.radio_cat(f"CN0{int(tone_index):03d};")
            self.radio_cat("CT02;")
            if self.radio_cat("CT0;") != "CT02":
                raise AssertionError("the radio didn't take the CTCSS tone")
        silent = tone_hz in (None, "", "None", "none")
        if not silent:
            self.inject_audio_tone(float(tone_hz), float(tone_dbfs))
        try:
            self.start_capture()
            time.sleep(1.0)
            for _ in range(int(count)):
                self.ptt.key()
                time.sleep(float(seconds))
                self.ptt.unkey()
                time.sleep(1.5)
        finally:
            self.ptt.unkey()
            tx = self.stop_capture_and_measure_fm(expected=int(count))
            if not silent:
                self.stop_injecting_audio()
        return tx

    # APRS ---------------------------------------------------------------

    @keyword("Put Other Tuner On")
    def put_other_tuner_on(self, frequency_hz, mode: str = "fm",
                           settle_s: float = 1.5) -> dict:
        """
        The tuner that isn't selected: its frequency and mode, as the head
        sets them. In APRS it is the data band, heard in the background.
        """
        hz = int(float(frequency_hz))
        self.radio_console(f"alt {hz} {mode}")
        time.sleep(float(settle_s))
        st = id5100.parse_st(self.radio_console("st"))
        if st.get("alt_channel_hz") != hz:
            raise AssertionError(f"the other tuner reports "
                                 f"{st.get('alt_channel_hz')} Hz, not {hz}")
        self._record("radio-setup", mode=mode, frequency_hz=hz,
                     tuner="other")
        return st

    @keyword("APRS Counters")
    def aprs_counters(self) -> dict:
        """`aprs` parsed: frames by receiver, the modem, the head's link."""
        return id5100.parse_aprs(self.radio_console(
            "aprs", end=r"^aprs link"))

    @keyword
    def press_mic_keys(self, *keys: str):
        """
        Press the HM-207's keys one after the other (UP, DOWN, CLR, ENT, or
        "DOWN*3" for three), as the main decodes them (the console's
        `micforce`): the head takes them as its own. Short presses, so none
        repeats.
        """
        bits = {"UP": 0x1, "DOWN": 0x2, "CLR": 0x80, "ENT": 0x100}
        for key in keys:
            name, _, times = key.partition("*")
            for _ in range(int(times or 1)):
                self.radio_console(f"micforce {bits[name]}", end="^micforce ok")
                time.sleep(0.05)
                self.radio_console("micforce 0", end="^micforce ok")
                time.sleep(0.35)

    @keyword("Send APRS Frames To The Radio")
    def send_aprs_frames_to_the_radio(self, receiver: str, count: int = 10,
                                      **options) -> dict:
        """
        Send `count` numbered packets on the test frequency and read each
        back from the radio with `aprs rx`, which shows the last frame its
        modem decoded and the receiver (A or B) it came from. A packet
        counts as heard when every byte matches and it came from `receiver`.
        Takes Start Transmitting APRS Packets' options. The result suits
        APRS Frames Should Be Heard; its link_rx and link_lost are the
        frames passed to the head, and lost, while it ran.
        """
        self._need_control()
        if self._sim():
            BuiltIn().skip("No simulated APRS modem to read")
        count = int(count)
        self._aprs_batches += 1
        tag = f"oat{self.run_id}.{self._aprs_batches:03d}"
        info = [f">{tag}.{i:04d}" for i in range(count)]
        # Longer than two reads of `aprs rx`, so that none is overwritten
        options.setdefault("gap_s", 1.0)
        hops = [p.strip() for p in str(options.get("path", "WIDE1-1"))
                .split(",") if p.strip()]
        source = str(options.get("source", "N9OAT"))
        wanted = {aprs.ui_frame(source, text, hops)[:-2]: i
                  for i, text in enumerate(info)}
        before = self.aprs_counters()
        seconds = self.start_transmitting_aprs_packets(*info, **options)
        got, wrong, corrupt = set(), [], []
        end = time.monotonic() + seconds + 1.5
        try:
            while time.monotonic() < end:
                last = id5100.parse_aprs_rx(self.radio_console(
                    "aprs rx", end=r"^aprs rx [AB]"))
                if last is None:
                    continue
                if last[1] in wanted:
                    if last[0] == receiver.upper():
                        got.add(wanted[last[1]])
                    else:
                        wrong.append((wanted[last[1]], last[0]))
                elif tag.encode() in last[1]:
                    corrupt.append(last[1].hex())
        finally:
            self.stop_transmitting()
        after = self.aprs_counters()
        key = f"rx_{receiver.lower()}"
        frames = after.get(key, 0) - before.get(key, 0)
        result = {
            "frames": f"receiver {receiver.upper()}", "sent": count,
            "heard": len(got), "missing": sorted(set(range(count)) - got),
            "duplicates": max(0, frames - count),
            "corrupt": sorted(set(corrupt)), "wrong_receiver": wrong,
            "rate": len(got) / count if count else 0.0,
            "modem_frames": frames,
            "link_rx": after.get("link_rx", 0) - before.get("link_rx", 0),
            "link_lost": after.get("link_lost", 0)
            - before.get("link_lost", 0),
            "options": {k: str(v) for k, v in options.items()},
        }
        self._record("aprs-frames", **result)
        logger.info(json.dumps(result, indent=1))
        return result

    @keyword("Capture APRS Key-Up")
    def capture_aprs_keyup(self, *info: str, source: str = "N0CALL-7",
                           path: str = "WIDE1-1") -> dict:
        """
        Have the radio send one packet for each information field
        (`aprs send`), at Low and only after the checks every key-up gets,
        and decode the capture with Dire Wolf's atest, a decoder that
        shares nothing with the radio's. Returns the packets sent and
        decoded, as TNC2 text, and each key-up measured.
        """
        cfg = dict(self._cfg(), keyable_modes=["aprs"])
        atest = shutil.which("atest")
        if atest is None:
            BuiltIn().skip("Dire Wolf's atest isn't installed")
        lines = self.radio_console(f"txpwr {int(cfg['low_power_mw'])}")
        if "txpwr ok" not in lines:
            raise id5100.KeyupRefused("the radio didn't acknowledge txpwr")
        time.sleep(0.5)
        id5100.check_keyup(cfg, self.bench, self.radio_mode,
                           self.radio_status())
        hops = [p.strip() for p in str(path).split(",") if p.strip()]
        frames = [aprs.ui_frame(source, text, hops)[:-2] for text in info]
        before = self.aprs_counters()
        self.start_capture()
        try:
            time.sleep(1.0)
            for frame in frames:
                reply = self.radio_console(f"aprs send {frame.hex()}",
                                           end=r"^aprs send (ok|busy)")
                if "aprs send ok" not in reply:
                    raise AssertionError("the radio didn't take the packet: "
                                         + " | ".join(reply))
                time.sleep(3.0)
        finally:
            keyups = self.stop_capture_and_measure_fm(
                expected=len(frames), min_duration_s=0.2, settle_s=0.01)
        after = self.aprs_counters()
        decoded = []
        for k in keyups:
            r = subprocess.run([atest, str(self.run_dir / k["audio_file"])],
                               capture_output=True, text=True, timeout=60)
            decoded += id5100.parse_atest(r.stdout)
        result = {"sent": [aprs.tnc2(f) for f in frames], "decoded": decoded,
                  "keyups": keyups,
                  "modem_frames": after.get("tx_frames", 0)
                  - before.get("tx_frames", 0),
                  "naks": after.get("tx_naks", 0) - before.get("tx_naks", 0)}
        self._record("aprs-tx", **result)
        logger.info(json.dumps(result, indent=1, default=str))
        return result

    @keyword("APRS Packets Should Decode")
    def aprs_packets_should_decode(self, result: dict):
        """Fail unless every packet sent was decoded, unchanged, in order."""
        BuiltIn().set_test_message(
            f"{len(result['decoded'])} of {len(result['sent'])} decoded",
            append=True)
        if result["decoded"] != result["sent"]:
            raise AssertionError(f"sent {result['sent']}, Dire Wolf decoded "
                                 f"{result['decoded']}")

    # Flashing -----------------------------------------------------------

    @keyword
    def flash_kit(self, kit: str, parts: str = "dsp,main,head") -> dict:
        """
        Flash a kit's images (~/workspace/id5100-kits/<name>): verify its
        SHA256SUMS and its README's gate (a QEMU pass for main and head, a
        flash CRC and host hashes for the DSP), put the radio in FM, then
        flash each part listed, DSP first, with the bench's flasher. A DSP
        image is then checked against the README's flash CRC.
        """
        self._need_control()
        kit_dir = _expand(kit)
        sums = id5100.verify_kit(kit_dir)
        readme = (kit_dir / "README.md").read_text()
        found = id5100.kit_parts(kit_dir)
        wanted = [p.strip() for p in parts.split(",") if p.strip()]
        missing = [p for p in wanted if p not in found]
        if missing:
            raise AssertionError(f"{kit_dir.name} has no {', '.join(missing)}")
        gates = {}
        if any(p in ("main", "head") for p in wanted):
            gates["qemu"] = id5100.qemu_gate(
                readme, float(self._cfg().get("qemu_min_ratio", 0.98)))
        if "dsp" in wanted:
            gates["dsp"] = id5100.dsp_gate(readme)
        self._record("kit", kit=kit_dir.name, parts=wanted, sha256=sums,
                     gates=gates)
        for name, g in gates.items():
            logger.info(f"{name} gate: {g['reason']}")
            if not g["ok"]:
                raise AssertionError(f"{kit_dir.name}: {name} gate: "
                                     f"{g['reason']}")
        if self._sim():
            return gates
        flasher = (self.bench.get("id5100") or {}).get("flasher")
        if not flasher:
            raise AssertionError("The bench file names no id5100.flasher")
        port = self.bench["control"]["port"]
        self.radio_console("mode fm")
        order = [p for p in ("dsp", "main", "head") if p in wanted]
        # The flasher needs the port: let go of it while it runs
        self.control.close()
        try:
            for part in order:
                cmd = id5100.flash_command(flasher, part, found[part], port)
                logger.info(" ".join(cmd))
                r = subprocess.run(cmd, capture_output=True, text=True,
                                   timeout=1800,
                                   cwd=_expand(flasher.get("cwd", ".")))
                text = r.stdout + r.stderr
                (self.run_dir / f"flash-{part}.log").write_text(text)
                logger.info(text[-3000:])
                self._record("flash", part=part, returncode=r.returncode,
                             image=found[part].name)
                if r.returncode != 0:
                    raise AssertionError(f"flashing {part} failed: "
                                         f"{text[-500:]}")
                time.sleep(float(flasher.get("settle_s", 8)))
        finally:
            self.control = make_console(self.bench.get("control"),
                                        self.run_dir / "console.log")
        if "dsp" in wanted:
            self.dsp_flash_crc_should_be(gates["dsp"]["flash_crc"])
        return gates
