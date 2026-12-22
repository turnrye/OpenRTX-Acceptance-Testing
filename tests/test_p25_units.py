# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
P25 data units, built and read: bit for bit as TIA-102.BAAB-B Annex B prints
them, and DSD-FME reading a generated call as it was made.
"""

import json
import tempfile
from pathlib import Path

import numpy as np
import pytest

from oat import dsd_fme, fsk4, p25
from oat import p25_units as U

VECTORS = json.loads((Path(__file__).parent / "data" / "p25-baab-b.json")
                     .read_text())
SOURCE, TALKGROUP, UNIT, NAC = 3106123, 101, 1234567, 0x123


def hex_bits(text: str) -> np.ndarray:
    return np.array([int(c, 16) >> s & 1 for c in text for s in (3, 2, 1, 0)],
                    dtype=np.uint8)


def h(v: dict, key: str, default: str = "0") -> int:
    return int(v.get(key, default), 16)


def build(v: dict) -> np.ndarray:
    """A vector's data unit, from its fields."""
    nac, ss = h(v, "nac"), v["ssym"]
    es = U.EncryptionSync(h(v, "mi"), h(v, "algid", "80"), h(v, "kid"))
    if v["unit"] == "TDU":
        return U.tdu(nac, ss)
    if v["unit"] == "HDU":
        return U.hdu(nac, h(v, "tgid"), es, h(v, "mfid"), ss)
    frames = [tuple(r) for r in v["imbe"]]
    lsd = bytes.fromhex(v["lsd"])
    if v["unit"] == "LDU2":
        return U.ldu2(nac, es, frames, lsd, ss)
    unit = h(v, "lcf") == U.LCO_UNIT
    lc = U.LinkControl(lco=h(v, "lcf"), source=h(v, "src"),
                       talkgroup=0 if unit else h(v, "tgid"),
                       destination=h(v, "dst") if unit else 0,
                       emergency=v["emerg"] == "1", mfid=h(v, "mfid"))
    return U.ldu1(nac, lc, frames, lsd, ss)


@pytest.mark.parametrize("v", VECTORS["units"],
                         ids=lambda v: f"B.{v['section']}-{v['unit']}")
def test_each_baab_vector_is_built_bit_for_bit(v):
    assert np.array_equal(build(v), hex_bits(v["hex"]))


@pytest.mark.parametrize("v", VECTORS["units"],
                         ids=lambda v: f"B.{v['section']}-{v['unit']}")
def test_each_baab_vector_reads_back_as_its_fields(v):
    got = U.parse_unit(hex_bits(v["hex"]))
    assert got["ok"] and got["errors"] == 0
    assert got["nac"] == h(v, "nac") and got["name"] == v["unit"]
    assert got["status"] == v["ssym"]
    if v["unit"] == "HDU":
        assert (got["tgid"], got["algid"], got["mi"]) == \
            (h(v, "tgid"), h(v, "algid"), h(v, "mi"))
    if v["unit"] == "LDU1":
        lc = got["lc"]
        assert lc["source"] == h(v, "src")
        assert lc["emergency"] == (v["emerg"] == "1")
        if h(v, "lcf") == U.LCO_UNIT:
            assert lc["destination"] == h(v, "dst")
        else:
            assert lc["talkgroup"] == h(v, "tgid")
    if v["unit"] == "LDU2":
        assert got["es"]["algid"] == h(v, "algid", "80")
    if v["unit"].startswith("LDU"):
        assert got["frames"] == [tuple(r) for r in v["imbe"]]
        assert bytes(got["lsd"]) == bytes.fromhex(v["lsd"])


def test_a_call_reads_back_unit_by_unit():
    call = U.Call(nac=NAC, source=SOURCE, talkgroup=TALKGROUP, ldus=4,
                  emergency=True, algid=0x84, kid=0x1234, mi=0x99,
                  tsbk_after=(2,), terminator="tdulc",
                  lsd=(0x40, 0x41, 0x42, 0x44))
    units = U.parse_symbols(call.symbols(p25.preamble_symbols("tia", 50)))
    assert [u["name"] for u in units] == ["HDU", "LDU1", "LDU2", "TSDU",
                                          "LDU1", "LDU2", "TDULC"]
    assert all(u["ok"] for u in units)
    assert units[0]["algid"] == 0x84 and units[0]["tgid"] == TALKGROUP
    lc = units[1]["lc"]
    assert (lc["source"], lc["talkgroup"], lc["emergency"],
            lc["protected"]) == (SOURCE, TALKGROUP, True, True)
    assert units[2]["es"] == {"mi": 0x99, "algid": 0x84, "kid": 0x1234}
    assert units[2]["lsd"] == [0x42, 0x44]
    assert units[3]["tsbks"][0]["crc_ok"] and units[3]["tsbks"][0]["last"]
    assert units[6]["lc"] == lc


