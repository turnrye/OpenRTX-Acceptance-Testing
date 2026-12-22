# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
What DMR's bursts carry, as octets: the full link controls of a voice call
and of its embedded signalling (ETSI TS 102 361-2 clause 7.1.1: group and
private voice, talker alias, GPS Info), the control signalling blocks
(CSBK, 7.1.2) and the data packets of TS 102 361-1 clauses 8 and 9.2
(unconfirmed, confirmed, response and defined short data headers, rate 1/2
blocks with their message CRC, confirmed ones with their serial number and
CRC-9), and the text messages they carry over IPv4 and UDP: ETSI's
(UTF-16BE on port 5016) and Motorola's TMS (port 4007), laid out as
OpenRTX builds them. Each kind is built from its fields and parsed back
into a dictionary of them, so a test can name what it sends and check what
came back. Motorola's Capacity Plus CSBKs (FID 0x10: channel status, with its
rest channel and busy slots, and the preamble) are parsed too, from the
layout two open decoders agree on.

Octet layouts are the spec's: bit 7 of octet 0 first. The FEC and the CRCs
that guard these octets on the air are oat.dmr_fec's.
"""

import numpy as np

from oat import dmr_fec

# Full link control opcodes (TS 102 361-2 tables 5.4 and 5.6)
FLCO_GROUP = 0
FLCO_PRIVATE = 3
FLCO_TALKER_ALIAS_HEADER = 4
FLCO_TALKER_ALIAS_BLOCKS = (5, 6, 7)
FLCO_GPS_INFO = 8
FLCO_NAMES = {0: "group_voice", 3: "private_voice", 4: "talker_alias_header",
              5: "talker_alias_block_1", 6: "talker_alias_block_2",
              7: "talker_alias_block_3", 8: "gps_info"}

# Talker alias data formats (table 7.25), and the most code units each
# takes: 217 bits over a header and three blocks
TA_FORMATS = {"7bit": 0, "iso8": 1, "utf8": 2, "utf16": 3}
TA_FORMAT_NAMES = {v: k for k, v in TA_FORMATS.items()}
TA_MAX_UNITS = {"7bit": 31, "iso8": 27, "utf8": 27, "utf16": 13}
_TA_HEADER_BITS = 49
_TA_BLOCK_BITS = 56

# Position error (table 7.24)
POSITION_ERRORS = {0: "< 2 m", 1: "< 20 m", 2: "< 200 m", 3: "< 2 km",
                   4: "< 20 km", 5: "<= 200 km", 6: "> 200 km",
                   7: "not known"}

# CSBK opcodes of TS 102 361-2 (tables 5.1, 5.2, 5.5, 7.7, 7.8)
CSBKO_UU_V_REQ = 0x04
CSBKO_UU_ANS_RSP = 0x05
CSBKO_CT_CSBK = 0x07
CSBKO_NACK_RSP = 0x26
CSBKO_BS_DWN_ACT = 0x38
CSBKO_PRE_CSBK = 0x3D
CSBKO_NAMES = {CSBKO_UU_V_REQ: "UU_V_Req", CSBKO_UU_ANS_RSP: "UU_Ans_Rsp",
               CSBKO_CT_CSBK: "CT_CSBK", CSBKO_NACK_RSP: "NACK_Rsp",
               CSBKO_BS_DWN_ACT: "BS_Dwn_Act", CSBKO_PRE_CSBK: "Pre_CSBK"}
# An opcode TS 102 361-2 doesn't define, with the standard feature set: a
# radio that gets it addressed to it answers NACK_Rsp (Feature Not
# Supported, TS 102 361-2 clause 5.2.1.3)
CSBKO_UNDEFINED = 0x3E
# Answer response of UU_Ans_Rsp (TS 102 361-2 table 7.12): proceed
ANSWER_PROCEED = 0x20
# NACK_Rsp reason code (table 7.13): the MS doesn't support the service
REASON_NOT_SUPPORTED = 0x21
# The all-units ID (TS 102 361-1 annex A): ALLMSID
ALL_UNITS = 0xFFFFFF

# Data packet formats (TS 102 361-1 table 9.30) and SAPs (table 9.31)
DPF_UDT = 0
DPF_RESPONSE = 1
DPF_UNCONFIRMED = 2
DPF_CONFIRMED = 3
DPF_DEFINED_SHORT = 13
DPF_RAW_SHORT = 14
DPF_PROPRIETARY = 15
DPF_NAMES = {0: "udt", 1: "response", 2: "unconfirmed", 3: "confirmed",
             13: "defined_short_data", 14: "raw_or_status_short_data",
             15: "proprietary"}
SAP_IP = 4
SAP_PROPRIETARY = 9
SAP_SHORT_DATA = 10
# Defined data formats (table 9.50) the generator writes text in
DD_FORMATS = {"binary": 0x00, "7bit": 0x02, "iso8859-1": 0x03,
              "utf8": 0x12, "utf16be": 0x14}
_DD_CODECS = {0x03: "latin-1", 0x12: "utf-8", 0x13: "utf-16",
              0x14: "utf-16-be", 0x15: "utf-16-le"}
# Octets of user data in an unconfirmed rate 1/2 block, and in a confirmed
# one, whose serial number and CRC-9 take two (figure 8.12)
RATE_1_2_OCTETS = 12
RATE_1_2_CONFIRMED_OCTETS = 10
CONFIRMED_OVERHEAD = 2
CRC32_OCTETS = 4
# The response header's classes (TS 102 361-1 table 8.3), and the type an
# ACK has
RESPONSE_CLASSES = {0: "ack", 1: "nack", 2: "sack"}
RESPONSE_ACK = 0
RESPONSE_NACK = 1
RESPONSE_SACK = 2
ACK_TYPE = 1
# IPv4 over DMR (TS 102 361-3 clause 7.2): radio N is 12.N, the 24-bit ID
# in the low octets, and talkgroup N is 225.N
IP_NET_UNIT = 12
IP_NET_GROUP = 225
IP_HEADER_OCTETS = 20
UDP_HEADER_OCTETS = 8
IP_PROTO_UDP = 17
# The time to live header decompression rebuilds (TS 102 361-3 clause
# 7.2.2.8), as the firmware sends it
IP_TTL = 64
# The text messages' UDP ports: ETSI's (UTF-16 big endian) and Motorola's
# TMS (UTF-16 little endian)
PORT_TEXT = 5016
PORT_TMS = 4007
TEXT_PORTS = {PORT_TEXT: "etsi", PORT_TMS: "tms"}
# A TMS payload, as the firmware builds and reads it (TextMessage.c, from
# the KY4YI specification and DSD-FME): a 16-bit length of what follows
# it; a header octet, 0xA0 for text, bit 0x40 asking for a TMS
# acknowledgement, a low nibble set for an acknowledgement (0xBF); an
# address length and address; extension octets chained by their top bit,
# the first carrying the sequence number; then CR LF and the text
TMS_HEADER_TEXT = 0xA0
TMS_ACK_REQUESTED = 0x40
TMS_HEADER_ACK = 0xBF
TMS_ACK_MASK = 0x0F
TMS_MORE = 0x80
TMS_LAST_EXTENSION = 0x04
TMS_SEQ_LOW_MASK = 0x1F
# Motorola's MNIS proprietary header (see mnis_header)
MNIS_MFID = 0x10
MNIS_SAP = 1
MNIS_FORMAT = 0x02
MNIS_PREFIX_OCTETS = 3
MNIS_APPS = {0x01: "location", 0x11: "lrrp", 0x33: "ars", 0x88: "xcmp"}
MNIS_PORTS = {0x01: 4001, 0x11: 4001, 0x33: 4005}
# ARS PDU types (SDRTrunk's ARSPDUType)
ARS_TYPES = {0x0: "device_registration", 0x1: "device_deregistration",
             0x4: "query", 0x5: "user_registration",
             0x6: "user_deregistration", 0x7: "user_registration_ack",
             0xF: "registration_ack"}


def _id(octets: bytes, at: int) -> int:
    return int.from_bytes(octets[at:at + 3], "big")


def _put_id(value: int) -> bytes:
    return (int(value) & 0xFFFFFF).to_bytes(3, "big")


def _bits(octets: bytes) -> np.ndarray:
    return np.unpackbits(np.frombuffer(bytes(octets), dtype=np.uint8))


def _octets(bits) -> bytes:
    return np.packbits(np.asarray(bits, dtype=np.uint8)).tobytes()


# Full link control ---------------------------------------------------------

def full_lc(flco: int, data: bytes, fid: int = 0, pf: bool = False) -> bytes:
    """A 9-octet full LC: PF, reserved, FLCO, FID and 7 octets of data."""
    if len(data) != 7:
        raise ValueError("a full LC carries 7 octets of data")
    return bytes([(int(pf) << 7) | (flco & 0x3F), fid & 0xFF]) + bytes(data)


def voice_lc(source: int, destination: int, group: bool = True,
             service_options: int = 0) -> bytes:
    """The LC of a group (Grp_V_Ch_Usr) or private (UU_V_Ch_Usr) call."""
    return full_lc(FLCO_GROUP if group else FLCO_PRIVATE,
                   bytes([service_options]) + _put_id(destination)
                   + _put_id(source))


def gps_lc(latitude: float, longitude: float, position_error: int = 2
           ) -> bytes:
    """
    The GPS Info LC (table 7.3): position error, then longitude in steps
    of 360/2^25 and latitude in steps of 180/2^24 degrees, two's
    complement.
    """
    lon = int(round(longitude * 2 ** 25 / 360)) % 2 ** 25
    lat = int(round(latitude * 2 ** 24 / 180)) % 2 ** 24
    value = ((position_error & 7) << 49) | (lon << 24) | lat
    return full_lc(FLCO_GPS_INFO, value.to_bytes(7, "big"))


def talker_alias_units(text: str, fmt: str) -> tuple[np.ndarray, int]:
    """
    A talker alias as the bits it's sent in, and its length in code units:
    7-bit characters back to back, or a reserved bit then octets (ISO 8-bit,
    UTF-8, UTF-16 big endian).
    """
    if fmt == "7bit":
        if any(ord(c) > 0x7F for c in text):
            raise ValueError(f"{text!r} isn't 7-bit ASCII")
        bits = np.concatenate([np.unpackbits(np.array([ord(c)],
                                                      dtype=np.uint8))[1:]
                               for c in text]) if text else np.zeros(0)
        units = len(text)
    else:
        codec = {"iso8": "latin-1", "utf8": "utf-8",
                 "utf16": "utf-16-be"}[fmt]
        raw = text.encode(codec)
        bits = np.concatenate([[0], _bits(raw)])
        units = len(raw) // 2 if fmt == "utf16" else len(raw)
    if units > TA_MAX_UNITS[fmt]:
        raise ValueError(f"talker alias {text!r}: {units} code units, "
                         f"{fmt} takes {TA_MAX_UNITS[fmt]}")
    return bits.astype(np.uint8), units


def talker_alias_lcs(text: str, fmt: str = "utf8") -> list[bytes]:
    """
    The talker alias header LC and as many block LCs as the alias needs
    (TS 102 361-2 clause 5.4.3, tables 7.4 and 7.5).
    """
    bits, units = talker_alias_units(text, fmt)
    blocks = max(0, -(-(len(bits) - _TA_HEADER_BITS) // _TA_BLOCK_BITS))
    total = _TA_HEADER_BITS + blocks * _TA_BLOCK_BITS
    bits = np.concatenate([bits, np.zeros(total - len(bits),
                                          dtype=np.uint8)])
    head = np.concatenate([np.unpackbits(np.array(
        [(TA_FORMATS[fmt] << 6) | (units << 1)], dtype=np.uint8))[:7],
        bits[:_TA_HEADER_BITS]])
    lcs = [full_lc(FLCO_TALKER_ALIAS_HEADER, _octets(head))]
    for i in range(blocks):
        a = _TA_HEADER_BITS + i * _TA_BLOCK_BITS
        lcs.append(full_lc(FLCO_TALKER_ALIAS_BLOCKS[i],
                           _octets(bits[a:a + _TA_BLOCK_BITS])))
    return lcs


def talker_alias_text(lcs: dict[int, bytes]) -> dict | None:
    """
    The talker alias the LCs seen carry, by FLCO: its format, length in
    code units, text (as far as the blocks seen go) and whether every block
    it needs was seen. None without a header.
    """
    header = lcs.get(FLCO_TALKER_ALIAS_HEADER)
    if header is None:
        return None
    fmt = TA_FORMAT_NAMES[header[2] >> 6]
    units = (header[2] >> 1) & 0x1F
    unit_bits = {"7bit": 7, "utf16": 16}.get(fmt, 8)
    lead = 0 if fmt == "7bit" else 1
    need = lead + units * unit_bits
    stream = [_bits(header[2:])[7:]]
    complete = True
    for i, flco in enumerate(FLCO_TALKER_ALIAS_BLOCKS):
        if _TA_HEADER_BITS + i * _TA_BLOCK_BITS >= need:
            break
        block = lcs.get(flco)
        if block is None:
            complete = False
            break
        stream.append(_bits(block[2:]))
    bits = np.concatenate(stream)[lead:need]
    if fmt == "7bit":
        whole = len(bits) // 7
        text = "".join(chr(int("".join(map(str, bits[7 * i:7 * i + 7])), 2))
                       for i in range(whole))
    else:
        raw = _octets(bits[:len(bits) // 8 * 8])
        codec = {"iso8": "latin-1", "utf8": "utf-8",
                 "utf16": "utf-16-be"}[fmt]
        if fmt == "utf16":
            raw = raw[:len(raw) // 2 * 2]
        text = raw.decode(codec, errors="replace")
    return {"format": fmt, "length": units, "text": text,
            "complete": complete}


def _signed(value: int, width: int) -> int:
    return value - (1 << width) if value & (1 << (width - 1)) else value


def parse_lc(lc: bytes) -> dict:
    """
    A full LC's fields: flco, its name, fid, and by kind the source and
    destination of a voice call, the position of GPS Info, the format,
    length and data of talker alias.
    """
    lc = bytes(lc)
    flco, fid = lc[0] & 0x3F, lc[1]
    out = {"flco": flco, "fid": fid, "pf": bool(lc[0] & 0x80),
           "kind": FLCO_NAMES.get(flco, "unknown") if fid == 0
           else "manufacturer"}
    if fid != 0:
        out["data"] = lc[2:].hex()
    elif flco in (FLCO_GROUP, FLCO_PRIVATE):
        out.update(service_options=lc[2], destination_id=_id(lc, 3),
                   source_id=_id(lc, 6))
    elif flco == FLCO_GPS_INFO:
        value = int.from_bytes(lc[2:], "big")
        lon = _signed((value >> 24) & (2 ** 25 - 1), 25)
        lat = _signed(value & (2 ** 24 - 1), 24)
        error = (value >> 49) & 7
        out.update(position_error=error,
                   position_error_text=POSITION_ERRORS[error],
                   longitude=lon * 360 / 2 ** 25,
                   latitude=lat * 180 / 2 ** 24)
    elif flco == FLCO_TALKER_ALIAS_HEADER:
        out.update(format=TA_FORMAT_NAMES[lc[2] >> 6],
                   length=(lc[2] >> 1) & 0x1F, data=lc[2:].hex())
    else:
        out["data"] = lc[2:].hex()
    return out


# CSBK ----------------------------------------------------------------------

def csbk(csbko: int, data: bytes, fid: int = 0) -> bytes:
    """A 10-octet CSBK without its CRC: LB, PF, CSBKO, FID and 8 octets."""
    if len(data) != 8:
        raise ValueError("a CSBK carries 8 octets of data")
    return bytes([0x80 | (csbko & 0x3F), fid & 0xFF]) + bytes(data)


def bs_dwn_act(source: int, bs_address: int = ALL_UNITS) -> bytes:
    """BS Outbound Activation (table 7.5a): wake a repeater."""
    return csbk(CSBKO_BS_DWN_ACT, bytes(2) + _put_id(bs_address)
                + _put_id(source))


def uu_v_req(source: int, target: int, service_options: int = 0) -> bytes:
    """Unit to Unit Voice Service Request (table 7.5b): presence check."""
    return csbk(CSBKO_UU_V_REQ, bytes([service_options, 0])
                + _put_id(target) + _put_id(source))


def uu_ans_rsp(source: int, target: int, answer: int = ANSWER_PROCEED,
               service_options: int = 0) -> bytes:
    """Unit to Unit Voice Service Answer Response (table 7.5c)."""
    return csbk(CSBKO_UU_ANS_RSP, bytes([service_options, answer])
                + _put_id(target) + _put_id(source))


def nack_rsp(source: int, target: int, service_type: int, reason: int,
             source_type: int = 0) -> bytes:
    """Negative Acknowledge Response (table 7.6)."""
    return csbk(CSBKO_NACK_RSP, bytes([0x80 | ((source_type & 1) << 6)
                                       | (service_type & 0x3F), reason])
                + _put_id(source) + _put_id(target))


def pre_csbk(source: int, target: int, blocks_to_follow: int,
             data: bool = False, group: bool = False) -> bytes:
    """Preamble CSBK (table 7.7), ahead of a CSBK or a data packet."""
    return csbk(CSBKO_PRE_CSBK, bytes([(int(data) << 7) | (int(group) << 6),
                                       blocks_to_follow])
                + _put_id(target) + _put_id(source))


def csbk_octets(block: bytes) -> bytes:
    """The 12 octets a CSBK burst carries: its 10, CRC-CCITT masked."""
    value = dmr_fec.crc_ccitt(_bits(block)) ^ dmr_fec.MASK_CSBK
    return bytes(block) + value.to_bytes(2, "big")


def parse_csbk(block: bytes) -> dict:
    """
    A CSBK's fields: csbko, its name, fid, and the addresses it names; for
    Motorola's (FID 0x10) what parse_motorola_csbk reads.
    """
    block = bytes(block)
    csbko, fid = block[0] & 0x3F, block[1]
    out = {"csbko": csbko, "fid": fid, "last_block": bool(block[0] & 0x80),
           "name": CSBKO_NAMES.get(csbko, "unknown") if fid == 0
           else "manufacturer", "data": block[2:10].hex()}
    if fid == FID_MOTOROLA:
        return {**out, **parse_motorola_csbk(block)}
    if fid != 0:
        return out
    if csbko == CSBKO_BS_DWN_ACT:
        out.update(bs_address=_id(block, 4), source_id=_id(block, 7))
    elif csbko in (CSBKO_UU_V_REQ, CSBKO_UU_ANS_RSP):
        out.update(service_options=block[2], target_id=_id(block, 4),
                   source_id=_id(block, 7))
        if csbko == CSBKO_UU_ANS_RSP:
            out["answer"] = block[3]
    elif csbko == CSBKO_NACK_RSP:
        out.update(source_type=(block[2] >> 6) & 1,
                   service_type=block[2] & 0x3F, reason=block[3],
                   source_id=_id(block, 4), target_id=_id(block, 7))
    elif csbko == CSBKO_PRE_CSBK:
        out.update(data_follows=bool(block[2] & 0x80),
                   group=bool(block[2] & 0x40), blocks_to_follow=block[3],
                   target_id=_id(block, 4), source_id=_id(block, 7))
    return out


# Motorola Capacity Plus ------------------------------------------------------
#
# Capacity Plus is Motorola's single-site trunking without a control
# channel: idle radios sit on a "rest channel", and the repeaters announce
# it, and which logical slots carry which talkgroups, in CSBKs under their
# own FID. Motorola doesn't publish the layout. What is read here is the
# layout two independent open decoders agree on, checked against recordings
# of a CC 5 system: SDRTrunk (GPL-3.0-or-later, Dennis Sheirer;
# CapacityPlusSiteStatus.java, CapacityPlusPreamble.java and
# SegmentIndicator.java in io.github.dsheirer.module.decode.dmr.message.
# data.csbk.motorola, read at commit 44e5992) and DSD-FME (dmr_csbk.c,
# read at commit 85266d7). Their code isn't used: the fields are described
# here in our own words. Decoding only: nothing here follows a rest
# channel or picks a channel to tune.
#
# A logical slot number (LSN) names a repeater and a timeslot: LSN 1 is
# logical channel (LCN) 1's TS1, LSN 2 its TS2, up to LSN 16 for LCN 8.

FID_MOTOROLA = 0x10
# Channel status: the rest LSN and the activity on every LSN
CAP_PLUS_STATUS = 0x3E
# Preamble ahead of a data or private call (the BD 10 seen on air)
CAP_PLUS_PREAMBLE = 0x3D
CAP_PLUS_NAMES = {0x3B: "CapPlus_Neighbours",
                  CAP_PLUS_PREAMBLE: "CapPlus_Preamble",
                  CAP_PLUS_STATUS: "CapPlus_Channel_Status"}
# The status CSBK's segment indicator, octet 2's top two bits (both
# references): a status too long for one CSBK goes out in several
CAP_PLUS_SEGMENTS = ("continuation", "last", "first", "single")
# Octets of activity each status CSBK carries, from octet 3
CAP_PLUS_PAYLOAD_AT = 3
# LSNs a bitmap octet covers, and the banks of them
CAP_PLUS_BANK_LSNS = 8
CAP_PLUS_BANKS = 2
# In the activity, the flag octet whose top bit says private or data
# calls follow (SDRTrunk reads the top bit, DSD-FME any bit; on the CC 5
# recordings it was never set)
CAP_PLUS_PRIVATE_FLAG = 0x80
# Rest LSN: octet 2's low five bits as SDRTrunk reads them. DSD-FME reads
# the low four and leaves bit 19 reserved. On the CC 5 recordings bit 19
# was never set, so both read the same rest LSN; only five bits reach
# LSN 16, which the status's second bitmap addresses.
CAP_PLUS_REST_LSN_MASK = 0x1F
CAP_PLUS_REST_LSN_HIGH_BIT = 0x10


def cap_plus_lsn(lsn: int) -> tuple[int, int]:
    """The repeater (LCN) and timeslot an LSN names."""
    return (int(lsn) + 1) // 2, 2 - int(lsn) % 2


def cap_plus_status(rest_lsn: int, timeslot: int,
                    busy: dict[int, int] | None = None,
                    private: dict[int, int] | None = None) -> list[bytes]:
    """
    The channel status CSBKs (10 octets each, no CRC) that announce
    `rest_lsn`, sent on `timeslot`: `busy` maps an LSN to the talkgroup
    on it (its low 8 bits are sent), `private` an LSN 1 to 8 to the
    radio a private or data call on it is for (low 16 bits). As many
    CSBKs as the activity needs, segmented.
    """
    busy, private = busy or {}, private or {}
    payload = bytearray()
    for bank in range(CAP_PLUS_BANKS):
        lsns = [lsn for lsn in sorted(busy)
                if bank * CAP_PLUS_BANK_LSNS < lsn
                <= (bank + 1) * CAP_PLUS_BANK_LSNS]
        payload.append(sum(0x80 >> (lsn - 1) % CAP_PLUS_BANK_LSNS
                           for lsn in lsns))
        payload += bytes(busy[lsn] & 0xFF for lsn in lsns)
    if private:
        payload.append(CAP_PLUS_PRIVATE_FLAG)
        payload.append(sum(0x80 >> (lsn - 1) for lsn in private))
        for lsn in sorted(private):
            payload += (private[lsn] & 0xFFFF).to_bytes(2, "big")
    else:
        payload.append(0)
    size = 10 - CAP_PLUS_PAYLOAD_AT
    chunks = [bytes(payload[i:i + size]).ljust(size, b"\0")
              for i in range(0, len(payload), size)]
    blocks = []
    for i, chunk in enumerate(chunks):
        if len(chunks) == 1:
            segment = "single"
        else:
            segment = ("first" if i == 0 else "last" if i == len(chunks) - 1
                       else "continuation")
        octet = (CAP_PLUS_SEGMENTS.index(segment) << 6) \
            | ((int(timeslot) - 1) << 5) | (rest_lsn & CAP_PLUS_REST_LSN_MASK)
        blocks.append(csbk(CAP_PLUS_STATUS, bytes([octet]) + chunk,
                           FID_MOTOROLA))
    return blocks


def parse_cap_plus_activity(payload: bytes) -> dict:
    """
    The activity a channel status carries, from octet 3 of its CSBKs (one,
    or the segments joined): busy, each LSN with a voice call and the low
    8 bits of its talkgroup; private, each LSN 1 to 8 with a private or
    data call and the low 16 bits of the radio it is for. An ID the
    payload ends before is None: a single CSBK holds a few.
    """
    p, busy, private = 0, {}, {}

    def take(n: int):
        nonlocal p
        value = int.from_bytes(payload[p:p + n], "big") \
            if p + n <= len(payload) else None
        p += n
        return value

    for bank in range(CAP_PLUS_BANKS):
        bitmap = take(1) or 0
        for i in range(CAP_PLUS_BANK_LSNS):
            if bitmap & (0x80 >> i):
                busy[bank * CAP_PLUS_BANK_LSNS + i + 1] = take(1)
    flag = take(1) or 0
    if flag & CAP_PLUS_PRIVATE_FLAG:
        bitmap = take(1) or 0
        for i in range(CAP_PLUS_BANK_LSNS):
            if bitmap & (0x80 >> i):
                private[i + 1] = take(2)
    return {"busy": busy, "private": private}


def parse_motorola_csbk(block: bytes) -> dict:
    """
    A Motorola (FID 0x10) CSBK's Capacity Plus fields. Channel status:
    its segment, the timeslot it went out on, the rest LSN (and whether
    bit 19, which DSD-FME reads as reserved, is set), and when it is a
    single segment the activity (parse_cap_plus_activity). Preamble:
    whether data follows, group or individual, blocks to follow (octet 3,
    as the standard preamble has them; SDRTrunk reads bits 18 to 22, zero
    on every one recorded, where octet 3 was 2 ahead of a data call), the
    16-bit target and source, and the low four bits of octet 7, which
    DSD-FME reads as the rest LSN (it matched the status CSBK's in 10 of 28
    recorded).
    """
    block = bytes(block)
    csbko = block[0] & 0x3F
    out = {"name": CAP_PLUS_NAMES.get(csbko, "manufacturer")}
    if csbko == CAP_PLUS_STATUS:
        segment = CAP_PLUS_SEGMENTS[block[2] >> 6]
        out.update(segment=segment, timeslot=((block[2] >> 5) & 1) + 1,
                   rest_lsn=block[2] & CAP_PLUS_REST_LSN_MASK,
                   rest_lsn_high_bit=bool(block[2]
                                          & CAP_PLUS_REST_LSN_HIGH_BIT),
                   payload=block[CAP_PLUS_PAYLOAD_AT:10].hex())
        if segment == "single":
            out.update(parse_cap_plus_activity(
                block[CAP_PLUS_PAYLOAD_AT:10]))
    elif csbko == CAP_PLUS_PREAMBLE:
        out.update(data_follows=bool(block[2] & 0x80),
                   group=bool(block[2] & 0x40), blocks_to_follow=block[3],
                   target_id=int.from_bytes(block[5:7], "big"),
                   source_id=int.from_bytes(block[8:10], "big"),
                   rest_lsn=block[7] & 0x0F)
    return out


class CapPlusStatus:
    """
    Channel status CSBKs on one timeslot, joined: a single segment stands
    alone; a first, its continuations and its last make one status.
    """

    def __init__(self):
        self.first: dict | None = None
        self.payload = b""
        self.count = 0

    def take(self, block: bytes) -> dict | None:
        """
        A status CSBK, parsed (parse_motorola_csbk). Returns the whole
        status when this one completes it: the first's fields, the
        segments joined and their activity. A continuation or last without
        its first returns None.
        """
        parsed = parse_motorola_csbk(block)
        segment = parsed["segment"]
        data = bytes(block)[CAP_PLUS_PAYLOAD_AT:10]
        if segment == "single":
            self.first = None
            return {**parsed, "segments": 1}
        if segment == "first":
            self.first, self.payload, self.count = parsed, data, 1
            return None
        if self.first is None:
            return None
        self.payload += data
        self.count += 1
        if segment == "continuation":
            return None
        whole = {**self.first, "segment": "joined",
                 "payload": self.payload.hex(), "segments": self.count,
                 **parse_cap_plus_activity(self.payload)}
        self.first = None
        return whole


# Data packets ----------------------------------------------------------------

def _blocks_for(octets: int, per_block: int = RATE_1_2_OCTETS
                ) -> tuple[int, int]:
    """
    Rate 1/2 blocks of `per_block` octets of user data each for `octets`
    of user data, and the pad.
    """
    blocks = max(1, -(-(octets + CRC32_OCTETS) // per_block))
    return blocks, blocks * per_block - CRC32_OCTETS - octets


def confirmed_block(serial: int, data: bytes) -> bytes:
    """
    A confirmed rate 1/2 block (figure 8.12): its 7-bit serial number and
    the CRC-9's top bit in octet 0, the CRC-9's other 8 bits in octet 1,
    then its 10 octets of data.
    """
    crc = dmr_fec.crc9(data, serial)
    return bytes([((serial & 0x7F) << 1) | (crc >> 8), crc & 0xFF]) \
        + bytes(data)


def data_blocks(payload: bytes, confirmed: bool = False) -> list[bytes]:
    """
    User data as rate 1/2 blocks of 12 octets, padded with zeros, the last
    block's data ending in the message CRC (table 9.16): unconfirmed, 12
    octets of data each, or confirmed, 10 behind a serial number and a
    CRC-9 (confirmed_block).
    """
    per = RATE_1_2_CONFIRMED_OCTETS if confirmed else RATE_1_2_OCTETS
    blocks, pad = _blocks_for(len(payload), per)
    data = bytes(payload) + bytes(pad)
    data += dmr_fec.crc32_octets(data)
    chunks = [data[per * i:per * (i + 1)] for i in range(blocks)]
    if confirmed:
        return [confirmed_block(i, c) for i, c in enumerate(chunks)]
    return chunks


def unconfirmed_header(source: int, destination: int, payload_octets: int,
                       group: bool = False, sap: int = SAP_IP,
                       fsn: int = 0) -> bytes:
    """
    U_HEAD (figure 8.3) for `payload_octets` of user data in rate 1/2
    blocks: blocks to follow and pad octet count from it.
    """
    blocks, pad = _blocks_for(payload_octets)
    return bytes([(int(group) << 7) | (((pad >> 4) & 1) << 4)
                  | DPF_UNCONFIRMED, (sap << 4) | (pad & 0xF)]) \
        + _put_id(destination) + _put_id(source) \
        + bytes([0x80 | blocks, fsn & 0xF])


def confirmed_header(source: int, destination: int, payload_octets: int,
                     send_sequence: int = 0, group: bool = False,
                     sap: int = SAP_IP, fsn: int = 0,
                     resync: bool = False) -> bytes:
    """
    C_HEAD (figure 8.4) for `payload_octets` of user data in confirmed rate
    1/2 blocks: the A flag set, asking for a response; blocks to follow and
    pad octet count from it; N(S), `send_sequence`, 0 to 7.
    """
    blocks, pad = _blocks_for(payload_octets, RATE_1_2_CONFIRMED_OCTETS)
    return bytes([(int(group) << 7) | 0x40 | (((pad >> 4) & 1) << 4)
                  | DPF_CONFIRMED, (sap << 4) | (pad & 0xF)]) \
        + _put_id(destination) + _put_id(source) \
        + bytes([0x80 | blocks, (int(resync) << 7)
                 | ((send_sequence & 7) << 4) | (fsn & 0xF)])


def response_header(source: int, destination: int, response_class: int,
                    response_type: int, status: int, sap: int = SAP_IP,
                    blocks: int = 0, pad: int = 0) -> bytes:
    """
    C_RHEAD (figure 8.5), from `source`, the radio answering, to
    `destination`, the one that sent the packet: class (RESPONSE_ACK,
    RESPONSE_NACK or RESPONSE_SACK), type and status (for an ACK, the N(S)
    of the packet acknowledged); a SACK has one block of retry flags.
    """
    return bytes([(((pad >> 4) & 1) << 4) | DPF_RESPONSE,
                  (sap << 4) | (pad & 0xF)]) \
        + _put_id(destination) + _put_id(source) \
        + bytes([blocks & 0x7F, ((response_class & 3) << 6)
                 | ((response_type & 7) << 3) | (status & 7)])


def defined_short_data_header(source: int, destination: int,
                              payload_octets: int, dd_format: int,
                              group: bool = False) -> bytes:
    """
    DD_HEAD (figure 8.9), unconfirmed, for `payload_octets` in rate 1/2
    blocks: appended blocks from it, and the pad as a count of bits.
    """
    blocks, pad = _blocks_for(payload_octets)
    return bytes([(int(group) << 7) | (((blocks >> 4) & 3) << 4)
                  | DPF_DEFINED_SHORT, (SAP_SHORT_DATA << 4) | (blocks & 0xF)]) \
        + _put_id(destination) + _put_id(source) \
        + bytes([(dd_format & 0x3F) << 2 | 1, 8 * pad])


def data_header_octets(header: bytes) -> bytes:
    """The 12 octets a data header burst carries: CRC-CCITT masked."""
    value = dmr_fec.crc_ccitt(_bits(header)) ^ dmr_fec.MASK_DATA_HEADER
    return bytes(header) + value.to_bytes(2, "big")


def parse_data_header(header: bytes) -> dict:
    """
    A data header's fields: format, SAP, addresses, and the blocks and pad
    that follow it, as far as the format gives them.
    """
    h = bytes(header)
    dpf = h[0] & 0xF
    out = {"dpf": dpf, "format": DPF_NAMES.get(dpf, "reserved"),
           "group": bool(h[0] & 0x80), "response_requested":
           bool(h[0] & 0x40), "sap": h[1] >> 4,
           "destination_id": _id(h, 2), "source_id": _id(h, 5)}
    if dpf in (DPF_UNCONFIRMED, DPF_CONFIRMED):
        out.update(pad_octets=((h[0] >> 4) & 1) << 4 | (h[1] & 0xF),
                   blocks=h[8] & 0x7F, full_message=bool(h[8] & 0x80),
                   fsn=h[9] & 0xF)
        if dpf == DPF_CONFIRMED:
            out.update(send_sequence=(h[9] >> 4) & 7,
                       resync=bool(h[9] & 0x80))
    elif dpf == DPF_RESPONSE:
        out.update(pad_octets=((h[0] >> 4) & 1) << 4 | (h[1] & 0xF),
                   blocks=h[8] & 0x7F, response_class=h[9] >> 6,
                   response=RESPONSE_CLASSES.get(h[9] >> 6, "reserved"),
                   response_type=(h[9] >> 3) & 7, status=h[9] & 7)
    elif dpf == DPF_PROPRIETARY:
        # P_HEAD (table 9.17): no addresses; the SAP comes first
        out = {"dpf": dpf, "format": "proprietary", "sap": h[0] >> 4,
               "mfid": h[1], "mf_data": h[2:10].hex(),
               "mnis": h[1] == MNIS_MFID and h[0] >> 4 == MNIS_SAP
               and h[2] == MNIS_FORMAT}
    elif dpf in (DPF_DEFINED_SHORT, DPF_RAW_SHORT):
        out["blocks"] = ((h[0] >> 4) & 3) << 4 | (h[1] & 0xF)
        out["pad_octets"] = h[9] // 8
        if dpf == DPF_DEFINED_SHORT:
            out.update(dd_format=h[8] >> 2, sarq=bool(h[8] & 2),
                       full_message=bool(h[8] & 1))
        elif out["blocks"] == 0:
            # Status/precoded: the header carries everything
            out.update(source_port=h[8] >> 5, destination_port=(h[8] >> 2)
                       & 7, status=((h[8] & 3) << 8) | h[9])
            out["pad_octets"] = 0
    return out


def _confirmed(header: dict) -> bool:
    """Whether a header's blocks are confirmed ones."""
    return header.get("dpf") == DPF_CONFIRMED or (
        header.get("dpf") in (DPF_DEFINED_SHORT, DPF_RAW_SHORT)
        and header.get("response_requested", False))


