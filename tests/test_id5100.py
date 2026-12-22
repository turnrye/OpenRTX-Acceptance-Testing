# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""The ID-5100's console readouts, key-up guard, kit gates and console."""

import hashlib
import importlib.util
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from oat import id5100
from oat.console import Console, ConsoleTimeout, fields, spec_for
from oat.id5100 import SimID5100Console

# Lines as the radio printed them on 2026-12-18 (next-v3 ed96f46be, DSP
# 9b03e31)
VOC = """dsp voc overlay ready src 111 lib 5780F9D2 codec 1 flags 0 enc 0 dec 0
dsp voc cycles enc 0 (max 0) dec 0 (max 0) order 0
codec2 overlay: ok (dsp idle abi 1 crc 7EC97D56)
dsp voc route flags 00 starts 6 fails 0 err 0 played 2519 (fails 0) recorded 157
dsp voc dstar frames 504 fec 504/0/0/0 gate 503/0/1 refused 0
dsp voc p25 locks 2/2 stops 0/0/0/0/1 played 486 erased 0
dsp voc dmr frames 2016 refused 0 dropped 0 played 2016 routes 4 ready 4 ms queued 0
""".splitlines()
ST = """dsp st proto 0.8 mode 7 flags 0B i2s2 47990 Hz linkerr 0 ovr 0 udr 0
dsp st ringdrops 0 rxsdrops 0 txsgaps 0 pol 5
dsp st flash crc B2190CB9
dsp st phy A mode 7 heard 7 kind 3 locks 1 auto 1
dsp st phy pol 01 found 01 flips 4 drops 0 tx 7
""".splitlines()
DSP = ["codec dsp starts=1 fails=0 err=0",
       "af A dasel=0 rmute=0 afmute=1 vol=127  B dasel=1 rmute=0 afmute=0 "
       "vol=40",
       "spk wanted=0 voice=0 playing=0 band=A"]
CALL = ["call mode 5 seq 0 flags 00 src 0 dst 0 access 0 'N0CALL' 'TEST' "
        "'CQCQCQ' 'DIRECT' 'DIRECT' 'OPENRTX ID5100 TEST' modes 3E"]


def test_fields_reads_pairs_and_details():
    assert fields("codec dsp starts=1 fails=0 err=-19", "codec dsp") == \
        {"starts": 1, "fails": 0, "err": -19}
    f = fields("mem heap free 62832 low 33792 size 95008", "mem heap")
    assert f == {"free": 62832, "low": 33792, "size": 95008}
    f = fields("route flags 00 starts 6 played 2519 (fails 0)")
    assert f["played"] == 2519 and f["played_detail"] == "fails 0"


def test_counters_parse_every_mode():
    c = id5100.parse_counters(VOC, ST, DSP, CALL, [])
    assert c["overlay"] == "ready" and c["codec"] == 1
    assert c["dstar"] == {"frames": 504, "fec": [504, 0, 0, 0],
                          "gate": [503, 0, 1], "refused": 0}
    assert c["p25"]["played"] == 486 and c["p25"]["locks"] == 2
    assert c["dmr"]["frames"] == 2016
    assert c["dsp_st"]["ovr"] == 0 and c["dsp_st"]["udr"] == 0
    assert c["flash_crc"] == "B2190CB9"
    assert c["link"] == {"ringdrops": 0, "rxsdrops": 0, "txsgaps": 0,
                         "pol": 5}
    assert c["codec_dsp"]["starts"] == 1
    assert c["af"]["A"]["afmute"] == 1 and c["af"]["B"]["vol"] == 40
    assert c["call"]["src_name"] == "N0CALL"
    assert c["call"]["text"] == "OPENRTX ID5100 TEST"
    assert id5100.polarity(c)["A_inverted"] is True
    assert id5100.polarity(c)["B_found_inverted"] is False


def test_delta_takes_numbers_only():
    a = id5100.parse_counters(VOC, ST, DSP, CALL, [])
    b = id5100.parse_counters(
        [x.replace("dmr frames 2016", "dmr frames 2520") for x in VOC],
        ST, DSP, CALL, [])
    d = id5100.delta(a, b)
    assert d["dmr"]["frames"] == 504
    assert d["dstar"]["fec"] == [0, 0, 0, 0]
    assert "overlay" not in d


