# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     What the ID-5100 suites share: the run's variables, and setting the
...               radio up through its console on a band from the radio file.

*** Variables ***
${BENCH}          ${EMPTY}
${CALIBRATION}    ${EMPTY}
${RADIO}          ${EMPTY}
${FIRMWARE}       ${EMPTY}
${HARDWARE}       ${EMPTY}
${DSP}            ${EMPTY}
# Set by Open ID-5100 Bench: whether the bench drives the radio
${control}        ${None}

*** Keywords ***
Tune
    [Documentation]    Tuner ${tuner} on ${band}'s frequency (the radio file's) in
    ...                ${mode}, the other settings as they are.
    [Arguments]    ${band}    ${mode}    ${tuner}=a
    Use Band    ${band}
    ${st}=    Set Up Radio    ${mode}    tuner=${tuner}
    RETURN    ${st}

Receive
    [Documentation]    Play one call vector into the radio on the current band and
    ...                check it was received as the radio file expects for ${mode}.
    [Arguments]    ${vector}    ${mode}    ${frequency_hz}=${None}
    ${r}=    Receive Call Vector    ${vector}    frequency_hz=${frequency_hz}
    Call Should Have Been Received    ${r}    ${mode}
    RETURN    ${r}

Leave Radio As Found
    [Documentation]    Tuner A on 70cm in FM, where the bench found it.
    IF    ${{ $control is not None }}
        Tune    70cm    fm    a
    END

Open ID-5100 Bench
    Open Bench    ${BENCH}    ${CALIBRATION}    ${RADIO}    ${FIRMWARE}    ${HARDWARE}    dsp=${DSP}
    ${drives}=    Bench Drives The Radio
    Set Suite Variable    ${control}    ${{ True if $drives else None }}
