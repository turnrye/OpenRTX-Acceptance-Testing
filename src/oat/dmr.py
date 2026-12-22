# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
DMR on the air (ETSI TS 102 361-1): what a radio transmits, measured from an
SDR capture, and calls the simulated bench sends.

A transmission is a train of 27.5 ms bursts of 132 symbols, one every 60 ms
in one TDMA slot. Each burst has a 48-bit sync, or an embedded signalling
field, in its middle. A data burst carries a 20-bit slot type around its
sync: the colour code and the data type (1 the voice link control header,
2 the terminator), and 196 bits of BPTC(196,96) coded information around
that: for a header or terminator, the 72-bit full link control (FLCO, the
destination and the source) and its Reed-Solomon parity. A voice burst A
carries a voice sync; bursts B to F an embedded signalling field (EMB)
with the colour code, around a fragment of the embedded link control. A
repeater's downlink fills both slots and puts a 2.5 ms CACH before each
burst, whose TACT names the burst's timeslot.

The measurement here reads what the bench needs of one transmission: the
sync kind, colour codes, the link control's fields, how many voice
superframes went out, the burst period and the deviation (outer symbols
nominally +-1944 Hz, inner +-648 Hz, root raised cosine alpha 0.2); it
doesn't check the FEC. oat.dmr_calls decodes a capture's two timeslots
with the FEC checked. The encoder sends every field with its FEC and CRC
(oat.dmr_fec), so a real radio takes what it generates: voice calls with
embedded LC, talker alias and GPS Info, CSBKs, data packets, on either
timeslot, as a mobile or a repeater sends them.
"""

from dataclasses import asdict, dataclass, field

import numpy as np

from oat import dmr_fec, dmr_pdu, fsk4
from oat.analysis import occupied_bandwidth, to_analysis_rate

NOMINAL_OUTER_HZ = 1944.0
RRC_ALPHA = 0.2
BURST_SYMBOLS = 132
BURST_BITS = 2 * BURST_SYMBOLS
# Symbol index of the sync in a burst
SYNC_AT = 54
SYNC_SYMBOLS = 24
# One slot of a TDMA pair is used: a burst every two slots of 30 ms
BURST_PERIOD_S = 0.06
# Voice bursts per superframe, A to F
SUPERFRAME_BURSTS = 6
# How far a burst may sit off its 60 ms grid, in symbols
GRID_SYMBOLS = 2

# Sync words (table 9.2): base station and mobile sourced, and the two
# timeslots of TDMA direct mode, each for voice and for data
SYNCS = {
    "bs_voice": 0x755FD7DF75F7, "bs_data": 0xDFF57D75DF5D,
    "ms_voice": 0x7F7D5DD57DFD, "ms_data": 0xD5D7F77FD757,
    "ts1_voice": 0x5D577F7757FF, "ts1_data": 0xF7FDD5DDFD55,
    "ts2_voice": 0x7DFFD5F55D5F, "ts2_data": 0xD7557F5FF7F5,
}
SYNC_PATTERNS = {name: fsk4.sync_symbols(value)
                 for name, value in SYNCS.items()}
# Each voice sync is its data sync with every symbol negated: read upside
# down, one is the other
COMPLEMENT = {f"{family}_{a}": f"{family}_{b}"
              for family in ("bs", "ms", "ts1", "ts2")
              for a, b in (("voice", "data"), ("data", "voice"))}
# Data types of the slot type (table 6.11)
DATA_TYPES = {0: "pi_header", 1: "voice_lc_header", 2: "terminator_lc",
              3: "csbk", 4: "mbc_header", 5: "mbc_continuation",
              6: "data_header", 7: "rate_1_2_data", 8: "rate_3_4_data",
              9: "idle", 10: "rate_1_data"}
VOICE_LC_HEADER = 1
TERMINATOR_LC = 2
CSBK = 3
DATA_HEADER = 6
RATE_1_2_DATA = 7
IDLE = 9
# Full link control opcodes (FLCO) of a voice call
FLCO_GROUP = 0
FLCO_PRIVATE = 3
# The data bits of BPTC(196,96), deinterleaved: (first, last) of each row
BPTC_DATA = ((4, 12), (16, 27), (31, 42), (46, 57), (61, 72), (76, 87),
             (91, 102), (106, 117), (121, 132))
# Reed-Solomon parity masks of the link control (table B.21)
RS_MASK = {VOICE_LC_HEADER: 0x969696, TERMINATOR_LC: 0x999999}
# A timeslot: 2.5 ms of CACH or guard and a 27.5 ms burst
SLOT_SYMBOLS = 144
CACH_SYMBOLS = 12
CACH_BITS = 24
# Where the TACT's AT, TC, LCSS(1,0) and Hamming parity H(2,1,0) sit in a
# CACH as sent (figure B.9); the 17 payload bits fill the rest in order
CACH_TACT_AT = np.array([0, 4, 8, 12, 14, 18, 22])
CACH_PAYLOAD_AT = np.array([i for i in range(CACH_BITS)
                            if i not in CACH_TACT_AT])
# LC start/stop (table 9.20)
LCSS_SINGLE, LCSS_FIRST, LCSS_LAST, LCSS_CONTINUATION = 0, 1, 2, 3
# Of voice bursts B to F: an embedded LC in four fragments, then the Null
# embedded message (7.1.3.2)
EMBEDDED_LCSS = (LCSS_FIRST, LCSS_CONTINUATION, LCSS_CONTINUATION,
                 LCSS_LAST, LCSS_SINGLE)
EMBEDDED_FRAGMENT_BITS = 32
# A Short LC over four CACHs
SHORT_LC_LCSS = (LCSS_FIRST, LCSS_CONTINUATION, LCSS_CONTINUATION,
                 LCSS_LAST)
# The idle message's information bits, I(95) first (table D.2)
IDLE_FILL = bytes.fromhex("ff83df1732094ed1e7cd8a91")
# Voice payload bits the encoder sends: a fixed pseudo-random pattern, so
# the signal has no long runs of one symbol
_VOICE_BITS = np.random.default_rng(0x0D3A).integers(0, 2, 216,
                                                      dtype=np.uint8)


# Coding ---------------------------------------------------------------------

def bptc_interleave(matrix: np.ndarray) -> np.ndarray:
    """The 196 bits as sent, from the 196 in matrix order (B.1.1)."""
    out = np.empty(196, dtype=np.uint8)
    for i in range(196):
        out[(i * 181) % 196] = matrix[i]
    return out


def bptc_deinterleave(sent: np.ndarray) -> np.ndarray:
    """The 196 bits in matrix order, from the 196 as sent."""
    return np.array([sent[(i * 181) % 196] for i in range(196)],
                    dtype=np.uint8)


def bptc_data(sent: np.ndarray) -> np.ndarray:
    """The 96 data bits of a BPTC(196,96) block as sent, uncorrected."""
    matrix = bptc_deinterleave(sent)
    return np.concatenate([matrix[a:b] for a, b in BPTC_DATA])


def bptc_encode(data: np.ndarray) -> np.ndarray:
    """A BPTC(196,96) block as sent, with its Hamming parity."""
    return dmr_fec.bptc_196_96_encode(data)


def link_control(flco: int, source: int, destination: int) -> np.ndarray:
    """The 72 bits of a voice call's full link control."""
    return octet_bits(dmr_pdu.full_lc(
        flco, bytes(1) + destination.to_bytes(3, "big")
        + source.to_bytes(3, "big")))