def test_selftests_parse():
    c2 = id5100.parse_vocoder_selftest2([
        "dsp voc selftest2 codec 4 ran 1 vec 1 (960A228E fec 0) tone 1 "
        "(301/1000) ref 1 (F5008595 F286C344)",
        "dsp voc selftest2 cycles enc 720696 (18%) max 791958, dec tone "
        "1140971 max 1306034, dec speech 1201921 (30%) max 1224844"])
    assert (c2["codec"], c2["vec_hash"], c2["enc_hash"], c2["dec_hash"]) == \
        (4, "960A228E", "F5008595", "F286C344")
    assert c2["enc_percent"] == 18 and c2["dec_percent"] == 30
    imbe = id5100.parse_imbe_selftest([
        "dsp voc selftest ready 0 null 0 vector 0 (0/1000) loop 0 (0/1000) "
        "fec 0 cycles enc 0 dec 0",
        "dsp voc selftest imbe 1 tone 1 (892/1000) hash E23DA007 892340D0 "
        "cycles enc 1257415 dec 506987 fallback 0",
        "dsp voc selftest imbe ref C hash E23DA007 892340D0 cycles enc "
        "2692257 (kernels must match)"])
    assert imbe["enc_hash"] == "E23DA007" and imbe["fallback"] == 0
    assert imbe["ref_dec_hash"] == "892340D0"
    m17 = id5100.parse_m17_selftest([
        "dsp selftest 240 flags 1",
        "dsp selftest frames lsf 0 stream 3 none 0 lost 0 acquired 2 "
        "verified 1",
        "dsp selftest peaks 187 scored 9 locked 3423 (host flags 1: stream 3 "
        "verified 1 peaks 187)"])
    assert m17 == {"length": 240, "lsf": 0, "stream": 3, "none": 0,
                   "lost": 0, "acquired": 2, "verified": 1, "peaks": 187,
                   "scored": 9, "locked": 3423}


def test_st_mem_ids_dspfw():
    st = id5100.parse_st([
        "active A dual 1 held 1  selected changed 2 times, last at 395 s",
        "tuners: ch 446000000 vfo 446000000 mode 0 S3 | alt ch 446000000 vfo "
        "146545000 mode 1 S2",
        "A 446000000 sql=open rssi=-121", "B 446000000 sql=open rssi=-120"])
    assert st["channel_hz"] == 446000000 and st["held"] == 1
    assert st["A"]["rssi"] == -121
    ids = id5100.parse_ids("ids dmr 3100001 tg 9 cc 1 ts 2 p25 1234567 1234 "
                           "nac 293 dstar '' 'CQCQCQ' 'DIRECT' 'DIRECT' "
                           "'OpenRTX' tot 12")
    assert ids["ts"] == 2 and ids["p25_tg"] == 1234
    fw = id5100.parse_dspfw_check([
        "DSPFW CHECK ORTX 9b03e31 0.8",
        "codec2 overlay: ok (dsp idle abi 1 crc 7EC97D56)"])
    assert fw["version"] == "9b03e31" and fw["codec2"] == "ok"


def test_txdecode_and_m17_check_parse():
    p25 = id5100.parse_txdecode(
        "keyed 3.13 s\nhdu=5 hdu_ok=5 hdu_tgid=0 hdu_algid=0x00\n"
        "ldu1=8 ldu2=8 tdu=1 other=0 nac_mismatch=4\n"
        "lc_ok=8 lc_bad=0 lcf=0x00 src=1234567 dst=1234 algid=0x80\n"
        "imbe_frames=144 imbe_fec_errors=0\n")
    assert p25["src"] == 1234567 and p25["imbe_fec_errors"] == 0
    assert p25["keyed_s"] == 3.13
    ds = id5100.parse_txdecode('my="N0CALL" suffix="" ur="CQCQCQ" end=1')
    assert ds["my"] == "N0CALL" and ds["suffix"] == ""
    m17 = id5100.parse_m17_tx_check(
        "carrier offset -44 Hz from the channel (modulated 3.04 s)\n"
        "outer 2437 Hz, inner 805 Hz, ratio 3.03 (M17: 3.00)\n"
        "LSF source N0CALL\n")
    assert m17["source"] == "N0CALL" and m17["ratio"] == 3.03