def _confirmed_data(blocks: list[bytes]) -> tuple[bytes, list[int], int]:
    """
    The data of confirmed blocks in the order of their serial numbers,
    each taken once; the serial numbers taken, and how many blocks failed
    their CRC-9.
    """
    by_serial, failed = {}, 0
    for b in blocks:
        b = bytes(b)
        serial = b[0] >> 1
        sent = ((b[0] & 1) << 8) | b[1]
        data = b[CONFIRMED_OVERHEAD:]
        if dmr_fec.crc9(data, serial) != sent:
            failed += 1
            continue
        by_serial.setdefault(serial, data)
    serials = sorted(by_serial)
    return b"".join(by_serial[s] for s in serials), serials, failed


def parse_data_blocks(header: dict, blocks: list[bytes]) -> dict:
    """
    The user data of rate 1/2 blocks after a header: the payload without
    its pad, whether the message CRC checks, and the text when the header
    gives a defined data format with a character set. Confirmed blocks
    give their serial numbers and the count whose CRC-9 failed too. An IP
    packet (SAP 4) whose message CRC checks gives its IPv4 and UDP headers
    (parse_udp_datagram) under udp, and on a text port its text
    (parse_text: text_format, text, and a TMS message's fields).
    """
    if _confirmed(header):
        data, serials, failed = _confirmed_data(blocks)
        extra = {"serials": serials, "crc9_failed": failed}
    else:
        data, extra = b"".join(bytes(b) for b in blocks), {}
    body, sent_crc = data[:-CRC32_OCTETS], data[-CRC32_OCTETS:]
    pad = header.get("pad_octets", 0)
    payload = body[:len(body) - pad] if pad else body
    out = {"payload": payload.hex(), "octets": len(payload),
           "crc_ok": len(data) >= CRC32_OCTETS
           and dmr_fec.crc32_octets(body) == sent_crc, **extra}
    codec = _DD_CODECS.get(header.get("dd_format", -1))
    if codec:
        out["text"] = payload.decode(codec, errors="replace")
    if out["crc_ok"] and header.get("sap") == SAP_IP \
            and header.get("dpf") in (DPF_UNCONFIRMED, DPF_CONFIRMED):
        udp = parse_udp_datagram(payload)
        if udp is not None:
            app = bytes.fromhex(udp["payload"])
            out["udp"] = udp
            if udp["destination_port"] in TEXT_PORTS:
                out.update(parse_text(udp["destination_port"], app))
    return out


