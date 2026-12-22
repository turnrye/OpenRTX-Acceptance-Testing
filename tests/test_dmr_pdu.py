# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

import pytest

from oat import dmr_fec, dmr_pdu

RADIO = 3106123
TALKGROUP = 91


def alias_lcs(lcs: list[bytes]) -> dict[int, bytes]:
    return {lc[0] & 0x3F: lc for lc in lcs}


def test_voice_lcs_carry_their_addresses():
    group = dmr_pdu.parse_lc(dmr_pdu.voice_lc(RADIO, TALKGROUP))
    assert (group["kind"], group["source_id"], group["destination_id"]) == (
        "group_voice", RADIO, TALKGROUP)
    private = dmr_pdu.parse_lc(dmr_pdu.voice_lc(RADIO, 7654321, group=False,
                                                service_options=0x80))
    assert (private["flco"], private["destination_id"],
            private["service_options"]) == (3, 7654321, 0x80)


@pytest.mark.parametrize("lat, lon", [(46.948, 7.4474), (-33.8568, 151.2153),
                                      (0.0, 0.0), (89.99, -179.99)])
def test_gps_info_round_trips_within_its_resolution(lat, lon):
    lc = dmr_pdu.gps_lc(lat, lon, position_error=1)
    parsed = dmr_pdu.parse_lc(lc)
    assert parsed["kind"] == "gps_info" and parsed["position_error"] == 1
    assert parsed["latitude"] == pytest.approx(lat, abs=180 / 2 ** 24)
    assert parsed["longitude"] == pytest.approx(lon, abs=360 / 2 ** 25)


def test_gps_info_packs_its_fields_as_table_7_3_has_them():
    # One step west and one step south: all ones in two's complement
    lc = dmr_pdu.gps_lc(-180 / 2 ** 24, -360 / 2 ** 25, position_error=7)
    value = int.from_bytes(lc[2:], "big")
    assert lc[:2] == bytes([8, 0])
    assert value >> 52 == 0  # reserved
    assert (value >> 49) & 7 == 7
    assert (value >> 24) & (2 ** 25 - 1) == 2 ** 25 - 1
    assert value & (2 ** 24 - 1) == 2 ** 24 - 1


@pytest.mark.parametrize("fmt, text, blocks", [
    ("7bit", "N0CALL", 0),
    ("7bit", "N0CALL Test Radio OpenRTX tests", 3),  # 31 characters
    ("iso8", "Grüße", 0),
    ("iso8", "Test Radio N0CALL Grüße O", 3),  # 25 octets
    ("utf8", "N0CALL", 0),
    ("utf8", "Test ü N0CALL üni", 2),  # 19 octets
    ("utf16", "Ryö", 0),
    ("utf16", "Test N0CALL ñ", 3),  # 13 units
])
def test_talker_alias_round_trips_in_every_format(fmt, text, blocks):
    lcs = dmr_pdu.talker_alias_lcs(text, fmt)
    assert len(lcs) == 1 + blocks
    assert [lc[0] for lc in lcs] == [4, 5, 6, 7][:1 + blocks]
    alias = dmr_pdu.talker_alias_text(alias_lcs(lcs))
    assert alias == {"format": fmt, "length": len(text) if fmt in (
        "7bit", "iso8", "utf16") else len(text.encode()), "text": text,
        "complete": True}


def test_talker_alias_header_carries_format_and_length_in_octet_2():
    header = dmr_pdu.talker_alias_lcs("AB", "utf8")[0]
    # Format 10, length 00010, reserved 0, then the octets from octet 3
    assert header[2] == 0b10000100
    assert header[3:5] == b"AB"
    seven = dmr_pdu.talker_alias_lcs("A", "7bit")[0]
    # 7-bit: the first character starts in octet 2's last bit
    assert seven[2] == 0b00000011 and seven[3] >> 2 == 0b000001


