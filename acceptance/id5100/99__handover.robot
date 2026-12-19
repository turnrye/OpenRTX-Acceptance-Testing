# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     Before the radio leaves the bench: the firmware on it refuses DMR
...               transmit, unless DMR transmit has passed on the bench (per-burst
...               gating measured clean, the direct decode and the live repeater test;
...               run with -v DMR_TX_QUALIFIED:true then): where the firmware has the
...               `dmr tx` switch it is set off and read back after a reboot, and in
...               any case `dv txtest` in DMR must answer ERR. Then the radio is idle on tuner
...               A, FM, the 70cm frequency, DMR timeslot 2. Select it with --include
...               handover; it keys nothing.
Library           oat.robot_library.OpenRTXAcceptance
Resource          id5100.resource
Suite Setup       Open ID-5100 Bench
Suite Teardown    Close Bench
Test Tags         handover    needs:control    smoke    full

*** Variables ***
${DMR_TX_QUALIFIED}    false

*** Test Cases ***
DMR Transmit Is Refused
    [Documentation]    HANDOVER-1: in mode dmr, after the key-up checks, `dv txtest`
    ...                answers ERR: a radio leaving the bench can't key DMR on a
    ...                repeater with its PA on through the other slot.
    [Tags]    mode:dmr    guard
    Skip If    '${DMR_TX_QUALIFIED}'.lower() == 'true'    DMR transmit has passed on the bench
    # Firmware with the `dmr tx` switch: off, and still off after a reboot
    Turn DMR Transmit Off
    Tune    70cm    dmr
    DMR Transmit Should Be Refused

Radio Is Idle As Found
    [Documentation]    HANDOVER-2: tuner A on 70cm in FM, DMR timeslot 2.
    [Tags]    guard
    Tune    70cm    fm    a
    Set Radio IDs    ts 2
    ${ids}=    Radio IDs
    Should Be Equal As Integers    ${ids}[ts]    2