def text_payload(text: str, dd_format: int) -> bytes:
    """Text as a defined data format encodes it."""
    codec = _DD_CODECS.get(dd_format)
    if codec is None:
        raise ValueError(f"defined data format {dd_format:#x} isn't text")
    return text.encode(codec)


# IP and UDP ------------------------------------------------------------------
#
# A data packet on SAP 4 carries an IPv4 datagram (RFC 791) with a UDP one
# (RFC 768) inside, laid out as the firmware's IpDatagram.c builds them:
# a 20-octet header with no options, TTL 64, both checksums filled in.

def ip_address(dmr_id: int, group: bool = False) -> int:
    """The IPv4 address of a radio ID (12.x.y.z) or a talkgroup (225.x.y.z)."""
    net = IP_NET_GROUP if group else IP_NET_UNIT
    return (net << 24) | (int(dmr_id) & 0xFFFFFF)


def _dotted(address: int) -> str:
    return ".".join(str((address >> s) & 0xFF) for s in (24, 16, 8, 0))


def _ones_sum(data: bytes, total: int = 0) -> int:
    """The one's complement sum of 16-bit words (RFC 1071), unfolded."""
    data = bytes(data)
    if len(data) % 2:
        data += b"\0"
    for i in range(0, len(data), 2):
        total += (data[i] << 8) | data[i + 1]
    return total


