# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     Receiving each digital mode from recorded calls (the call vectors:
...               protocol-valid DMR, P25 and D-STAR calls with real speech, and an
...               M17 call from m17_hackrf_iq.py), played once into the radio by the
...               bench's transmitter. The radio's own counters show what it made of
...               each: DMR and D-STAR every one of the 504 voice frames (D-STAR's with
...               no FEC corrections), P25 a lock and its frames played, M17 Codec 2
...               started on the DSP (codec 4) without a failure; the call's IDs; and
...               never an overrun or underrun on the DSP's input. DMR is checked on
...               the first call after boot, across moves between the bands, and from
...               a repeater (BS) on a split channel; the modes are then cycled, and
...               the heap's low-water mark checked after them.
Library           oat.robot_library.OpenRTXAcceptance
Resource          id5100.resource
Suite Setup       Open ID-5100 Bench
Suite Teardown    Run Keywords    Leave Radio As Found    AND    Close Bench
Test Tags         rx    needs:control    needs:sdr

*** Test Cases ***
DMR First Call After Boot
    [Documentation]    RX-1: the first DMR call the radio hears after booting plays
    ...                all its frames. The radio reboots first where its console has
    ...                `reboot`; otherwise the test skips when the radio has already
    ...                decoded DMR since it booted (run it after flashing, or after a
    ...                power cycle).
    [Tags]    mode:dmr    full    boot
    ${c}=    Radio Counters
    IF    ${c}[dmr][frames] > 0    Reboot Radio
    Tune    70cm    dmr
    Set Radio IDs    cc 1
    ${c}=    Radio Counters
    Skip If    ${c}[dmr][frames] > 0
    ...    The radio has decoded ${c}[dmr][frames] DMR frames since it booted
    Receive    dmr_call    dmr

DMR Call On 70cm
    [Documentation]    RX-2: a direct (MS) DMR call, CC 1, TG 9 from 1234567.
    [Tags]    mode:dmr    smoke    full
    Tune    70cm    dmr
    Set Radio IDs    cc 1
    Receive    dmr_call    dmr

DMR Across Band Moves
    [Documentation]    RX-3: DMR calls on 70cm, then 2m, then 70cm again: each plays
    ...                every frame after the move between the bands.
    [Tags]    mode:dmr    full
    Tune    70cm    dmr
    Receive    dmr_call    dmr
    Tune    2m    dmr
    Receive    dmr_call    dmr
    Tune    70cm    dmr
    Receive    dmr_call    dmr

DMR Repeater Call On A Split Channel
    [Documentation]    RX-4: the same call from a repeater (BS-sourced, TS1, TS2 idle)
    ...                on a split channel (TX at the radio file's repeater split),
    ...                with the radio on TS1, CC 1.
    [Tags]    mode:dmr    full
    ${ids}=    Radio IDs
    Use Band    70cm
    ${rx}=    Evaluate    int(float($FREQUENCY_MHZ) * 1e6)
    ${split}=    Radio Value    id5100    repeater_split_hz
    Set Up Radio    dmr    ${rx}    tx_hz=${{ $rx + $split }}
    Set Radio IDs    ts 1    cc 1
    TRY
        Receive    dmr_call_bs    dmr    ${rx}
    FINALLY
        Set Radio IDs    ts ${ids}[ts]
        Set Up Radio    dmr    ${rx}
    END

D-STAR Call
    [Documentation]    RX-5: N0CALL/TEST to CQCQCQ, DIRECT, message "OPENRTX ID5100
    ...                TEST": 504 frames, every one with no FEC correction.
    [Tags]    mode:dstar    smoke    full
    Tune    70cm    dstar
    Receive    dstar_call    dstar

P25 Call
    [Documentation]    RX-6: 1234567 to TG 1234, NAC 293: the radio locks and plays
    ...                the call's voice.
    [Tags]    mode:p25    smoke    full
    Tune    70cm    p25
    Receive    p25_call    p25

M17 Call
    [Documentation]    RX-7: N0CALL's Codec 2 speech: decoded on the DSP (codec 4),
    ...                its Codec 2 started without a failure.
    [Tags]    mode:m17    smoke    full
    Tune    70cm    m17
    Receive    m17_call    m17

Modes Cycle M17 D-STAR P25 M17
    [Documentation]    RX-8: M17, D-STAR, P25 and M17 again, a call in each: the
    ...                vocoder overlays swap (Codec 2 pushes Icom's AMBE out of the
    ...                window, D-STAR reads it back) and each mode still decodes.
    [Tags]    mode:m17    mode:dstar    mode:p25    full
    Tune    70cm    m17
    ${r}=    Receive    m17_call    m17
    Should Contain    ${r}[overlays_seen]    out    Codec 2 didn't hold the overlay window
    Tune    70cm    dstar
    ${r}=    Receive    dstar_call    dstar
    Should Be Equal    ${r}[after][overlay]    ready    Icom's overlay not back for D-STAR
    Tune    70cm    p25
    Receive    p25_call    p25
    Tune    70cm    m17
    ${r}=    Receive    m17_call    m17
    Should Contain    ${r}[overlays_seen]    out    Codec 2 didn't hold the overlay window

Heap After The Modes
    [Documentation]    RX-9: after the calls in every mode, the heap's least free
    ...                since boot is at least the radio file's min_heap_low_bytes.
    [Tags]    guard    smoke    full
    Heap Low-Water Mark Should Be At Least

Polarity Per Tuner And Band
    [Documentation]    RX-10: the DSP's polarity on each tuner and band after one DMR
    ...                call there, recorded as data (measured on 2026-12-18: A-UHF
    ...                inverted, A-VHF normal, B-UHF normal, B-VHF inverted).
    [Tags]    mode:dmr    full    polarity
    FOR    ${tuner}    IN    a    b
        FOR    ${band}    IN    70cm    2m
            Tune    ${band}    dmr    ${tuner}
            Set Radio IDs    cc 1
            Receive    dmr_call    dmr
            Record Polarity    ${tuner} ${band}
        END
    END
    [Teardown]    Run Keyword If    $control    Tune    70cm    fm    a