def test_keyup_guard_refuses():
    cfg = {"tx_ranges_hz": [[420000000, 450000000]]}
    st = {"channel_hz": 446000000, "tx_level": "Low", "tx_power_mw": 5000}
    id5100.check_keyup(cfg, {"rf_load": "pad"}, "m17", st)
    with pytest.raises(id5100.KeyupRefused, match="rf_load"):
        id5100.check_keyup(cfg, {}, "m17", st)
    with pytest.raises(id5100.KeyupRefused, match="mode fm"):
        id5100.check_keyup(cfg, {"rf_load": "pad"}, "fm", st)
    with pytest.raises(id5100.KeyupRefused, match="outside"):
        id5100.check_keyup(cfg, {"rf_load": "pad"}, "m17",
                           {**st, "channel_hz": 462000000})
    with pytest.raises(id5100.KeyupRefused, match="read its TX power"):
        id5100.check_keyup(cfg, {"rf_load": "pad"}, "m17",
                           {"channel_hz": 446000000})
    with pytest.raises(id5100.KeyupRefused, match="High"):
        id5100.check_keyup(cfg, {"rf_load": "pad"}, "m17",
                           {**st, "tx_level": "High"})


def test_qemu_gate():
    ok = ("## QEMU\n\nMultimode TX main + head: **196/199**. The failures:\n"
          "- the dual-receiver pair, which is flaky;\n"
          "- DSP restart mid-call, which is known and open.\n")
    assert id5100.qemu_gate(ok)["ok"]
    bare = "## QEMU\n\n196/199, three failures.\n"
    assert not id5100.qemu_gate(bare)["ok"]
    low = "## QEMU\n\n150/199\n"
    assert "under" in id5100.qemu_gate(low)["reason"]
    assert not id5100.qemu_gate("# Kit\nnothing\n")["ok"]
    assert id5100.qemu_gate("**QEMU** (`qemu.txt`): **166/166**.\n")["ok"]
    prose = ("## QEMU\n\nMain + head: **195/196.** The one failure is \"DSP "
             "restart\". Q's kit fails the same check, so it predates this "
             "round; it is open.\n")
    assert id5100.qemu_gate(prose)["ok"]
    nested = ("## Checks\n\n- **QEMU:**\n  - Runner: x\n  - Result: 212/212 on "
              "63893746e.\n- **Host:** ok\n")
    g = id5100.qemu_gate(nested)
    assert g["ok"] and g["passed"] == 212


def test_dsp_gate():
    readme = ("Image B: **flash CRC 942C3A87**\n"
              "c2    vec 960A228E enc F5008595 dec F286C344\n"
              "ambe2 vec 690B6D67 enc E64B86B8 dec 1E5A8F41\n"
              "imbe  enc E23DA007 dec 892340D0\n")
    g = id5100.dsp_gate(readme)
    assert g["ok"] and g["flash_crc"] == "942C3A87"
    assert not id5100.dsp_gate("flash CRC 942C3A87\n")["ok"]


def test_verify_kit(tmp_path):
    (tmp_path / "a.bin").write_bytes(b"abc")
    good = hashlib.sha256(b"abc").hexdigest()
    (tmp_path / "SHA256SUMS").write_text(f"{good}  a.bin\n")
    assert id5100.verify_kit(tmp_path) == {"a.bin": good}
    (tmp_path / "a.bin").write_bytes(b"abd")
    with pytest.raises(ValueError, match="a.bin"):
        id5100.verify_kit(tmp_path)


def test_flash_command_shapes():
    f = {"command": ["node", "flasher.mjs"], "updater": "/u.zip"}
    dsp = id5100.flash_command(f, "dsp", "b.bin", "/dev/x")
    assert dsp[:4] == ["node", "flasher.mjs", "id5100", "flash-dsp"]
    assert dsp[-3:] == ["--write", "--experimental", "--yes"]
    head = id5100.flash_command(f, "head", "h.bin", "/dev/x")
    assert "--via-main" in head and "/u.zip" in head