def _fold(total: int) -> int:
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return ~total & 0xFFFF


def _udp_checksum(source_ip: int, destination_ip: int, udp: bytes) -> int:
    pseudo = source_ip.to_bytes(4, "big") + destination_ip.to_bytes(4, "big")
    checksum = _fold(_ones_sum(udp, _ones_sum(pseudo) + IP_PROTO_UDP
                               + len(udp)))
    # A computed zero goes out as all ones (RFC 768)
    return checksum or 0xFFFF


def udp_datagram(source_ip: int, destination_ip: int, source_port: int,
                 destination_port: int, payload: bytes,
                 ident: int = 0) -> bytes:
    """An IPv4 datagram carrying a UDP one, as the firmware builds it."""
    payload = bytes(payload)
    udp_length = UDP_HEADER_OCTETS + len(payload)
    ip = bytearray(IP_HEADER_OCTETS)
    ip[0] = 0x45
    ip[2:4] = (IP_HEADER_OCTETS + udp_length).to_bytes(2, "big")
    ip[4:6] = (ident & 0xFFFF).to_bytes(2, "big")
    ip[8], ip[9] = IP_TTL, IP_PROTO_UDP
    ip[12:16] = source_ip.to_bytes(4, "big")
    ip[16:20] = destination_ip.to_bytes(4, "big")
    ip[10:12] = _fold(_ones_sum(ip)).to_bytes(2, "big")
    udp = bytearray(source_port.to_bytes(2, "big")
                    + destination_port.to_bytes(2, "big")
                    + udp_length.to_bytes(2, "big") + bytes(2) + payload)
    udp[6:8] = _udp_checksum(source_ip, destination_ip, udp).to_bytes(
        2, "big")
    return bytes(ip + udp)


