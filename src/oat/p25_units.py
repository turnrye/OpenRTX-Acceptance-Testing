# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
What P25 Phase 1's data units carry, both ways: built field by field with
every code TIA-102.BAAA-B gives them (oat.p25_fec), and read back with the
codes checked. A call built here is a standard call from another radio,
where oat.p25's own leaves its payload at zero.

The data units (BAAA-B 7.2, printed pages 39-42):

- HDU, the header: message indicator, MFID, ALGID, key ID and talkgroup,
  RS(36,20,17) then Golay (18,6,8) (4.2, page 12).
- LDU1, nine IMBE voice frames with the link control between them,
  RS(24,12,13) then Hamming (10,6,3) (4.5, page 16), and two octets of
  low speed data (4.6, page 17).
- LDU2, the same with the encryption sync, RS(24,16,9) (4.4, page 16).
- TDU, the terminator: sync and NID only. TDULC, the terminator with the
  link control, RS(24,12,13) then Golay (24,12,8) (4.5.1, page 17).
- TSDU, one to three trunking signalling blocks (TIA-102.AABB-B 5.1,
  printed pages 11-13): 12 octets each, the last two a CRC-CCITT, rate 1/2
  trellis coded and interleaved (BAAA-B 6).

The link control's formats are those of TIA-102.AABF-D 7.3: the group
voice channel user (LCO 0, 7.3.1, page 9) and the unit to unit voice
channel user (LCO 3, 7.3.3, page 10), each with the service options of
7.4: emergency (E) and protected (P) among them.

A status symbol follows every 70 bits of a unit, counted from its frame
sync, and the last microslot is padded with null bits (BAAA-B 7.4). The
layout of each unit follows OP25's p25craft.py (GPL-3.0-or-later), which
builds the same units for test vectors.