@pytest.mark.parametrize("fmt, units, blocks", [
    ("7bit", 7, 0), ("7bit", 8, 1), ("7bit", 15, 1), ("7bit", 23, 2),
    ("7bit", 24, 3), ("utf8", 6, 0), ("utf8", 7, 1), ("utf8", 13, 1),
    ("utf8", 20, 2), ("utf8", 21, 3), ("utf16", 3, 0), ("utf16", 4, 1),
    ("utf16", 6, 1), ("utf16", 10, 2), ("utf16", 11, 3)])
def test_talker_alias_blocks_are_as_clause_5_4_3_counts_them(fmt, units,
                                                             blocks):
    assert len(dmr_pdu.talker_alias_lcs("x" * units, fmt)) == 1 + blocks


def test_a_talker_alias_too_long_is_refused():
    with pytest.raises(ValueError):
        dmr_pdu.talker_alias_lcs("x" * 28, "utf8")
    with pytest.raises(ValueError):
        dmr_pdu.talker_alias_lcs("é", "7bit")


def test_a_talker_alias_missing_a_block_is_incomplete():
    lcs = alias_lcs(dmr_pdu.talker_alias_lcs("Test Radio N0CALL", "iso8"))
    del lcs[5]
    alias = dmr_pdu.talker_alias_text(lcs)
    assert alias["text"] == "Test R" and not alias["complete"]
    assert dmr_pdu.talker_alias_text({}) is None


def test_csbks_carry_their_fields():
    act = dmr_pdu.parse_csbk(dmr_pdu.bs_dwn_act(2630423))
    assert (act["name"], act["bs_address"], act["source_id"],
            act["last_block"]) == ("BS_Dwn_Act", 0xFFFFFF, 2630423, True)
    req = dmr_pdu.parse_csbk(dmr_pdu.uu_v_req(RADIO, 7654321))
    assert (req["name"], req["source_id"], req["target_id"]) == (
        "UU_V_Req", RADIO, 7654321)
    ans = dmr_pdu.parse_csbk(dmr_pdu.uu_ans_rsp(7654321, RADIO))
    assert (ans["name"], ans["answer"]) == ("UU_Ans_Rsp", 0x20)
    nack = dmr_pdu.parse_csbk(dmr_pdu.nack_rsp(
        7654321, RADIO, dmr_pdu.CSBKO_UNDEFINED,
        dmr_pdu.REASON_NOT_SUPPORTED))
    assert (nack["name"], nack["reason"], nack["service_type"],
            nack["source_id"], nack["target_id"]) == (
        "NACK_Rsp", 0x21, 0x3E, 7654321, RADIO)
    pre = dmr_pdu.parse_csbk(dmr_pdu.pre_csbk(RADIO, 7654321, 2, data=True))
    assert (pre["name"], pre["data_follows"], pre["blocks_to_follow"]) == (
        "Pre_CSBK", True, 2)
    odd = dmr_pdu.parse_csbk(dmr_pdu.csbk(dmr_pdu.CSBKO_UNDEFINED, bytes(8)))
    assert odd["name"] == "unknown"


def test_a_csbk_goes_out_with_its_masked_crc():
    block = dmr_pdu.bs_dwn_act(1)
    sent = dmr_pdu.csbk_octets(block)
    crc = dmr_fec.crc_ccitt(dmr_pdu._bits(block))
    assert int.from_bytes(sent[10:], "big") == crc ^ 0xA5A5


@pytest.mark.parametrize("octets, blocks, pad", [(1, 1, 7), (8, 1, 0),
                                                 (9, 2, 11), (40, 4, 4)])
def test_an_unconfirmed_packet_announces_its_blocks_and_pad(octets, blocks,
                                                            pad):
    payload = bytes(range(octets))
    header = dmr_pdu.parse_data_header(dmr_pdu.unconfirmed_header(
        RADIO, 7654321, octets))
    assert (header["format"], header["blocks"], header["pad_octets"],
            header["source_id"], header["destination_id"]) == (
        "unconfirmed", blocks, pad, RADIO, 7654321)
    sent = dmr_pdu.data_blocks(payload)
    assert len(sent) == blocks and all(len(b) == 12 for b in sent)
    got = dmr_pdu.parse_data_blocks(header, sent)
    assert got["payload"] == payload.hex() and got["crc_ok"]
    bad = [bytes([sent[0][0] ^ 1]) + sent[0][1:]] + sent[1:]
    assert not dmr_pdu.parse_data_blocks(header, bad)["crc_ok"]