def parse_udp_datagram(data: bytes) -> dict | None:
    """
    An IPv4 datagram's UDP one: the addresses (as integers and dotted, and
    the DMR ID and whether a group, from the network), the IP
    identification, the ports, whether both checksums check, and the UDP
    payload as hex. None when it isn't IPv4 carrying an unfragmented UDP
    datagram that fits.
    """
    d = bytes(data)
    if len(d) < IP_HEADER_OCTETS or d[0] >> 4 != 4 or d[9] != IP_PROTO_UDP:
        return None
    ihl = (d[0] & 0x0F) * 4
    total = int.from_bytes(d[2:4], "big")
    if ihl < IP_HEADER_OCTETS or total > len(d) \
            or ihl + UDP_HEADER_OCTETS > total \
            or int.from_bytes(d[6:8], "big") & 0x3FFF:
        return None
    udp = d[ihl:total]
    length = int.from_bytes(udp[4:6], "big")
    if length < UDP_HEADER_OCTETS or length > len(udp):
        return None
    udp = udp[:length]
    src, dst = (int.from_bytes(d[a:a + 4], "big") for a in (12, 16))
    sent = int.from_bytes(udp[6:8], "big")
    zeroed = udp[:6] + bytes(2) + udp[8:]
    return {"source_ip": _dotted(src), "destination_ip": _dotted(dst),
            "source_id": src & 0xFFFFFF, "destination_id": dst & 0xFFFFFF,
            "group": dst >> 24 == IP_NET_GROUP, "ident":
            int.from_bytes(d[4:6], "big"),
            "source_port": int.from_bytes(udp[0:2], "big"),
            "destination_port": int.from_bytes(udp[2:4], "big"),
            "ip_checksum_ok": _fold(_ones_sum(d[:ihl])) == 0,
            "udp_checksum_ok": sent == 0
            or _udp_checksum(src, dst, zeroed) == sent,
            "payload": udp[UDP_HEADER_OCTETS:].hex()}