def parse_link_control(lc: np.ndarray) -> dict:
    """FLCO, feature set, destination and source of a full link control."""
    octets = [fsk4.number(lc[8 * i:8 * i + 8]) for i in range(9)]
    return {"flco": octets[0] & 0x3F, "fid": octets[1],
            "destination_id": (octets[3] << 16) | (octets[4] << 8)
            | octets[5],
            "source_id": (octets[6] << 16) | (octets[7] << 8) | octets[8]}


def octet_bits(octets: bytes) -> np.ndarray:
    """The bits of octets, most significant first."""
    return np.unpackbits(np.frombuffer(bytes(octets), dtype=np.uint8))


def bits_octets(bits) -> bytes:
    """Octets of bits, most significant first."""
    return np.packbits(np.asarray(bits, dtype=np.uint8)).tobytes()


def slot_type_bits(colour_code: int, data_type: int) -> np.ndarray:
    """The 20-bit slot type: colour code, data type, Golay (20,8) parity."""
    return dmr_fec.GOLAY_20_8.encode(np.concatenate(
        [fsk4.bits(colour_code, 4), fsk4.bits(data_type, 4)]))


def read_slot_type(bits) -> tuple[int, int, int]:
    """Colour code, data type and bits corrected (-1: not correctable)."""
    data, errors = dmr_fec.GOLAY_20_8.decode(bits)
    return fsk4.number(data[:4]), fsk4.number(data[4:]), errors