def test_a_unit_to_unit_call_carries_its_target():
    call = U.Call(nac=NAC, source=SOURCE, destination=UNIT, ldus=2)
    units = U.parse_symbols(call.symbols())
    assert units[0]["tgid"] == 0
    assert units[1]["lc"]["lco"] == U.LCO_UNIT
    assert units[1]["lc"]["destination"] == UNIT


def test_a_tsdu_takes_up_to_three_blocks():
    blocks = [U.Tsbk(opcode=n, arguments=n) for n in (1, 2, 3)]
    got = U.parse_unit(U.tsdu(NAC, blocks))
    assert [b["opcode"] for b in got["tsbks"]] == [1, 2, 3]
    assert [b["last"] for b in got["tsbks"]] == [False, False, True]
    assert len(U.tsdu(NAC, blocks[:1])) == U.unit_bits(p25.TSDU, 1) == 360


def test_bit_errors_are_corrected_and_counted():
    unit = U.ldu1(NAC, U.LinkControl(source=SOURCE, talkgroup=TALKGROUP),
                  U.frames("tone"))
    unit[[200, 420, 900, 1550]] ^= 1
    got = U.parse_unit(unit)
    assert got["ok"] and got["errors"] == 4
    assert got["lc"]["source"] == SOURCE


def test_the_generated_frames_are_baabs_test_frames():
    tone = U.frames("tone")
    assert tone[0] == (0x09B, 0x088, 0x0CC, 0x621, 0x7B4, 0x02A, 0x04C, 0x00)
    assert [f[7] for f in tone[:3]] == [0, 1, 0]


def _dsd_fme(call: U.Call, tmp: Path) -> dict:
    sym = call.symbols(p25.preamble_symbols("tia", 200))
    rate = 4 * fsk4.BASEBAND_RATE
    gap = np.zeros(rate // 2, dtype=complex)
    iq = np.concatenate([gap, p25.call_iq(sym, rate), gap])
    wav = tmp / "p25.wav"
    dsd_fme.discriminator_wav(iq, rate, wav)
    return dsd_fme.parse_p25_log(dsd_fme.run(wav, mode="-f1"))


@pytest.mark.skipif(dsd_fme.find() is None, reason="DSD-FME isn't installed")
@pytest.mark.parametrize("destination, emergency, algid", [
    (None, False, 0x80), (None, True, 0x80), (UNIT, False, 0x80),
    (None, False, 0x84)])
def test_dsd_fme_reads_a_generated_call_as_it_was_made(destination, emergency,
                                                        algid, tmp_path):
    call = U.Call(nac=NAC, source=SOURCE, talkgroup=TALKGROUP,
                  destination=destination, emergency=emergency, algid=algid,
                  kid=0x1234 if algid != 0x80 else 0, mi=0x1122334455,
                  ldus=4, tsbk_after=(2,), terminator="tdulc", voice="tone")
    log = _dsd_fme(call, tmp_path)
    assert [u["name"] for u in log["units"]] == ["HDU", "LDU1", "LDU2",
                                                 "TSBK", "LDU1", "LDU2",
                                                 "TDULC"]
    assert log["nacs"] == [NAC]
    assert log["tsbks"] == ["Group Voice Channel Grant"]
    lcs = [{k: v for k, v in lc.items() if k != "unit"}
           for lc in log["link_controls"]]
    assert len(lcs) == 3 and all(lc == lcs[0] for lc in lcs)
    assert lcs[0]["source_id"] == SOURCE
    assert lcs[0]["destination_id"] == (destination or TALKGROUP)
    assert lcs[0]["group_call"] == (destination is None)
    assert lcs[0]["emergency"] == emergency
    assert lcs[0]["encrypted"] == (algid != 0x80)
    if algid != 0x80:
        assert {(e["unit"], e["algid"], e["kid"]) for e in log["encryption"]} \
            == {("HDU", algid, 0x1234), ("LDU2", algid, 0x1234)}