# Text messages ---------------------------------------------------------------

_NEWLINE = "\r\n"


def etsi_text(text: str) -> bytes:
    """An ETSI text message's UDP payload: CR LF, then the text, UTF-16BE."""
    return (_NEWLINE + str(text)).encode("utf-16-be")


def tms_text(text: str, sequence: int = 0, ack: bool = False) -> bytes:
    """
    A Motorola TMS text message's UDP payload: its length, header 0xA0
    (0xE0 asking for a TMS acknowledgement), no address, the sequence
    number and the last extension octet, then CR LF and the text in
    UTF-16LE.
    """
    body = bytes([TMS_HEADER_TEXT | (TMS_ACK_REQUESTED if ack else 0), 0,
                  TMS_MORE | (sequence & 0x7F), TMS_LAST_EXTENSION]) \
        + (_NEWLINE + str(text)).encode("utf-16-le")
    return len(body).to_bytes(2, "big") + body


def tms_ack(sequence: int) -> bytes:
    """
    A TMS acknowledgement's UDP payload, as the firmware sends it: header
    0xBF, no address, the sequence number's low 5 bits, and past 31 its
    bits 5 and 6 in a second octet, the first then marked TMS_MORE.
    """
    low = sequence & TMS_SEQ_LOW_MASK
    if sequence <= TMS_SEQ_LOW_MASK:
        return bytes([0, 3, TMS_HEADER_ACK, 0, low])
    return bytes([0, 4, TMS_HEADER_ACK, 0, low | TMS_MORE,
                  ((sequence >> 5) & 3) << 5])