def emb_bits(colour_code: int, lcss: int, pi: bool = False) -> np.ndarray:
    """The 16-bit EMB: colour code, PI, LCSS, QR (16,7) parity."""
    return dmr_fec.QR_16_7.encode(np.concatenate(
        [fsk4.bits(colour_code, 4), [int(pi)], fsk4.bits(lcss, 2)]))


def read_emb(bits) -> tuple[int, bool, int, int]:
    """Colour code, PI, LCSS and bits corrected (-1: not correctable)."""
    data, errors = dmr_fec.QR_16_7.decode(bits)
    return (fsk4.number(data[:4]), bool(data[4]), fsk4.number(data[5:7]),
            errors)


def tact_bits(at: bool, tc: int, lcss: int) -> np.ndarray:
    """The CACH's 7-bit TACT: AT, TC, LCSS and Hamming (7,4) parity."""
    return dmr_fec.HAMMING_7_4.encode(np.concatenate(
        [[int(at), tc & 1], fsk4.bits(lcss, 2)]))


def read_tact(bits) -> tuple[bool, int, int, int]:
    """AT, TC, LCSS and bits corrected, from a TACT."""
    data, errors = dmr_fec.HAMMING_7_4.decode(bits)
    return bool(data[0]), int(data[1]), fsk4.number(data[2:]), errors


def cach_bits(tact: np.ndarray, payload: np.ndarray) -> np.ndarray:
    """The 24 CACH bits as sent: TACT spread over the payload (B.4.1)."""
    out = np.empty(CACH_BITS, dtype=np.uint8)
    out[CACH_TACT_AT] = tact
    out[CACH_PAYLOAD_AT] = payload
    return out


def split_cach(bits) -> tuple[np.ndarray, np.ndarray]:
    """The TACT and the 17 payload bits of a CACH as sent."""
    bits = np.asarray(bits, dtype=np.uint8)
    return bits[CACH_TACT_AT], bits[CACH_PAYLOAD_AT]


def lc_info(lc: bytes, data_type: int) -> np.ndarray:
    """
    The 96 information bits of a voice LC header or terminator: the LC and
    its Reed-Solomon (12,9) parity, masked for the data type (B.3.12).
    """
    parity = int.from_bytes(dmr_fec.rs_12_9_parity(lc), "big") \
        ^ RS_MASK[data_type]
    return octet_bits(bytes(lc) + parity.to_bytes(3, "big"))


def read_lc_info(info, data_type: int) -> tuple[bytes, int]:
    """The LC of a header or terminator's 96 bits, and octets corrected."""
    octets = bytearray(bits_octets(info))
    parity = int.from_bytes(octets[9:], "big") ^ RS_MASK[data_type]
    octets[9:] = parity.to_bytes(3, "big")
    return dmr_fec.rs_12_9_decode(bytes(octets))


def data_burst(sync: str, colour_code: int, data_type: int,
               info: np.ndarray) -> np.ndarray:
    """The 264 bits of a data burst around 196 BPTC bits as sent."""
    slot_type = slot_type_bits(colour_code, data_type)
    return np.concatenate([info[:98], slot_type[:10],
                           fsk4.bits(SYNCS[sync], 48), slot_type[10:],
                           info[98:]])


def info_burst(sync: str, colour_code: int, data_type: int,
               octets: bytes) -> np.ndarray:
    """A data burst carrying 12 octets in BPTC(196,96)."""
    return data_burst(sync, colour_code, data_type,
                      bptc_encode(octet_bits(octets)))


def voice_burst(index: int, family: str, colour_code: int,
                fragment: np.ndarray | None = None,
                lcss: int | None = None) -> np.ndarray:
    """
    The 264 bits of voice burst A (index 0, a voice sync) to F: an EMB
    with the colour code and `lcss`, around a 32-bit embedded `fragment`.
    By default B to E carry the four fragments of an embedded LC (LCSS
    first, continuation, continuation, last) and F the Null embedded
    message (D.1), as inbound and direct mode have it (7.1.3.2).
    """
    if index == 0:
        middle = fsk4.bits(SYNCS[f"{family}_voice"], 48)
    else:
        if lcss is None:
            lcss = EMBEDDED_LCSS[index - 1]
        if fragment is None:
            fragment = np.zeros(EMBEDDED_FRAGMENT_BITS, dtype=np.uint8)
        emb = emb_bits(colour_code, lcss)
        middle = np.concatenate([emb[:8], fragment, emb[8:]])
    return np.concatenate([_VOICE_BITS[:108], middle, _VOICE_BITS[108:]])