def test_the_pad_octet_count_takes_its_fifth_bit_from_octet_0():
    header = dmr_pdu.unconfirmed_header(1, 2, 21)  # 3 blocks, 11 pad
    assert dmr_pdu.parse_data_header(header)["pad_octets"] == 11
    header = bytes([0x12, 0x40 | 0x1]) + bytes(8)
    assert dmr_pdu.parse_data_header(header)["pad_octets"] == 17


@pytest.mark.parametrize("fmt, text", [("iso8859-1", "Grüße aus Bern"),
                                       ("utf16be", "Hi ñ"),
                                       ("utf8", "73 de N0CALL ✓")])
def test_defined_short_data_carries_text(fmt, text):
    dd = dmr_pdu.DD_FORMATS[fmt]
    payload = dmr_pdu.text_payload(text, dd)
    raw = dmr_pdu.defined_short_data_header(RADIO, TALKGROUP, len(payload),
                                            dd, group=True)
    header = dmr_pdu.parse_data_header(raw)
    assert (header["format"], header["sap"], header["dd_format"],
            header["group"], header["full_message"]) == (
        "defined_short_data", 10, dd, True, True)
    got = dmr_pdu.parse_data_blocks(header, dmr_pdu.data_blocks(payload))
    assert got["text"] == text and got["crc_ok"]


# Capacity Plus: synthetic vectors only, built bit by bit from the layout
# dmr_pdu describes

def test_lsns_name_a_repeater_and_a_timeslot():
    assert [dmr_pdu.cap_plus_lsn(n) for n in (1, 2, 3, 16)] == [
        (1, 1), (1, 2), (2, 1), (8, 2)]


def test_a_quiet_site_status_is_one_csbk_with_its_rest_channel():
    (block,) = dmr_pdu.cap_plus_status(rest_lsn=3, timeslot=2)
    # LB and opcode 0x3E, FID 0x10; single segment (11), TS2, rest 3
    assert block[:3] == bytes([0xBE, 0x10, 0b11100011])
    parsed = dmr_pdu.parse_csbk(block)
    assert (parsed["name"], parsed["segment"], parsed["timeslot"],
            parsed["rest_lsn"], parsed["rest_lsn_high_bit"]) == (
        "CapPlus_Channel_Status", "single", 2, 3, False)
    assert (parsed["busy"], parsed["private"]) == ({}, {})


def test_busy_slots_carry_the_low_bits_of_their_talkgroups():
    (block,) = dmr_pdu.cap_plus_status(1, 1, busy={3: 74, 4: 0x1234})
    # Bitmap: LSNs 3 and 4 of the first bank, MSB first; their talkgroups
    assert block[3:6] == bytes([0b00110000, 74, 0x34])
    assert dmr_pdu.parse_csbk(block)["busy"] == {3: 74, 4: 0x34}


def test_rest_lsn_16_needs_bit_19():
    (block,) = dmr_pdu.cap_plus_status(16, 1)
    parsed = dmr_pdu.parse_csbk(block)
    assert parsed["rest_lsn"] == 16 and parsed["rest_lsn_high_bit"]
    assert block[2] & 0x0F == 0  # what a four-bit reading would give


def test_a_long_status_goes_out_in_segments_and_joins():
    busy = {1: 10, 2: 20, 5: 50, 7: 70, 9: 90, 12: 120, 16: 160}
    private = {3: 0xBEEF, 6: 0x1234}
    blocks = dmr_pdu.cap_plus_status(5, 2, busy=busy, private=private)
    segments = [dmr_pdu.parse_csbk(b)["segment"] for b in blocks]
    assert segments == ["first", "continuation", "last"]
    joiner = dmr_pdu.CapPlusStatus()
    results = [joiner.take(b) for b in blocks]
    assert results[:2] == [None, None]
    whole = results[2]
    assert (whole["rest_lsn"], whole["timeslot"], whole["segments"]) == (
        5, 2, 3)
    assert whole["busy"] == busy and whole["private"] == private