Bits are numpy uint8 arrays, most significant first, status symbols
included unless a name says otherwise.
"""

from dataclasses import asdict, dataclass, field

import numpy as np

from oat import fsk4, p25, p25_fec

FRAME_SYNC_BITS = fsk4.bits(p25.FRAME_SYNC, 48)
# Data bits between two status symbols, and a microslot with its symbol
SS_EVERY = 70
MICROSLOT = 72
# Bits of each part of a voice unit
IMBE_BITS = p25_fec.IMBE_BITS
LC_PART_BITS = 40
LSD_BITS = 32
# Voice frames of an LDU
FRAMES = 9
# The status symbol a subscriber sends: 00, unknown, talk-around (BAAA-B
# 7.4 table 16, printed page 43), as TIA-102.BAAB-B's subscriber vectors
# have it
SS_TALKAROUND = 0
# Link control opcodes (AABF-D 7.3.1 and 7.3.3)
LCO_GROUP, LCO_UNIT = 0x00, 0x03
# Call Termination/Cancellation (TIA-102.AABF-D 7.3): the trunked voice
# channel is released. Its LCF has the implicit MFID flag (bit 6) set
LCO_CALL_TERMINATION = 0x0F
LCF_IMPLICIT_MFID = 0x40
# The algorithm ID of clear voice (TIA-102.BAAB-B 4.4)
ALGID_CLEAR = 0x80
# A TSBK: octets, of which the CRC; and the most a TSDU carries
TSBK_OCTETS = 12
MAX_TSBKS = 3


@dataclass
class LinkControl:
    """
    A link control word: group voice (LCO 0) to `talkgroup`, or unit to
    unit (LCO 3) to `destination`, from `source`, its service options'
    emergency and protected bits.
    """

    lco: int = LCO_GROUP
    source: int = 0
    talkgroup: int = 0
    destination: int = 0
    emergency: bool = False
    protected: bool = False
    mfid: int = 0
    # The service options' other bits (duplex, mode, priority)
    options: int = 0

    def to_int(self) -> int:
        """The 72 bits of the word."""
        svc = (self.emergency << 7) | (self.protected << 6) \
            | (self.options & 0x3F)
        word = (self.lco & 0x3F) << 64 | (self.mfid << 56) | (svc << 48)
        if self.lco == LCO_GROUP:
            word |= (self.talkgroup & 0xFFFF) << 24
        else:
            word |= (self.destination & 0xFFFFFF) << 24
        return word | (self.source & 0xFFFFFF)

    @classmethod
    def from_int(cls, word: int) -> "LinkControl":
        lco = (word >> 64) & 0x3F
        svc = (word >> 48) & 0xFF
        lc = cls(lco=lco, mfid=(word >> 56) & 0xFF, source=word & 0xFFFFFF,
                 emergency=bool(svc & 0x80), protected=bool(svc & 0x40),
                 options=svc & 0x3F)
        if lco == LCO_GROUP:
            lc.talkgroup = (word >> 24) & 0xFFFF
        else:
            lc.destination = (word >> 24) & 0xFFFFFF
        return lc


@dataclass
class CallTermination:
    """
    The Call Termination/Cancellation link control word (LCO 0x0F, implicit
    MFID) a trunked voice channel sends in a TDULC as the call ends: its
    first octet the LCF, five reserved octets, the unit released (24 bits).
    """

    target: int = 0

    def to_int(self) -> int:
        """The 72 bits of the word."""
        lcf = LCF_IMPLICIT_MFID | LCO_CALL_TERMINATION
        return (lcf << 64) | (self.target & 0xFFFFFF)


@dataclass
class EncryptionSync:
    """The message indicator (72 bits), algorithm ID and key ID."""

    mi: int = 0
    algid: int = ALGID_CLEAR
    kid: int = 0

    def to_int(self) -> int:
        return (self.mi << 24) | (self.algid << 16) | self.kid

    @classmethod
    def from_int(cls, word: int) -> "EncryptionSync":
        return cls(mi=word >> 24, algid=(word >> 16) & 0xFF,
                   kid=word & 0xFFFF)


@dataclass
class Tsbk:
    """A trunking signalling block (AABB-B 5.1): eight octets of arguments."""

    opcode: int
    arguments: int = 0
    mfid: int = 0
    last: bool = True
    protected: bool = False

    def to_int(self) -> int:
        """The 96 bits of the block, its CRC in."""
        word = (self.last << 95) | (self.protected << 94) \
            | ((self.opcode & 0x3F) << 88) | (self.mfid << 80) \
            | ((self.arguments & ((1 << 64) - 1)) << 16)
        return word | p25_fec.crc_ccitt(word >> 16)

    @classmethod
    def from_int(cls, word: int) -> "Tsbk":
        return cls(opcode=(word >> 88) & 0x3F,
                   arguments=(word >> 16) & ((1 << 64) - 1),
                   mfid=(word >> 80) & 0xFF, last=bool(word >> 95),
                   protected=bool((word >> 94) & 1))


# Building ------------------------------------------------------------------

def with_status(data: np.ndarray, status: int | list = SS_TALKAROUND
                ) -> np.ndarray:
    """
    A unit's data bits with nulls to the end of its last microslot and a
    status symbol after every 70: one value for all, or one per microslot.
    """
    slots = -(-len(data) // SS_EVERY)
    padded = np.zeros(slots * SS_EVERY, dtype=np.uint8)
    padded[:len(data)] = data
    values = [status] * slots if np.isscalar(status) else list(status)
    out = []
    for i in range(slots):
        out.append(padded[i * SS_EVERY:(i + 1) * SS_EVERY])
        out.append(fsk4.bits(int(values[i]), 2))
    return np.concatenate(out)


def without_status(bits) -> tuple[np.ndarray, list[int]]:
    """A unit's data bits, and its status symbols' values."""
    bits = np.asarray(bits, dtype=np.uint8)
    keep = np.arange(len(bits)) % MICROSLOT < SS_EVERY
    status = [fsk4.number(bits[i:i + 2])
              for i in range(SS_EVERY, len(bits) - 1, MICROSLOT)]
    return bits[keep], status


def _start(nac: int, duid: int) -> list[np.ndarray]:
    return [FRAME_SYNC_BITS, p25.nid_bits(nac, duid)]


def hdu(nac: int, tgid: int, es: EncryptionSync | None = None, mfid: int = 0,
        status=SS_TALKAROUND) -> np.ndarray:
    """A header data unit."""
    es = es or EncryptionSync()
    word = (es.mi << 48) | (mfid << 40) | (es.algid << 32) | (es.kid << 16) \
        | (tgid & 0xFFFF)
    rs = p25_fec.RS_36_20.encode(p25_fec.to_hexbits(word, 20))
    body = [fsk4.bits(p25_fec.golay18_encode(h), 18) for h in rs]
    return with_status(np.concatenate(_start(nac, p25.HDU) + body), status)


def _hamming_parts(hexbits: list[int]) -> list[np.ndarray]:
    """24 hex-bits, Hamming (10,6) coded, as the six parts of an LDU."""
    coded = np.concatenate([fsk4.bits(p25_fec.HAMMING_10.encode(h), 10)
                            for h in hexbits])
    return [coded[i:i + LC_PART_BITS]
            for i in range(0, len(coded), LC_PART_BITS)]


def _lsd_bits(octets) -> np.ndarray:
    return np.concatenate([fsk4.bits(p25_fec.CYCLIC_16.encode(o), 16)
                           for o in octets])


def _voice(frames) -> list[np.ndarray]:
    frames = list(frames)
    if len(frames) != FRAMES:
        raise ValueError(f"{FRAMES} voice frames, not {len(frames)}")
    return [p25_fec.imbe_encode(u) for u in frames]


def _ldu(nac: int, duid: int, parts: list[np.ndarray], frames, lsd,
         status) -> np.ndarray:
    v = _voice(frames)
    data = _start(nac, duid) + [v[0], v[1]]
    for i in range(6):
        data += [parts[i], v[2 + i]]
    data += [_lsd_bits(lsd), v[8]]
    return with_status(np.concatenate(data), status)


def ldu1(nac: int, lc: LinkControl, frames, lsd=(0, 0),
         status=SS_TALKAROUND) -> np.ndarray:
    """A logical link data unit 1: voice and the link control."""
    rs = p25_fec.RS_24_12.encode(p25_fec.to_hexbits(lc.to_int(), 12))
    return _ldu(nac, p25.LDU1, _hamming_parts(rs), frames, lsd, status)


def ldu2(nac: int, es: EncryptionSync, frames, lsd=(0, 0),
         status=SS_TALKAROUND) -> np.ndarray:
    """A logical link data unit 2: voice and the encryption sync."""
    rs = p25_fec.RS_24_16.encode(p25_fec.to_hexbits(es.to_int(), 16))
    return _ldu(nac, p25.LDU2, _hamming_parts(rs), frames, lsd, status)


def tdu(nac: int, status=SS_TALKAROUND) -> np.ndarray:
    """A terminator data unit: 28 null bits after the NID."""
    data = np.concatenate(_start(nac, p25.TDU) + [np.zeros(28, np.uint8)])
    return with_status(data, status)


def tdulc(nac: int, lc: LinkControl | CallTermination,
          status=SS_TALKAROUND) -> np.ndarray:
    """A terminator data unit with a link control word."""
    rs = p25_fec.RS_24_12.encode(p25_fec.to_hexbits(lc.to_int(), 12))
    body = [fsk4.bits(p25_fec.GOLAY_24.encode((rs[i] << 6) | rs[i + 1]), 24)
            for i in range(0, 24, 2)]
    return with_status(np.concatenate(_start(nac, p25.TDULC) + body), status)


def _trellis_block(word: int, octets: int = TSBK_OCTETS) -> np.ndarray:
    dibits = [(word >> (2 * (4 * octets - 1 - i))) & 3
              for i in range(4 * octets)]
    coded = p25_fec.interleave(p25_fec.trellis_half_encode(dibits))
    return np.array([(d >> s) & 1 for d in coded for s in (1, 0)],
                    dtype=np.uint8)


def tsdu(nac: int, blocks: list[Tsbk], status=SS_TALKAROUND) -> np.ndarray:
    """A trunking signalling data unit of one to three TSBKs."""
    if not 1 <= len(blocks) <= MAX_TSBKS:
        raise ValueError(f"1 to {MAX_TSBKS} TSBKs, not {len(blocks)}")
    body = []
    for i, b in enumerate(blocks):
        b = Tsbk(**{**asdict(b), "last": i == len(blocks) - 1})
        body.append(_trellis_block(b.to_int()))
    return with_status(np.concatenate(_start(nac, p25.TSDU) + body), status)


def frames(pattern: str = "silence") -> list[tuple]:
    """
    Nine fixed IMBE frames, u_0 to u_7: the silence or the 1011 Hz tone of
    TIA-102.BAAB-B 4.6, the LSB of u_7 taking turns as it has them.
    """
    base = {"silence": p25_fec.IMBE_SILENCE, "tone": p25_fec.IMBE_TONE}
    u = base[pattern]
    return [u[:7] + ((u[7] & ~1) | ((u[7] + i) & 1),) for i in range(FRAMES)]


@dataclass
class Call:
    """
    A voice call to build: from `source` to `talkgroup`, or unit to unit to
    `destination`; its emergency bit, its encryption (algid, kid, mi: the
    voice is sent as given, encrypted or not), low speed data, how many
    LDUs, a TSDU after some of them, and how it ends.
    """

    nac: int = 0x293
    source: int = 1
    talkgroup: int = 1
    destination: int | None = None
    emergency: bool = False
    algid: int = ALGID_CLEAR
    kid: int = 0
    mi: int = 0
    lsd: tuple = (0, 0, 0, 0)
    ldus: int = 6
    tsbk_after: tuple = ()
    tsbk: Tsbk = field(default_factory=lambda: Tsbk(opcode=0x00))
    terminator: str = "tdu"
    voice: str = "silence"
    status: int = SS_TALKAROUND

    @property
    def link_control(self) -> LinkControl:
        unit = self.destination is not None
        return LinkControl(
            lco=LCO_UNIT if unit else LCO_GROUP, source=self.source,
            talkgroup=0 if unit else self.talkgroup,
            destination=self.destination or 0, emergency=self.emergency,
            protected=self.algid != ALGID_CLEAR)

    @property
    def encryption(self) -> EncryptionSync:
        return EncryptionSync(self.mi, self.algid, self.kid)

    def units(self) -> list[np.ndarray]:
        """The call's data units, header to terminator."""
        f = frames(self.voice)
        lc = self.link_control
        tg = 0 if self.destination is not None else self.talkgroup
        out = [hdu(self.nac, tg, self.encryption, status=self.status)]
        for i in range(self.ldus):
            if i % 2 == 0:
                out.append(ldu1(self.nac, lc, f, self.lsd[:2], self.status))
            else:
                out.append(ldu2(self.nac, self.encryption, f, self.lsd[2:],
                                self.status))
            if i + 1 in self.tsbk_after:
                out.append(tsdu(self.nac, [self.tsbk], self.status))
        if self.terminator == "tdulc":
            out.append(tdulc(self.nac, lc, self.status))
        elif self.terminator == "tdu":
            out.append(tdu(self.nac, self.status))
        else:
            raise ValueError(f"terminator {self.terminator!r}: tdu or tdulc")
        return out

    def symbols(self, preamble: np.ndarray | None = None) -> np.ndarray:
        """The call as symbols, after a preamble if given."""
        parts = [] if preamble is None else [np.asarray(preamble, np.int8)]
        parts += [fsk4.bits_to_symbols(u) for u in self.units()]
        return np.concatenate(parts).astype(np.int8)