def superframe(family: str, colour_code: int, embedded: bytes
               ) -> list[np.ndarray]:
    """Voice bursts A to F, B to E carrying an embedded LC (9 octets)."""
    sent = dmr_fec.embedded_lc_encode(octet_bits(embedded))
    frags = sent.reshape(4, EMBEDDED_FRAGMENT_BITS)
    return [voice_burst(0, family, colour_code)] + [
        voice_burst(i, family, colour_code, frags[i - 1])
        for i in range(1, 5)] + [voice_burst(5, family, colour_code)]


def voice_call_bits(lc: bytes, colour_code: int = 1, superframes: int = 3,
                    family: str = "ms", headers: int = 3,
                    embedded: list[bytes] | None = None,
                    terminator: bool = True) -> list[np.ndarray]:
    """
    The bursts (264 bits each) of a voice call with link control `lc`:
    `headers` voice LC headers, `superframes` of voice, each embedding
    the next of `embedded` in turn (the call's LC by default), and the
    terminator with LC.
    """
    embedded = embedded or [lc]
    sync = f"{family}_data"
    bursts = [info_burst(sync, colour_code, VOICE_LC_HEADER,
                         bits_octets(lc_info(lc, VOICE_LC_HEADER)))] * headers
    for i in range(superframes):
        bursts += superframe(family, colour_code, embedded[i % len(embedded)])
    if terminator:
        bursts.append(info_burst(sync, colour_code, TERMINATOR_LC,
                                 bits_octets(lc_info(lc, TERMINATOR_LC))))
    return bursts


def csbk_bits(block: bytes, colour_code: int = 1, family: str = "ms",
              repeat: int = 1) -> list[np.ndarray]:
    """A CSBK's bursts (10 octets, oat.dmr_pdu), sent `repeat` times."""
    burst = info_burst(f"{family}_data", colour_code, CSBK,
                       dmr_pdu.csbk_octets(block))
    return [burst] * repeat


def data_bits(header: bytes, blocks: list[bytes], colour_code: int = 1,
              family: str = "ms") -> list[np.ndarray]:
    """A data header (10 octets) and its rate 1/2 blocks (12 octets)."""
    sync = f"{family}_data"
    return [info_burst(sync, colour_code, DATA_HEADER,
                       dmr_pdu.data_header_octets(header))] + [
        info_burst(sync, colour_code, RATE_1_2_DATA, b) for b in blocks]


def data_packet_bits(header: bytes, blocks: list[bytes], colour_code: int = 1,
                     family: str = "ms", preambles: int = 0
                     ) -> list[np.ndarray]:
    """
    A data packet as a radio sends it: `preambles` Pre_CSBKs (TS 102 361-2
    clause 7.1.2.3) from the header's source to its destination, each
    counting the bursts still to follow it, then the header and its rate
    1/2 blocks (data_bits).
    """
    h = dmr_pdu.parse_data_header(header)
    follow = preambles + len(blocks)
    pre = [info_burst(f"{family}_data", colour_code, CSBK,
                      dmr_pdu.csbk_octets(dmr_pdu.pre_csbk(
                          h["source_id"], h["destination_id"], follow - i,
                          data=True, group=h["group"])))
           for i in range(preambles)]
    return pre + data_bits(header, blocks, colour_code, family)


def idle_bits(colour_code: int = 1, family: str = "bs") -> np.ndarray:
    """An idle burst: the pseudo-random fill of D.2."""
    return info_burst(f"{family}_data", colour_code, IDLE, IDLE_FILL)


def call_bursts(source: int, destination: int, colour_code: int = 1,
                group: bool = True, superframes: int = 3,
                family: str = "ms", headers: int = 3,
                talker_alias: str | None = None,
                alias_format: str = "utf8",
                gps: tuple[float, float] | None = None) -> list[np.ndarray]:
    """
    The bursts of a voice call, as symbols: link control headers,
    superframes of voice and a terminator with the link control. The
    superframes embed in turn the call's LC, then the talker alias's LCs
    (header and blocks) and GPS Info, (latitude, longitude), when given.
    """
    lc = dmr_pdu.voice_lc(source, destination, group)
    embedded = [lc]
    if talker_alias is not None:
        embedded += dmr_pdu.talker_alias_lcs(talker_alias, alias_format)
    if gps is not None:
        embedded.append(dmr_pdu.gps_lc(*gps))
    bits = voice_call_bits(lc, colour_code, superframes, family, headers,
                           embedded)
    return [fsk4.bits_to_symbols(b) for b in bits]