def test_a_segment_without_its_first_is_dropped():
    blocks = dmr_pdu.cap_plus_status(5, 1, busy={n: n for n in range(1, 9)})
    joiner = dmr_pdu.CapPlusStatus()
    assert joiner.take(blocks[-1]) is None
    assert joiner.take(blocks[0]) is None
    assert joiner.take(blocks[-1])["busy"] == {n: n for n in range(1, 9)}


def test_a_single_csbk_names_talkgroups_that_do_not_fit_as_unknown():
    # Seven octets: bitmap, six talkgroups; the seventh and eighth don't fit
    activity = dmr_pdu.parse_cap_plus_activity(bytes([0xFF, 1, 2, 3, 4, 5,
                                                      6]))
    assert activity["busy"] == {1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: 6,
                                7: None, 8: None}


def test_a_cap_plus_preamble_names_its_16_bit_addresses():
    block = dmr_pdu.csbk(dmr_pdu.CAP_PLUS_PREAMBLE,
                         bytes([0x80, 2, 0, 0x12, 0x34, 0x0B, 0x56, 0x78]),
                         fid=dmr_pdu.FID_MOTOROLA)
    parsed = dmr_pdu.parse_csbk(block)
    assert block[:2] == bytes([0xBD, 0x10])
    assert (parsed["name"], parsed["data_follows"], parsed["group"],
            parsed["blocks_to_follow"], parsed["target_id"],
            parsed["source_id"], parsed["rest_lsn"]) == (
        "CapPlus_Preamble", True, False, 2, 0x1234, 0x5678, 11)


def test_other_manufacturers_csbks_stay_opaque():
    parsed = dmr_pdu.parse_csbk(dmr_pdu.csbk(0x3E, bytes(8), fid=0x68))
    assert parsed["name"] == "manufacturer" and "rest_lsn" not in parsed


# Motorola MNIS packets: synthetic vectors only

def ars_registration(device: str) -> bytes:
    body = bytes([0xF0, 0x20, len(device)]) + device.encode() + bytes(2)
    return len(body).to_bytes(2, "big") + body


def test_an_mnis_packet_round_trips_with_its_ars_registration():
    payload = ars_registration(str(RADIO))
    raw, proprietary, blocks = dmr_pdu.mnis_packet(RADIO, 10000, 0x33,
                                                   0x1234, payload)
    header = dmr_pdu.parse_data_header(raw)
    assert (header["sap"], header["blocks"]) == (9, len(blocks) + 1)
    ph = dmr_pdu.parse_data_header(proprietary)
    assert ph["format"] == "proprietary" and ph["mnis"]
    got = dmr_pdu.parse_mnis(header, proprietary, blocks)
    assert got["crc_ok"] and got["payload"] == payload.hex()
    assert (got["app_name"], got["packet_number"], got["source_port"],
            got["source_ip"]) == ("ars", 0x1234, 4005, "12.47.101.75")
    ars = got["ars"]
    assert (ars["valid"], ars["pdu"], ars["event"], ars["device"],
            ars["user"], ars["password"]) == (
        True, "device_registration", 1, str(RADIO), "", "")


def test_the_mnis_crc_is_not_the_standard_one():
    raw, proprietary, blocks = dmr_pdu.mnis_packet(RADIO, 10000, 0x11, 7,
                                                   bytes(range(30)))
    header = dmr_pdu.parse_data_header(raw)
    assert not dmr_pdu.parse_data_blocks(header, blocks)["crc_ok"]
    renumbered = proprietary[:6] + bytes([proprietary[6] ^ 1]) \
        + proprietary[7:]
    assert not dmr_pdu.parse_mnis(header, renumbered, blocks)["crc_ok"]


def test_the_mnis_crc_leaves_the_last_pad_octet_out():
    # A confirmed rate 3/4 registration, one block, from a separate script
    proprietary = bytes.fromhex("1f100201331234" "0009f0")
    data = bytes.fromhex("2004313030310000" "00000000" "174876ff")
    header = {"pad_octets": 4, "source_id": 1001, "destination_id": 10000,
              "group": False}
    got = dmr_pdu.parse_mnis(header, proprietary, [data])
    assert got["crc_ok"] and got["ars"]["device"] == "1001"
    padded = data[:11] + b"\xff" + data[12:]
    assert dmr_pdu.parse_mnis(header, proprietary, [padded])["crc_ok"]
    padded = data[:10] + b"\xff" + data[11:]
    assert not dmr_pdu.parse_mnis(header, proprietary, [padded])["crc_ok"]