def test_tone_share_finds_a_chirp():
    rate = 48000
    t = np.arange(int(1.0 * rate)) / rate
    x = np.where(t > 0.5, 0.3 * np.sin(2 * np.pi * 2400 * t), 1e-4)
    r = id5100.tone_share(x, rate, 2400.0, 0.4, 0.9)
    # A pure tone reads about 2/3: find.py's +-50 Hz in 50 Hz bins
    assert r["max_share"] > 0.5 and r["at_s"] >= 0.5
    assert abs(id5100.onset(x, rate) - 0.5) < 0.03
    speech = np.random.default_rng(1).normal(scale=0.1, size=rate)
    assert id5100.tone_share(speech, rate, 2400.0, 0, 1)["max_share"] < 0.15


def test_keyed_level_and_cut(tmp_path):
    rate = 2400000
    n = rate // 2
    rng = np.random.default_rng(2)
    z = rng.normal(scale=1.0, size=(3 * n, 2))
    z[n:2 * n, 0] += 40
    raw = np.clip(np.round(z), -127, 127).astype(np.int8)
    p = tmp_path / "c.cs8"
    raw.tofile(p)
    lv = id5100.keyed_level(p)
    assert abs(lv["keyed_s"] - 0.5) < 0.01 and lv["snr_db"] > 25
    out = tmp_path / "cut.cs8"
    assert abs(id5100.cut_keyed(p, out, 12) - 0.5) < 0.01
    assert out.stat().st_size == pytest.approx(2 * n, rel=0.01)


class _Slow(Console):
    """A console that answers after a delay, from a thread."""

    def __init__(self, lines, delay):
        super().__init__()
        self.lines, self.delay = lines, delay

    def _send(self, text):
        def later():
            time.sleep(self.delay)
            for line in self.lines:
                self._add_line(line)
        threading.Thread(target=later, daemon=True).start()


def test_console_waits_for_the_last_line_and_times_out():
    c = _Slow(["mem heap free 1 low 2 size 3"], 0.05)
    assert c.command("mem") == ["mem heap free 1 low 2 size 3"]
    c = _Slow(["call mode 1"], 5.0)
    with pytest.raises(ConsoleTimeout):
        c.command("call", timeout_s=0.2)
    c = _Slow(["?"], 0.01)
    with pytest.raises(ValueError, match="refused"):
        c.command("frob")


def test_specs_pick_the_longest_prefix():
    assert spec_for("dsp voc selftest c2").timeout_s == 20
    assert "selftest2" in spec_for("dsp voc selftest2").end.pattern
    assert spec_for("dsp m17 st").end.search("dsp st fsk state 0")
    assert spec_for("freq 446000000").end.search("ok")


def test_sim_radio_hears_only_its_mode_and_channel():
    c = SimID5100Console()
    c.command("mode dmr")
    c.radio.hear("dmr_call", 446000000)
    c.radio.hear("dmr_call", 145500000)
    c.radio.hear("dstar_call", 446000000)
    voc = c.command("dsp voc")
    assert id5100.parse_counters(voc, [], [], [], [])["dmr"]["frames"] == 504
    c.radio.hear("dmr_call_bs", 446000000)
    c.command("ids ts 1")
    c.radio.hear("dmr_call_bs", 446000000)
    voc = c.command("dsp voc")
    assert id5100.parse_counters(voc, [], [], [], [])["dmr"]["frames"] == 1008


def test_rise_over_room():
    rate = 48000
    rng = np.random.default_rng(3)
    room = rng.normal(scale=0.01, size=rate)
    call = rng.normal(scale=0.1, size=2 * rate)
    r = id5100.rise_over_room(np.concatenate([room, call]), rate)
    assert 18 < r["rise_db"] < 22
    assert id5100.rise_over_room(np.concatenate([room, room]), rate)[
        "rise_db"] < 3


def test_apc_level_and_flasher_home():
    assert id5100.parse_apc_level(["tx apc level 2 (Low)"]) == "Low"
    assert id5100.parse_apc_level(["tx apc level 0"]) == "High"
    assert id5100.parse_apc_level(["tx reg6=255"]) is None
    cmd = id5100.flash_command({"command": ["node", "~/f/cli.mjs"]}, "dsp",
                               "b.bin", "/dev/x")
    assert not cmd[1].startswith("~")
    st = id5100.parse_st(["txpwr 5000 Low"])
    assert st["tx_power_mw"] == 5000 and st["tx_level"] == "Low"


