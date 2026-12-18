# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

*** Settings ***
Documentation     The DSP checking itself: its firmware and Codec 2 overlay, its flash
...               against the kit, and the self-tests that must reproduce the host's
...               results bit for bit: Codec 2, AMBE+2 and IMBE on their vectors, and the
...               M17 physical layer on its recording (CORE IDENTICAL from
...               id5100-dsp's m17selftest.py). Their cycle counts are recorded as
...               metrics. The radio is in FM for all of them.
Library           oat.robot_library.OpenRTXAcceptance
Resource          id5100.resource
Suite Setup       Run Keywords    Open ID-5100 Bench    AND    Tune    70cm    fm
Suite Teardown    Close Bench
Test Tags         selftest    needs:control    smoke    full

*** Variables ***
${DSP_KIT}        ${EMPTY}
${DSP_FLASH_CRC}    ${EMPTY}
# The PHY self-tests (full only) and the host's reports to compare with
${PHY_FLAGS}      0x85,0x88,0x89,0x95,0x98,0x99,0xA5,0xA8,0xC5
${PHY_HOST}       ${EMPTY}

*** Test Cases ***
DSP Runs Our Firmware With Its Codec 2 Overlay
    [Documentation]    SELF-1: `dspfw check` finds our firmware, at the DSP image the
    ...                run names, and its Codec 2 overlay ok.
    ${r}=    DSP Codec 2 Overlay Should Be OK
    Should Start With    ${r}[version]    ${DSP}[:7]    the DSP's hello names another image

DSP Flash Matches The Kit
    [Documentation]    SELF-2: the DSP's own CRC of its Image B area is the kit's
    ...                (DSP_FLASH_CRC, or the README of DSP_KIT).
    [Tags]    guard
    DSP Flash CRC Should Be    ${DSP_FLASH_CRC}    kit=${DSP_KIT}

Codec 2 Self-Test On The DSP
    [Documentation]    SELF-3: `dsp voc selftest c2`: codec 4, its vector and both
    ...                tone hashes the host's.
    [Tags]    mode:m17
    DSP Vocoder Self-Test Should Match    c2

AMBE+2 Self-Test On The DSP
    [Documentation]    SELF-4: `dsp voc selftest2`: codec 3, its vector and both tone
    ...                hashes the host's.
    [Tags]    mode:dmr
    DSP Vocoder Self-Test Should Match    ambe2

IMBE Self-Test On The DSP
    [Documentation]    SELF-5: `dsp voc selftest`: IMBE ran, its tone, both hashes
    ...                the host's, no fallback.
    [Tags]    mode:p25
    DSP Vocoder Self-Test Should Match    imbe

M17 Physical Layer Self-Test On The DSP
    [Documentation]    SELF-6: `dsp m17 selftest`, read by m17selftest.py: CORE
    ...                IDENTICAL to the host's.
    [Tags]    mode:m17
    DSP M17 Self-Test Should Match Host

PHY Self-Tests On The DSP
    [Documentation]    SELF-7: the DMR, P25, D-STAR and auto PHY self-tests
    ...                (PHY_FLAGS), each core identical to the host's reports
    ...                (PHY_HOST, a DSP kit's phy-selftest-host.txt).
    [Tags]    needs:physelftest    -smoke
    Skip If    not $PHY_HOST    No host reports: -v PHY_HOST:<kit>/phy-selftest-host.txt
    DSP PHY Self-Tests Should Match Host    ${PHY_FLAGS}    host=${PHY_HOST}