def call_iq(bursts: list[np.ndarray], rate: float, offset_hz: float = 0.0,
            outer_deviation_hz: float = NOMINAL_OUTER_HZ) -> np.ndarray:
    """A call's bursts on the air, one every BURST_PERIOD_S."""
    period = int(BURST_PERIOD_S * fsk4.BASEBAND_RATE)
    length = BURST_SYMBOLS * fsk4.SAMPLES_PER_SYMBOL
    total = period * len(bursts) + period
    dev = np.zeros(total)
    starts = []
    for i, symbols in enumerate(bursts):
        s = i * period + period // 2
        burst = fsk4.deviation(symbols, outer_deviation_hz, "rrc", RRC_ALPHA)
        dev[s:s + len(burst)] = burst[:total - s]
        starts.append(s)
    env = fsk4.burst_envelope(starts, length, total)
    return fsk4.to_iq(dev, rate, offset_hz, env)


def _symbols(burst) -> np.ndarray:
    """A burst as symbols, given as 264 bits or 132 symbols."""
    burst = np.asarray(burst)
    return fsk4.bits_to_symbols(burst) if len(burst) == BURST_BITS \
        else burst.astype(np.int8)


def tdma_iq(slots: tuple[list, list], rate: float, offset_hz: float = 0.0,
            outer_deviation_hz: float = NOMINAL_OUTER_HZ,
            downlink: bool = False, colour_code: int = 1) -> np.ndarray:
    """
    Two timeslots on the air: slots[0] for TS1 and slots[1] for TS2, each
    a list of bursts (bits or symbols) or None, one per 60 ms frame, TS1
    then TS2 every frame. As mobiles send them (direct mode, or inbound),
    each burst is keyed on its own in the middle of its 30 ms slot. As a
    repeater sends them (downlink), the carrier is up throughout: a CACH
    before every burst, its TACT naming the burst's timeslot, its payload
    the Null Short LC, and an idle burst on colour code `colour_code`
    where a slot has none.
    """
    frames = max(len(slots[0]), len(slots[1]))
    slot = SLOT_SYMBOLS * fsk4.SAMPLES_PER_SYMBOL
    pairs = [(f, s) for f in range(frames) for s in (0, 1)]

    def burst_at(f: int, s: int):
        return slots[s][f] if f < len(slots[s]) else None

    if downlink:
        null = dmr_fec.short_lc_encode(np.zeros(28, dtype=np.uint8))
        payloads = null.reshape(4, 17)
        symbols = []
        for n, (f, s) in enumerate(pairs):
            busy = burst_at(f, s) is not None
            lcss = SHORT_LC_LCSS[n % 4]
            symbols.append(fsk4.bits_to_symbols(cach_bits(
                tact_bits(busy, s, lcss), payloads[n % 4])))
            b = burst_at(f, s)
            symbols.append(_symbols(b) if b is not None
                           else fsk4.bits_to_symbols(
                               idle_bits(colour_code, "bs")))
        # A slot of carrier either side
        lead = np.zeros(slot)
        dev = fsk4.deviation(np.concatenate(symbols), outer_deviation_hz,
                             "rrc", RRC_ALPHA)
        dev = np.concatenate([lead, dev, lead])
        env = fsk4.burst_envelope([slot], len(dev) - 2 * slot, len(dev))
        return fsk4.to_iq(dev, rate, offset_hz, env)

    total = slot * (len(pairs) + 2)
    length = BURST_SYMBOLS * fsk4.SAMPLES_PER_SYMBOL
    dev = np.zeros(total)
    starts = []
    for n, (f, s) in enumerate(pairs):
        b = burst_at(f, s)
        if b is None:
            continue
        start = (n + 1) * slot + (slot - length) // 2
        burst = fsk4.deviation(_symbols(b), outer_deviation_hz, "rrc",
                               RRC_ALPHA)
        dev[start:start + len(burst)] += burst[:total - start]
        starts.append(start)
    env = fsk4.burst_envelope(starts, length, total)
    return fsk4.to_iq(dev, rate, offset_hz, env)


