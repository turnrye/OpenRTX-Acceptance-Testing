# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     Received speech is as loud in every mode. The bench says the same two
...               sentences in FM and in each mode of the radio file (voice.modes) and
...               records the speaker line, the volume the same throughout. FM is the
...               reference: its level comes from the deviation alone. The digital modes
...               get speech at the level the transmit suites aim for (${TARGET_DBFS} dBFS).
...               Then once more at a high volume, where nothing may clip.
...
...               A radio the bench drives (the bench file's control) is set up by it; on
...               any other the operator is told what to set.
Library           oat.robot_library.OpenRTXAcceptance
Library           oat.voice_library.VoiceLevels    ${RADIO}    ${BENCH}    ${SPEECH}    8
Suite Setup       Open Levels Bench
Suite Teardown    Close Bench
Test Tags         audio-levels    rx    needs:audio    full
Test Template     Mode Should Sound Like FM

*** Variables ***
${BENCH}          ${EMPTY}
${CALIBRATION}    ${EMPTY}
${RADIO}          ${EMPTY}
${FIRMWARE}       ${EMPTY}
${HARDWARE}       ${EMPTY}
${DSP}            ${EMPTY}
${SPEECH}         ${EMPTY}
${TARGET_DBFS}    -20
${BAND}           70cm

*** Test Cases ***
FM
    fm
M17
    m17
DMR
    dmr
P25
    p25
D-STAR
    dstar
NXDN
    nxdn
YSF
    ysf
TETRA
    tetra

*** Keywords ***
Open Levels Bench
    [Documentation]    Open the bench and measure FM, which the other modes are held to.
    Open Bench    ${BENCH}    ${CALIBRATION}    ${RADIO}    ${FIRMWARE}    ${HARDWARE}    dsp=${DSP}
    Use Band    ${BAND}
    ${driven}=    Bench Drives The Radio
    VAR    ${DRIVEN}    ${driven}    scope=SUITE
    ${even}=    Radio Volume    even
    ${loud}=    Radio Volume    loud
    VAR    ${EVEN}    ${even}    scope=SUITE
    VAR    ${LOUD}    ${loud}    scope=SUITE
    IF    not $driven
        Operator Does    Set the volume to a comfortable level and leave it there to the end
    END
    Put Radio In    fm
    ${fm}=    Measure Received Speech    fm    ${EVEN}
    VAR    ${FM}    ${fm}    scope=SUITE

Put Radio In
    [Arguments]    ${mode}
    IF    $DRIVEN
        Set Up Radio    ${mode}
    ELSE
        Operator Does    Set the radio to ${mode} on ${FREQUENCY_MHZ} MHz, open squelch code and group
    END

Mode Should Sound Like FM
    [Arguments]    ${mode}
    Radio Should Talk In    ${mode}    rx
    Put Radio In    ${mode}
    ${heard}=    Measure Received Speech    ${mode}    ${EVEN}    ${TARGET_DBFS}
    Run Keyword And Continue On Failure    Received Speech Should Be Clean    ${heard}
    Run Keyword And Continue On Failure    Received Speech Should Match    ${heard}    ${FM}
    IF    $LOUD is not None
        ${heard}=    Measure Received Speech    ${mode}    ${LOUD}    ${TARGET_DBFS}
        Received Speech Should Be Clean    ${heard}
    END