def _text_of(units: bytes, codec: str) -> str:
    """
    UTF-16 text as the radio shows it: a leading CR LF skipped, every
    other CR dropped, a NUL ending it.
    """
    text = units[:len(units) // 2 * 2].decode(codec, errors="replace")
    if text.startswith(_NEWLINE):
        text = text[len(_NEWLINE):]
    return text.split("\0")[0].replace("\r", "")


def parse_text(port: int, payload: bytes) -> dict:
    """
    A text message's UDP payload on its port: text_format (etsi or tms)
    and text; for TMS also whether it is an acknowledgement, whether it
    asks for one, and its sequence number.
    """
    p = bytes(payload)
    if port == PORT_TEXT:
        return {"text_format": "etsi", "text": _text_of(p, "utf-16-be")}
    out = {"text_format": "tms", "tms_ack": False,
           "tms_ack_requested": False, "tms_sequence": None, "text": ""}
    if len(p) < 4:
        return out
    end = min(len(p), 2 + int.from_bytes(p[:2], "big"))
    header = p[2]
    pos = 4 + p[3]
    sequence = None
    if pos < end and p[pos] & TMS_MORE:
        sequence = p[pos] & TMS_SEQ_LOW_MASK
        if pos + 1 < end:
            sequence |= ((p[pos + 1] >> 5) & 3) << 5
    elif pos < end:
        sequence = p[pos] & TMS_SEQ_LOW_MASK
    out["tms_sequence"] = sequence
    if header & TMS_ACK_MASK:
        out["tms_ack"] = True
        return out
    out["tms_ack_requested"] = bool(header & TMS_ACK_REQUESTED)
    if pos < end and p[pos] & TMS_MORE:
        while pos < end and p[pos] & TMS_MORE:
            pos += 1
        pos += 1
    out["text"] = _text_of(p[pos:end], "utf-16-le")
    return out


def text_packet(source: int, destination: int, text: str,
                text_format: str = "etsi", group: bool = False,
                confirmed: bool = False, send_sequence: int = 0,
                tms_sequence: int = 0, tms_ack_requested: bool = False,
                ident: int = 0) -> tuple[bytes, list[bytes]]:
    """
    A text message as a data packet: its header (U_HEAD, or C_HEAD with
    N(S) `send_sequence` when `confirmed`) and its rate 1/2 blocks,
    carrying an IPv4 datagram from radio `source` to radio or talkgroup
    `destination` with UDP from the text format's port to itself:
    text_format etsi (port 5016, etsi_text) or tms (port 4007, tms_text,
    with its sequence number and, when asked, its request for a TMS
    acknowledgement). Laid out and checked as the firmware's
    dmrData_buildText does it.
    """
    if text_format == "etsi":
        app, port = etsi_text(text), PORT_TEXT
    elif text_format == "tms":
        app, port = tms_text(text, tms_sequence, tms_ack_requested), PORT_TMS
    else:
        raise ValueError(f"text format {text_format!r}: etsi or tms")
    datagram = udp_datagram(ip_address(source), ip_address(destination,
                                                           group),
                            port, port, app, ident)
    if confirmed:
        header = confirmed_header(source, destination, len(datagram),
                                  send_sequence, group)
    else:
        header = unconfirmed_header(source, destination, len(datagram),
                                    group)
    return header, data_blocks(datagram, confirmed)


# Motorola MNIS packets -------------------------------------------------------
#
# Motorola sends its data applications' UDP datagrams (ARS, LRRP, XCMP)
# without IPv4 and UDP headers: the data header gives SAP 9 (proprietary)
# and a proprietary header follows, MFID 0x10 with its own SAP 1, that
# DSD-FME and SDRTrunk call the MNIS header. Its 8 octets of manufacturer
# data: 0x02; a message type (0x01 from a radio, 0x04 from the gateway on
# the packets seen); the application; a 16-bit packet number, one up per new
# packet from a radio; and the first 3 octets of the UDP payload. The blocks
# carry the rest. Nothing of this is published: the layout is the two
# decoders', and the message CRC was worked out from off-air packets. It is
# B.3.9's CRC over manufacturer data octets 1 to 7, then the data and pad:
# an odd count, so the last pad octet never makes a whole 16-bit word and
# stays out.

def mnis_header(app: int, packet_number: int, prefix: bytes,
                message_type: int = 1) -> bytes:
    """The 10 octets of an MNIS header, before its CRC (data_header_octets
    adds it)."""
    prefix = bytes(prefix).ljust(MNIS_PREFIX_OCTETS, b"\0")
    return bytes([(MNIS_SAP << 4) | DPF_PROPRIETARY, MNIS_MFID, MNIS_FORMAT,
                  message_type, app]) \
        + (packet_number & 0xFFFF).to_bytes(2, "big") + prefix[:3]


def mnis_crc(header: bytes, body: bytes) -> bytes:
    """The message CRC of an MNIS packet: header octets 3 to 9, then the
    data and pad (body), the last octet left out."""
    covered = bytes(header)[3:10] + bytes(body)
    return dmr_fec.crc32_octets(covered[:len(covered) & ~1])


def mnis_packet(source: int, destination: int, app: int, packet_number: int,
                payload: bytes, message_type: int = 1
                ) -> tuple[bytes, bytes, list[bytes]]:
    """
    A UDP payload as Motorola sends it: an unconfirmed SAP 9 data header,
    the MNIS header holding the first 3 octets, and rate 1/2 blocks for the
    rest ending in the MNIS message CRC.
    """
    payload = bytes(payload)
    rest = payload[MNIS_PREFIX_OCTETS:]
    proprietary = mnis_header(app, packet_number, payload[:3], message_type)
    blocks, pad = _blocks_for(len(rest))
    body = rest + bytes(pad)
    data = body + mnis_crc(proprietary, body)
    header = bytearray(unconfirmed_header(source, destination, len(rest),
                                          sap=SAP_PROPRIETARY))
    header[8] = 0x80 | (blocks + 1)
    return bytes(header), proprietary, [
        data[RATE_1_2_OCTETS * i:RATE_1_2_OCTETS * (i + 1)]
        for i in range(blocks)]


def _ip(dmr_id: int, group: bool) -> str:
    return f"{225 if group else 12}.{dmr_id >> 16}.{(dmr_id >> 8) & 0xFF}" \
        f".{dmr_id & 0xFF}"


def parse_mnis(header: dict, proprietary: bytes, blocks: list[bytes]) -> dict:
    """
    An MNIS packet: the data header's fields (parse_data_header), its MNIS
    header and the user data of its blocks (confirmed blocks without their
    serial number and CRC-9). Gives the application, message type and packet
    number, whether the message CRC checks, the UDP payload rebuilt, the
    addresses and ports it stands for (12.x.y.z and the application's port
    on both ends: inferred, as Motorola uses), and an ARS payload parsed.
    """
    p = bytes(proprietary)
    data = b"".join(bytes(b) for b in blocks)
    body, sent_crc = data[:-CRC32_OCTETS], data[-CRC32_OCTETS:]
    pad = header.get("pad_octets", 0)
    payload = p[7:10] + body[:len(body) - pad]
    app = p[4]
    port = MNIS_PORTS.get(app)
    out = {"app": app, "app_name": MNIS_APPS.get(app, "unknown"),
           "message_type": p[3],
           "packet_number": int.from_bytes(p[5:7], "big"),
           "payload": payload.hex(), "octets": len(payload),
           "crc_ok": len(data) >= CRC32_OCTETS
           and mnis_crc(p, body) == sent_crc,
           "source_ip": _ip(header["source_id"], False),
           "destination_ip": _ip(header["destination_id"], header["group"]),
           "source_port": port, "destination_port": port}
    if app == 0x33:
        out["ars"] = parse_ars(payload)
    return out


def _ars_string(payload: bytes, at: int) -> tuple[str | None, int]:
    if at >= len(payload):
        return None, at
    n = payload[at]
    return payload[at + 1:at + 1 + n].decode("latin-1"), at + 1 + n


def parse_ars(payload: bytes) -> dict:
    """
    An ARS message (UDP port 4005), as SDRTrunk reads it: a 16-bit length,
    then a header octet (extension, acknowledge, priority, control flags and
    the PDU type), an extension octet when flagged (for a registration, its
    event: 1 initial), and for a device registration the device, user and
    password strings, each a length octet and its characters.
    """
    p = bytes(payload)
    if len(p) < 3:
        return {"valid": False}
    flags = p[2]
    pdu = flags & 0x0F
    out = {"length": int.from_bytes(p[:2], "big"),
           "valid": int.from_bytes(p[:2], "big") == len(p) - 2,
           "extension": bool(flags & 0x80), "acknowledge": bool(flags & 0x40),
           "priority": bool(flags & 0x20), "control": bool(flags & 0x10),
           "pdu_type": pdu, "pdu": ARS_TYPES.get(pdu, "unknown")}
    at = 3
    if out["extension"] and at < len(p):
        out["event"] = (p[at] >> 5) & 3
        at += 1
    if pdu == 0x0:
        for name in ("device", "user", "password"):
            out[name], at = _ars_string(p, at)
    return out
