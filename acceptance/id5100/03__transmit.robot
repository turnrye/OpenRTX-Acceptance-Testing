# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     Transmitting each digital mode the radio keys (M17, P25, D-STAR; DMR
...               transmit isn't implemented), at Low into the bench's pad or dummy load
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
    [Arguments]    ${mode}    ${receiver}=bench
    # The IDs first: setting them reconfigures the radio, and a P25 key-up
    # within about 2 s of that lost half its frames (2026-12-18)
    IF    $mode == 'p25'    Set Radio IDs    p25 1234567 1234
    Tune    70cm    ${mode}
    Wait Seconds    ${SETTLE_S}
    ${r}=    Capture Radio DV Transmission    ${mode}    receiver=${receiver}
    DV Transmission Should Decode    ${r}
    RETURN    ${r}

*** Test Cases ***
M17 Transmission
    [Documentation]    TX-1: M17 at Low: LSF source N0CALL, the radio's callsign.
    [Tags]    mode:m17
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

D-STAR Transmission Off-Air
    [Documentation]    TX-4: the same D-STAR key-up heard off-air by the RTL-SDR, as
    ...                the repeater tests will capture an uplink: it must decode.
    [Tags]    mode:dstar    needs:rtlsdr-offair
    Key Up And Decode    dstar    offair