# Measurement ----------------------------------------------------------------

@dataclass
class DmrBurst:
    """A burst found by its sync."""

    sync: str
    start_s: float
    colour_code: int = -1  # data bursts only
    data_type: int = -1  # data bursts only


@dataclass
class DmrMeasurement:
    """Measurements of one DMR transmission."""

    start_s: float
    duration_s: float
    carrier_offset_hz: float
    outer_deviation_hz: float
    inner_deviation_hz: float
    deviation_ratio: float
    polarity: str  # normal, or inverted
    sync_family: str  # ms, bs, ts1 or ts2: the kind of most syncs found
    bursts: int  # bursts with a sync
    voice_syncs: int  # voice bursts A: one per 360 ms superframe
    lc_headers: int
    terminators: int
    colour_codes: list[int]
    lc_found: bool
    flco: int
    group_call: bool
    source_id: int
    destination_id: int
    burst_period_s: float  # median time between bursts in a row
    occupied_bandwidth_hz: float
    power_db: float
    baseband: np.ndarray = field(default=None, repr=False)
    carrier: np.ndarray = field(default=None, repr=False)

    def as_dict(self) -> dict:
        """Plain dictionary, for reports: without the signals."""
        d = asdict(self)
        del d["baseband"], d["carrier"]
        return d


@dataclass
class _Reading:
    """A transmission's bursts, read one way up."""

    bursts: list[DmrBurst]
    values: list[np.ndarray]  # each burst's symbol values, centred, in Hz
    centres: list[float]  # each burst's level centre, in Hz as received
    decided: list[np.ndarray]  # each burst's symbols
    lcs: list[tuple[int, dict]]  # (data type, link control) of LC bursts

    def score(self) -> int:
        """How well the reading makes a call: its LC bursts."""
        return len(self.lcs)


def _read_bursts(mf: np.ndarray, syncs: list, sign: int,
                 start_s: float) -> _Reading:
    """
    The bursts around each sync, read with polarity `sign`: a sync found
    the other way up is its complement.
    """
    reading = _Reading([], [], [], [], [])
    for s in syncs:
        name = s.name if s.sign == sign else COMPLEMENT[s.name]
        first = s.instant - SYNC_AT * fsk4.SAMPLES_PER_SYMBOL
        values = sign * fsk4.read_symbols(mf, first, BURST_SYMBOLS)
        if np.any(np.isnan(values)):
            continue
        pattern = SYNC_PATTERNS[name].astype(float)
        centre, scale = fsk4.fit_levels(
            values[SYNC_AT:SYNC_AT + SYNC_SYMBOLS], pattern)
        if scale <= 0:
            continue
        decided = fsk4.decide(values, centre, scale)
        reading.values.append(values - centre)
        reading.centres.append(sign * centre)
        reading.decided.append(decided)
        burst = DmrBurst(name, start_s + first / fsk4.BASEBAND_RATE)
        if name.endswith("_data"):
            b = fsk4.symbols_to_bits(decided)
            slot_type = np.concatenate([b[98:108], b[156:166]])
            burst.colour_code = fsk4.number(slot_type[:4])
            burst.data_type = fsk4.number(slot_type[4:8])
            if burst.data_type in (VOICE_LC_HEADER, TERMINATOR_LC):
                data = bptc_data(np.concatenate([b[:98], b[166:]]))
                reading.lcs.append((burst.data_type,
                                    parse_link_control(data[:72])))
        reading.bursts.append(burst)
    return reading


def _on_grid(reading: _Reading) -> _Reading:
    """
    The bursts of the sync family most found, on its burst grid: one every
    BURST_PERIOD_S from the first, within GRID_SYMBOLS. A sync matched by
    chance inside a burst's payload falls off the grid, or is of another
    family.
    """
    names = [b.sync.split("_")[0] for b in reading.bursts]
    if not names:
        return reading
    family = max(set(names), key=names.count)
    first = next(b.start_s for b in reading.bursts
                 if b.sync.startswith(family + "_"))
    slack = GRID_SYMBOLS / fsk4.SYMBOL_RATE
    kept = _Reading([], [], [], [], [])
    lcs = iter(reading.lcs)
    for i, b in enumerate(reading.bursts):
        lc = next(lcs) if b.data_type in (VOICE_LC_HEADER,
                                          TERMINATOR_LC) else None
        slots = (b.start_s - first) / BURST_PERIOD_S
        off = abs(slots - round(slots)) * BURST_PERIOD_S
        if not b.sync.startswith(family + "_") or off > slack:
            continue
        kept.bursts.append(b)
        kept.values.append(reading.values[i])
        kept.decided.append(reading.decided[i])
        kept.centres.append(reading.centres[i])
        if lc is not None:
            kept.lcs.append(lc)
    return kept