# Reading -------------------------------------------------------------------

# Data bits of each unit, status symbols left out, up to the last field
# (a TSDU's is per block)
_DATA_BITS = {p25.HDU: 112 + 648, p25.LDU1: 1680, p25.LDU2: 1680,
              p25.TDU: 112, p25.TDULC: 112 + 288}
TSDU_BLOCK_BITS = 196


def unit_bits(duid: int, blocks: int = 1) -> int:
    """Bits a data unit takes on the air, status symbols in."""
    data = _DATA_BITS.get(duid, 112 + blocks * TSDU_BLOCK_BITS)
    return -(-data // SS_EVERY) * MICROSLOT


def _hamming_read(parts: list[np.ndarray]) -> tuple[list[int], int]:
    coded = np.concatenate(parts)
    out, total = [], 0
    for i in range(0, len(coded), 10):
        h, e = p25_fec.HAMMING_10.decode(fsk4.number(coded[i:i + 10]))
        out.append(h)
        total = -1 if e < 0 or total < 0 else total + e
    return out, total


def _voice_read(data: np.ndarray, starts: list[int]):
    frames_, total = [], 0
    for s in starts:
        u, e = p25_fec.imbe_decode(data[s:s + IMBE_BITS])
        frames_.append(u)
        total = -1 if e < 0 or total < 0 else total + e
    return frames_, total


# Where the parts of a voice unit start, status symbols left out: the
# frame sync and NID, two voice frames, then six times a part of the link
# control or encryption sync and a frame, the low speed data, a frame
_PART_STEP = LC_PART_BITS + IMBE_BITS
_PARTS = [400 + i * _PART_STEP for i in range(6)]
_LSD = 400 + 6 * _PART_STEP
_V = [112, 256] + [p + LC_PART_BITS for p in _PARTS] + [_LSD + LSD_BITS]


def parse_unit(bits) -> dict:
    """
    Read one data unit from its bits (status symbols in): NAC, DUID and
    name, the NID's bit errors, the status symbols, and what it carries
    with each code checked. Voice units give their frames (u_0 to u_7),
    their link control or encryption sync, and low speed data; `errors`
    counts the bits corrected, -1 when a word couldn't be, and `ok` says
    every check passed.
    """
    data, status = without_status(bits)
    nid = data[48:112]
    nac, duid = fsk4.number(nid[:12]), fsk4.number(nid[12:16])
    out = {"nac": nac, "duid": duid,
           "name": p25.DUIDS.get(duid, f"0x{duid:X}"),
           "nid_errors": p25.nid_errors(nid), "status": status}
    if duid == p25.HDU:
        words = [p25_fec.golay18_decode(fsk4.number(data[i:i + 18]))
                 for i in range(112, 112 + 648, 18)]
        hexbits = [w for w, _ in words]
        rs_ok = p25_fec.RS_36_20.check(hexbits)
        word = p25_fec.from_hexbits(hexbits[:20])
        out.update(mi=word >> 48, mfid=(word >> 40) & 0xFF,
                   algid=(word >> 32) & 0xFF, kid=(word >> 16) & 0xFFFF,
                   tgid=word & 0xFFFF, rs_ok=rs_ok,
                   errors=_sum(e for _, e in words))
    elif duid in (p25.LDU1, p25.LDU2):
        voice, verr = _voice_read(data, _V)
        hexbits, herr = _hamming_read([data[p:p + LC_PART_BITS]
                                       for p in _PARTS])
        lsd = []
        lerr = 0
        for i in (0, 16):
            o, e = p25_fec.CYCLIC_16.decode(
                fsk4.number(data[_LSD + i:_LSD + i + 16]))
            lsd.append(o)
            lerr = -1 if e < 0 or lerr < 0 else lerr + e
        out.update(frames=voice, lsd=lsd)
        if duid == p25.LDU1:
            out["rs_ok"] = p25_fec.RS_24_12.check(hexbits)
            out["lc"] = asdict(LinkControl.from_int(
                p25_fec.from_hexbits(hexbits[:12])))
        else:
            words = hexbits[:24]
            out["rs_ok"] = p25_fec.RS_24_16.check(words)
            out["es"] = asdict(EncryptionSync.from_int(
                p25_fec.from_hexbits(words[:16])))
        out["errors"] = _sum([verr, herr, lerr])
    elif duid == p25.TDULC:
        hexbits, errs = [], []
        for i in range(112, 400, 24):
            d, e = p25_fec.GOLAY_24.decode(fsk4.number(data[i:i + 24]))
            hexbits += [d >> 6, d & 63]
            errs.append(e)
        out["rs_ok"] = p25_fec.RS_24_12.check(hexbits)
        word = p25_fec.from_hexbits(hexbits[:12])
        out["lc"] = asdict(LinkControl.from_int(word))
        out["lcf"] = word >> 64
        out["errors"] = _sum(errs)
    elif duid == p25.TSDU:
        blocks, errs = [], []
        at = 112
        while at + TSDU_BLOCK_BITS <= len(data):
            coded = data[at:at + TSDU_BLOCK_BITS]
            dibits = [int(coded[i]) << 1 | int(coded[i + 1])
                      for i in range(0, TSDU_BLOCK_BITS, 2)]
            got, e = p25_fec.trellis_half_decode(
                p25_fec.deinterleave(dibits))
            word = 0
            for d in got:
                word = (word << 2) | d
            t = Tsbk.from_int(word)
            crc_ok = p25_fec.crc_ccitt(word >> 16) == word & 0xFFFF
            blocks.append({**asdict(t), "crc_ok": crc_ok})
            errs.append(e)
            at += TSDU_BLOCK_BITS
            if t.last:
                break
        out["tsbks"] = blocks
        out["rs_ok"] = all(b["crc_ok"] for b in blocks)
        out["errors"] = _sum(errs)
    else:
        out["rs_ok"], out["errors"] = True, 0
    out["ok"] = out["nid_errors"] == 0 and out["rs_ok"] \
        and out["errors"] >= 0
    return out


def _sum(values) -> int:
    total = 0
    for v in values:
        if v < 0:
            return -1
        total += v
    return total


def parse_symbols(symbols) -> list[dict]:
    """
    Read the data units of a stream of symbols: each frame sync, the NID
    after it, and as many bits as its DUID says (a TSDU block by block).
    """
    symbols = np.asarray(symbols)
    sync = fsk4.bits_to_symbols(FRAME_SYNC_BITS)
    out = []
    i = 0
    n = len(symbols)
    while i + 57 <= n:
        if not np.array_equal(symbols[i:i + 24], sync):
            i += 1
            continue
        head = fsk4.symbols_to_bits(symbols[i:i + 57])
        duid = fsk4.number(without_status(head)[0][60:64])
        length = unit_bits(duid, MAX_TSBKS if duid == p25.TSDU else 1) // 2
        unit = fsk4.symbols_to_bits(symbols[i:min(n, i + length)])
        parsed = parse_unit(unit)
        if duid == p25.TSDU:
            length = unit_bits(duid, len(parsed["tsbks"])) // 2
        parsed["symbol"] = i
        out.append(parsed)
        i += length
    return out