def test_band_levels_and_volume_tracking():
    rate = 48000
    rng = np.random.default_rng(4)
    t = np.arange(rate) / rate
    x = np.concatenate([rng.normal(scale=0.001, size=rate),
                        0.1 * np.sin(2 * np.pi * 1000 * t)])
    b = id5100.band_levels(x, rate)
    assert b["peak_dbfs"] - b["room_dbfs"] > 30
    t = id5100.volume_tracking([(69, -42.0), (30, -30.0), (45, -36.0)])
    assert t["spread_codes"] == 39 and t["rise_db"] == 12.0
    assert id5100.volume_tracking([(45, -40.0)])["rise_db"] is None


def test_speaker_and_dac_meters():
    c = id5100.parse_counters([], [
        "dsp st spk ms 1234 (-20.5 dBFS) peak 9000 voc 50 main 0 starts 1",
        "dsp st dac dacL -21.0 dBFS dacR -inf dBFS (ms 7800 0)"], [], [], [])
    assert c["dsp_spk"]["dbfs"] == -20.5 and c["dsp_spk"]["voc"] == 50
    assert c["dsp_dac"]["left_dbfs"] == -21.0
    assert c["dsp_dac"]["right_dbfs"] == float("-inf")


def test_console_refuses_dangerous_commands():
    c = SimID5100Console()
    for cmd in ("dsp voc route 1", "dsp voc spk 1", "eeinit", "J go",
                "bootloader"):
        with pytest.raises(ValueError, match="doesn't send"):
            c.command(cmd)
    assert c.command("dsp voc")  # a prefix of a refused one still works


def _dmrdecode():
    path = Path(__file__).parents[1] / "scripts" / "id5100" / "dmrdecode.py"
    spec = importlib.util.spec_from_file_location("dmrdecode", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dmr_voice(d, late_ms: float):
    """Two voice superframes, the PA late_ms late: silent voice, no EMB."""
    x = np.zeros(48000 + 12 * 2880)
    amp = np.zeros(len(x))
    level = {0: 1, 1: 3, 2: -1, 3: -3}
    zero = np.zeros(36, int)            # what the PRNG makes of u0 = 0
    p, mask = 0, 0
    for _ in range(23):
        p = (173 * p + 13849) & 0xFFFF
        mask = (mask << 1) | (p >> 15)
    for i in range(36):
        zero[i] = ((mask >> d.RX[i] & 1) << 1) * (d.RW[i] == 1) \
            + (mask >> d.RZ[i] & 1) * (d.RY[i] == 1)
    voice = [level[int(v)] for v in zero]
    for n in range(12):
        mid = d.sync_symbols(d.VOICE) if n % 6 == 0 else np.ones(24)
        sym = np.r_[voice, voice[:18], mid, voice[18:], voice]
        at = 24000 + n * 2880
        x[at:at + 1320] = np.repeat(sym, 10)
        amp[at + int((late_ms - 0.5) * 48):at + 1320 + 24] = 1
    return amp * np.exp(2j * np.pi * np.cumsum(x * d.STEP_HZ) / 48000)


def test_parse_txdecode_reads_decimals():
    r = id5100.parse_txdecode("lead_min_ms=0.52 off_db=-57.6 dst=9 my=N0CALL")
    assert r == {"lead_min_ms": 0.52, "off_db": -57.6, "dst": 9,
                 "my": "N0CALL"}


def test_dmrdecode_sees_a_late_pa():
    d = _dmrdecode()
    r = d.decode(_dmr_voice(d, 0))
    assert r["superframes"] == 2 and r["lost"] == 0
    assert r["fec_errors"] == 0 and r["sync_errors"] == 0
    assert 0.3 < r["lead_min_ms"] <= r["lead_max_ms"] < 0.7
    assert 0.3 < r["tail_min_ms"] <= r["tail_max_ms"] < 0.7
    late = d.decode(_dmr_voice(d, 6))
    assert late["superframes"] == 2
    assert -6 < late["lead_min_ms"] < -5 and late["fec_errors"] > 0