def _majority_lc(lcs: list[tuple[int, dict]]) -> dict | None:
    """
    The link control most bursts carry: the headers and the terminator
    repeat it, so one burst read wrong, as at key-up, is outvoted.
    """
    if not lcs:
        return None
    keys = [tuple(sorted(lc.items())) for _, lc in lcs]
    return dict(max(set(keys), key=keys.count))


def measure_dmr(iq: np.ndarray, rate: float, start: int, stop: int,
                nominal_offset_hz: float) -> DmrMeasurement:
    """
    Measure one DMR transmission, iq[start:stop], near nominal_offset_hz.
    Its polarity is the reading whose data bursts carry link control:
    upside down, every voice sync reads as a data sync.
    """
    ch = fsk4.demodulate(iq, rate, start, stop, nominal_offset_hz)
    mf = fsk4.matched(ch.deviation_hz, RRC_ALPHA)
    syncs = fsk4.find_syncs(mf, SYNC_PATTERNS)
    readings = {sign: _on_grid(_read_bursts(mf, syncs, sign, start / rate))
                for sign in (1, -1)}
    sign = max(readings, key=lambda s: (readings[s].score(), s))
    reading = readings[sign]
    bursts, values_all, decided_all, lcs = (
        reading.bursts, reading.values, reading.decided, reading.lcs)

    outer = inner = float("nan")
    if values_all:
        outer, inner = fsk4.deviation_levels(np.concatenate(values_all),
                                             np.concatenate(decided_all))
    families = [b.sync.split("_")[0] for b in bursts]
    family = max(set(families), key=families.count) if families else ""
    times = np.array([b.start_s for b in bursts])
    gaps = np.diff(times)
    period = float(np.median(gaps[gaps < 2 * BURST_PERIOD_S])) \
        if np.any(gaps < 2 * BURST_PERIOD_S) else float("nan")
    header = _majority_lc(lcs)
    return DmrMeasurement(
        start_s=start / rate,
        duration_s=(stop - start) / rate,
        # The coarse estimate leans with the symbols' mean; the levels
        # fitted to each sync don't
        carrier_offset_hz=ch.carrier_offset_hz + (
            float(np.median(reading.centres)) if reading.centres else 0.0),
        outer_deviation_hz=abs(outer),
        inner_deviation_hz=abs(inner),
        deviation_ratio=abs(outer / inner) if inner else float("nan"),
        polarity="normal" if sign > 0 else "inverted",
        sync_family=family,
        bursts=len(bursts),
        voice_syncs=sum(1 for b in bursts if b.sync.endswith("_voice")),
        lc_headers=sum(1 for b in bursts
                       if b.data_type == VOICE_LC_HEADER),
        terminators=sum(1 for b in bursts if b.data_type == TERMINATOR_LC),
        colour_codes=sorted({b.colour_code for b in bursts
                             if b.colour_code >= 0}),
        lc_found=header is not None,
        flco=header["flco"] if header else -1,
        group_call=bool(header and header["flco"] == FLCO_GROUP),
        source_id=header["source_id"] if header else -1,
        destination_id=header["destination_id"] if header else -1,
        burst_period_s=period,
        occupied_bandwidth_hz=occupied_bandwidth(ch.centred, rate),
        power_db=ch.power_db,
        baseband=ch.deviation_hz,
        carrier=ch.carrier,
    )


def measure_dmr_capture(iq, rate: float, nominal_offset_hz: float,
                        min_duration_s: float = fsk4.MIN_DURATION_S
                        ) -> list[DmrMeasurement]:
    """Measure every DMR transmission in a capture, an array or blocks."""
    iq, rate, offset = to_analysis_rate(iq, rate, nominal_offset_hz)
    results = []
    for a, b in fsk4.find_keyed_spans(iq, rate, offset, min_duration_s):
        m = measure_dmr(iq, rate, a, b, offset)
        m.carrier_offset_hz += nominal_offset_hz - offset
        results.append(m)
    return results
