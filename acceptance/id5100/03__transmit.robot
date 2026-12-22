# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     Transmitting each digital mode the radio keys (M17, P25, D-STAR and
...               direct-mode DMR), at Low into the bench's pad or dummy load
...               only. Before every key-up the bench checks it may: the bench file's
...               rf_load is a pad or dummy load, the mode keys at Low, the channel is
...               on an amateur band, and the radio acknowledged txpwr at Low; it refuses
...               otherwise. The console's `dv txtest 3000` keys for 3 s while the
...               bench's receiver captures from 1.5 s before; the capture is decoded
...               (txdecode.py for P25 and D-STAR, m17_tx_check.py and oat's decoder for
...               M17) and must carry the radio's IDs with no FEC errors. Tests tagged
...               needs:rtlsdr-offair capture with the off-air RTL-SDR instead, whose
...               level is uncalibrated: decoding only.
Library           oat.robot_library.OpenRTXAcceptance
Resource          id5100.resource
Suite Setup       Open ID-5100 Bench
Suite Teardown    Run Keywords    Leave Radio As Found    AND    Close Bench
Test Tags         tx    needs:control    needs:sdr    full

*** Variables ***
# After tuning, before keying: the mode's vocoder and PHY set up
${SETTLE_S}       3

*** Keywords ***
Key Up And Decode
    [Arguments]    ${mode}    ${receiver}=bench    ${band}=70cm    ${tuner}=a
    ...            ${hz}=${None}
    # The IDs first: setting them reconfigures the radio, and a P25 key-up
    # within about 2 s of that lost half its frames (2026-12-18)
    IF    $mode == 'p25'    Set Radio IDs    p25 1234567 1234
    IF    $mode == 'dmr'    Set Radio IDs    dmr 1234567 9
    Use Band    ${band}
    Set Up Radio    ${mode}    frequency_hz=${hz}    tuner=${tuner}
    Wait Seconds    ${SETTLE_S}
    ${r}=    Capture Radio DV Transmission    ${mode}    receiver=${receiver}
    DV Transmission Should Decode    ${r}
    RETURN    ${r}

Key Up Through Repeater
    [Documentation]    Hear a DMR repeater on ${rx_hz}, then key up on ${tx_hz}.
    [Arguments]    ${rx_hz}    ${tx_hz}
    ${ids}=    Radio IDs
    Set Radio IDs    dmr 1234567 9    ts 1    cc 1
    Set Up Radio    dmr    frequency_hz=${rx_hz}    tx_hz=${tx_hz}
    Wait Seconds    ${SETTLE_S}
    TRY
        Hear Repeater
        ${r}=    Capture Radio DV Transmission    dmr
        Bursts Should Be On The Repeater's Timeslot
        DV Transmission Should Decode    ${r}
    FINALLY
        Forget Repeater
        Set Radio IDs    ts ${ids}[ts]
    END

*** Test Cases ***
M17 Transmission
    [Documentation]    TX-1: M17 at Low: LSF source N0CALL, the radio's callsign.
    [Tags]    mode:m17
    Key Up And Decode    m17

M17 Transmission Right After A Boot
    [Documentation]    TX-8: the first key-up after a boot, which once ended after five
    ...                frames: they went to the DSP faster than its queue takes them.
    [Tags]    mode:m17
    Reboot Radio
    Key Up And Decode    m17

P25 Transmission
    [Documentation]    TX-2: P25 at Low: 1234567 to TG 1234, link control and voice
    ...                with no FEC errors, ending on its TDU.
    [Tags]    mode:p25
    Key Up And Decode    p25

D-STAR Transmission
    [Documentation]    TX-3: D-STAR at Low: header CRC good, MY N0CALL, UR CQCQCQ,
    ...                DIRECT, voice with no bit errors, the end pattern.
    [Tags]    mode:dstar
    Key Up And Decode    dstar

DMR Transmission
    [Documentation]    TX-5: direct-mode DMR at Low: the radio's ID and talkgroup,
    ...                voice with no FEC errors, the PA open for the whole of each
    ...                burst and closed after it. On 70 cm it opens about 6 ms
    ...                early, in the unused slot, for the carrier to settle.
    [Tags]    mode:dmr
    Key Up And Decode    dmr

DMR Transmission On 2 m
    [Documentation]    TX-6: as TX-5 on 2 m, on either tuner.
    [Tags]    mode:dmr
    [Template]    Key Up And Decode
    dmr    band=2m    tuner=a
    dmr    band=2m    tuner=b

DMR Transmission Across 70 cm
    [Documentation]    TX-7: as TX-5 away from 446 MHz. Keying the PA pulls the
    ...                synthesizer, by up to 5 kHz for the first 4 ms of a burst,
    ...                and how far depends on the frequency: 446 MHz alone hid it
    ...                (2026-12-22).
    [Tags]    mode:dmr
    [Template]    Key Up And Decode
    dmr    hz=430500000
    dmr    hz=440000000
    dmr    hz=449500000

DMR Transmission Through A Repeater On 2 m
    [Documentation]    TX-9: a call through a repeater heard just before: on its
    ...                timeslot, the PA within the guards. Until DSP 8e5e989 a
    ...                key-up forgot the repeater's timing (2026-12-22).
    [Tags]    mode:dmr    repeater
    Key Up Through Repeater    144600000    145200000

DMR Transmission Through A Repeater On 70 cm
    [Documentation]    TX-10: as TX-9 on 70 cm, where keying the PA pulls the
    ...                synthesizer and the guard has no room to wait for it.
    [Tags]    mode:dmr    repeater
    [Template]    Key Up Through Repeater
    441000000    446000000
    435000000    440000000
    444500000    449500000

D-STAR Transmission Off-Air
    [Documentation]    TX-4: the same D-STAR key-up heard off-air by the RTL-SDR, as
    ...                the repeater tests will capture an uplink: it must decode.
    [Tags]    mode:dstar    needs:rtlsdr-offair
    Key Up And Decode    dstar    offair