def test_an_ars_query_has_no_strings():
    ars = dmr_pdu.parse_ars(bytes([0x00, 0x01, 0x74]))
    assert (ars["valid"], ars["pdu"], ars["acknowledge"]) == (
        True, "query", True)
    assert "device" not in ars


# Text messages over IP, checked against the firmware: each vector is the
# bursts' 12 octets (the header's with its CRC) that OpenRTX's
# dmrData_buildText (DataControl.c) built for the same message, from
# 1234567 with IPv4 identification 7
FIRMWARE_TEXT = "Hello Zürich ✓"
FIRMWARE_PACKETS = {
    ("etsi", 91, True, False, 0, 0): (
        "824800005b12d68786000c2a 4500003c000700004011b6b5 "
        "0c12d687e100005b13981398 0028e81e000d000a00480065 "
        "006c006c006f0020005a00fc 007200690063006800202713 "
        "00000000000000003c5a2978"),
    ("etsi", RADIO, False, True, 5, 0): (
        "43462f654b12d68787509d61 00a14500003c000700004011 "
        "03b026970c12d6870c2f654b 05031398139800285800000d "
        "078d000a00480065006c006c 0976006f0020005a00fc0072 "
        "0acf00690063006800202713 0dc30000000000005a48dde4"),
    ("tms", RADIO, False, False, 0, 9): (
        "02422f654b12d68786007515 450000420007000040112691 "
        "0c12d6870c2f654b0fa70fa7 002e08db0024a00089040d00 "
        "0a00480065006c006c006f00 20005a00fc00720069006300 "
        "68002000132700008c171dcf"),
    ("tms", RADIO, False, True, 2, 9): (
        "43402f654b12d6878720b97e 01a045000042000700004011 "
        "02ed26910c12d6870c2f654b 04380fa70fa7002e08db0024 "
        "0742a00089040d000a004800 096365006c006c006f002000 "
        "0b355a00fc00720069006300 0dec680020001327a7735e0b"),
}


@pytest.mark.parametrize("key", FIRMWARE_PACKETS)
def test_text_packets_are_built_as_the_firmware_builds_them(key):
    fmt, dst, group, confirmed, ns, seq = key
    header, blocks = dmr_pdu.text_packet(
        1234567, dst, FIRMWARE_TEXT, fmt, group=group, confirmed=confirmed,
        send_sequence=ns, tms_sequence=seq, ident=7)
    sent = [dmr_pdu.data_header_octets(header).hex()] + [b.hex()
                                                         for b in blocks]
    assert " ".join(sent) == FIRMWARE_PACKETS[key]


@pytest.mark.parametrize("key", FIRMWARE_PACKETS)
def test_text_packets_parse_back_to_their_fields(key):
    fmt, dst, group, confirmed, ns, seq = key
    header, blocks = dmr_pdu.text_packet(
        1234567, dst, FIRMWARE_TEXT, fmt, group=group, confirmed=confirmed,
        send_sequence=ns, tms_sequence=seq, ident=7)
    h = dmr_pdu.parse_data_header(header)
    assert h["format"] == ("confirmed" if confirmed else "unconfirmed")
    assert h["response_requested"] == confirmed
    if confirmed:
        assert h["send_sequence"] == ns
    got = dmr_pdu.parse_data_blocks(h, blocks)
    assert got["crc_ok"] and got["text"] == FIRMWARE_TEXT
    assert got["text_format"] == fmt
    udp = got["udp"]
    assert (udp["source_id"], udp["destination_id"], udp["group"]) == (
        1234567, dst, group)
    assert udp["source_ip"] == "12.18.214.135"
    assert udp["ip_checksum_ok"] and udp["udp_checksum_ok"]
    port = {"etsi": 5016, "tms": 4007}[fmt]
    assert udp["source_port"] == udp["destination_port"] == port


def test_a_talkgroups_address_is_on_the_group_network():
    assert dmr_pdu.ip_address(91, group=True) == (225 << 24) | 91
    assert dmr_pdu.ip_address(0x2F6DCB) == (12 << 24) | 0x2F6DCB


def test_a_confirmed_block_that_fails_its_crc9_is_left_out():
    header, blocks = dmr_pdu.text_packet(1, 2, "lost block", "etsi",
                                         confirmed=True)
    h = dmr_pdu.parse_data_header(header)
    bad = [blocks[0], bytes([blocks[1][0]]) + bytes([blocks[1][1] ^ 1])
           + blocks[1][2:]] + blocks[2:]
    got = dmr_pdu.parse_data_blocks(h, bad)
    assert got["crc9_failed"] == 1 and 1 not in got["serials"]
    assert not got["crc_ok"] and "text" not in got


def test_confirmed_blocks_out_of_order_or_repeated_are_put_in_order():
    header, blocks = dmr_pdu.text_packet(1, 2, "in any order", "etsi",
                                         confirmed=True)
    h = dmr_pdu.parse_data_header(header)
    shuffled = blocks[::-1] + blocks[:1]
    got = dmr_pdu.parse_data_blocks(h, shuffled)
    assert got["crc_ok"] and got["text"] == "in any order"


def test_tms_asks_for_its_acknowledgement_in_the_header():
    payload = dmr_pdu.tms_text("ack me", sequence=12, ack=True)
    assert payload[2] == 0xE0 and payload[4] == 0x80 | 12
    got = dmr_pdu.parse_text(4007, payload)
    assert got["tms_ack_requested"] and got["tms_sequence"] == 12
    assert got["text"] == "ack me" and not got["tms_ack"]


@pytest.mark.parametrize("sequence, octets", [(10, "0003bf000a"),
                                              (126, "0004bf009e60")])
def test_a_tms_acknowledgement_names_the_sequence_number(sequence, octets):
    assert dmr_pdu.tms_ack(sequence).hex() == octets
    got = dmr_pdu.parse_text(4007, bytes.fromhex(octets))
    assert got["tms_ack"] and got["tms_sequence"] == sequence


def test_text_drops_carriage_returns_and_ends_at_a_nul():
    payload = ("\r\nline one\r\nline two\0junk").encode("utf-16-be")
    assert dmr_pdu.parse_text(5016, payload)["text"] == \
        "line one\nline two"


def test_a_response_header_is_built_as_the_firmware_builds_it():
    # dmrDataHeader_build: an ACK of N(S) 5 from 3106123 to 1234567
    header = dmr_pdu.response_header(RADIO, 1234567, dmr_pdu.RESPONSE_ACK,
                                     dmr_pdu.ACK_TYPE, 5)
    assert dmr_pdu.data_header_octets(header).hex() == \
        "014012d6872f654b000df9bc"
    got = dmr_pdu.parse_data_header(header)
    assert (got["format"], got["response"], got["response_type"],
            got["status"], got["source_id"], got["destination_id"],
            got["blocks"]) == ("response", "ack", 1, 5, RADIO, 1234567, 0)


def test_a_sack_has_a_block_of_retry_flags():
    header = dmr_pdu.response_header(RADIO, 1, dmr_pdu.RESPONSE_SACK, 0, 3,
                                     blocks=1)
    got = dmr_pdu.parse_data_header(header)
    assert (got["response"], got["blocks"]) == ("sack", 1)


def test_a_udp_datagram_that_is_not_ipv4_udp_is_none():
    good = dmr_pdu.udp_datagram(1, 2, 5016, 5016, b"hi")
    assert dmr_pdu.parse_udp_datagram(good)["payload"] == b"hi".hex()
    assert dmr_pdu.parse_udp_datagram(b"\x60" + good[1:]) is None
    assert dmr_pdu.parse_udp_datagram(good[:9] + b"\x06" + good[10:]) is None
    assert dmr_pdu.parse_udp_datagram(good[:20]) is None
