# SPDX-FileCopyrightText: Copyright 2026 OpenRTX Contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""
A radio's text console: commands sent on a serial port and the lines it
answers, for radios a run drives itself instead of asking the operator.

The ID-5100's main CPU has one (platform/targets/ID5100_main/console.cpp on
the OpenRTX fork's id5100 branches): 38400 8N1, a command per line ended by
CR. Commands the console parses itself end with "ok" or "?"; the others
(dsp, phy, call, ids, mem, dspfw) print their lines and nothing after, so
each command has its own last line to wait for and its own timeout. A
reader thread takes every byte the radio sends, so a command that never
ends (or a radio that prints on its own) can't hang the run: a command
returns what came within its timeout, and every byte goes to the log.

SerialConsole talks to a radio; SimConsole answers as a radio would, from
canned replies, so the suites run without hardware.
"""

import os
import re
import select
import termios
import threading
import time
import tty
from dataclasses import dataclass
from pathlib import Path

# A tokenized command's verdict line
VERDICT = re.compile(r"^(ok|\?)$")


@dataclass(frozen=True)
class Spec:
    """How a command ends: the line that ends it, and how long it may take."""

    end: re.Pattern
    timeout_s: float


def _spec(end: str, timeout_s: float) -> Spec:
    return Spec(re.compile(end), timeout_s)


# Longest prefix first. The end patterns are each command's last line in
# console.cpp; an error line ends a command too.
ID5100_SPECS: list[tuple[str, Spec]] = sorted([
    ("dspfw check", _spec(r"^codec2 overlay: |^DSPFW CHECK (?!ORTX )", 8)),
    ("dsp voc selftest c2", _spec(r"^dsp voc selftest2 (cycles|-?\d+$)", 20)),
    ("dsp voc selftest2", _spec(r"^dsp voc selftest2 (cycles|-?\d+$)", 20)),
    ("dsp voc selftest", _spec(r"^dsp voc selftest (imbe ref|-?\d+$)", 20)),
    ("dsp m17 selftest", _spec(r"^dsp selftest (peaks|-?\d+ flags)", 20)),
    ("dsp m17 st", _spec(r"^dsp st (fsk|none)", 3)),
    ("dsp m17 pol", _spec(r"^m17 pol=", 3)),
    ("dsp m17", _spec(r"^m17 rtx call |^m17 rx=|^\?$", 3)),
    ("dsp voc", _spec(r"^dsp voc (dmr frames|p25 locks)|^\?$", 4)),
    ("dsp", _spec(r"^firmware ", 4)),
    ("phy trace", _spec(r"^phy trace \d+ flips", 4)),
    ("phy", _spec(r"^phy want ", 3)),
    ("call", _spec(r"^call mode ", 3)),
    ("ids", _spec(r"^ids (dmr |ERR)", 3)),
    ("mem", _spec(r"^mem heap ", 3)),
    # dv txtest keys up to 3 s, then the terminator, txd and the mode's lines
    ("dv txtest", _spec(VERDICT.pattern, 12)),
], key=lambda item: -len(item[0]))
# Commands the bench never sends to the ID-5100: QEMU-only stand-ins that
# wedge a real radio (`dsp voc route 1` left the player unarmed and the
# next `voice` hung the console, 2026-12-18), and commands that write Icom's
# EEPROM data or hand a CPU to a loader outside the flasher
ID5100_REFUSED = ("dsp voc route", "dsp voc spk", "dsp m17 fake",
                  "dsp m17 hello", "J ", "eeinit", "eerestore", "bootloader",
                  "dsp hold", "subfw", "memdump", "eedump")
# Anything else: the console's own parser answers ok or ?
DEFAULT_SPEC = _spec(VERDICT.pattern, 3)
# After a command's last line, how long lines keep counting as its own:
# a build may add a line after the one a pattern names (dsp voc's dmr line
# comes after its p25 one only in builds with DMR audio statistics)
GRACE_S = 0.25


def spec_for(command: str, specs=ID5100_SPECS) -> Spec:
    """How the command ends, by its longest matching prefix."""
    for prefix, spec in specs:
        if command == prefix or command.startswith(prefix + " "):
            return spec
    return DEFAULT_SPEC


class ConsoleTimeout(RuntimeError):
    """A command whose last line didn't come in time."""

    def __init__(self, command: str, timeout_s: float, lines: list[str]):
        self.command, self.lines = command, lines
        got = "\n".join(lines[-5:]) if lines else "nothing"
        super().__init__(f"{command!r}: no end within {timeout_s:g} s; "
                         f"last lines:\n{got}")


class Console:
    """A radio console: commands, and the lines that came back."""

    def __init__(self, specs=ID5100_SPECS, refused=ID5100_REFUSED):
        self.specs = specs
        self.refused = tuple(refused)
        self._lines: list[tuple[float, str]] = []
        self._cond = threading.Condition()
        self.transcript: list[dict] = []

    def _add_line(self, text: str) -> None:
        text = text.strip("\r\n\x00 ")
        if not text:
            return
        with self._cond:
            self._lines.append((time.monotonic(), text))
            self._cond.notify_all()

    def _send(self, text: str) -> None:
        raise NotImplementedError

    def lines_since(self, index: int) -> list[str]:
        with self._cond:
            return [t for _, t in self._lines[index:]]

    def mark(self) -> int:
        """Where the next line will be, for lines_since."""
        with self._cond:
            return len(self._lines)

    def command(self, text: str, timeout_s: float | None = None,
                end: str | None = None, check: bool = True) -> list[str]:
        """
        Send a command and return the lines up to and including its last
        one. `end` and `timeout_s` override the command's own. With check,
        a command that doesn't end in time raises ConsoleTimeout, and one
        the console refused ("?") raises ValueError.
        """
        for bad in self.refused:
            if text == bad.strip() or text.startswith(bad if bad.endswith(" ")
                                                      else bad + " ") \
                    or text == bad:
                raise ValueError(f"{text!r}: the bench doesn't send this to "
                                 "a real radio")
        spec = spec_for(text, self.specs)
        pattern = re.compile(end) if end else spec.end
        timeout_s = spec.timeout_s if timeout_s is None else float(timeout_s)
        start = self.mark()
        sent = time.monotonic()
        self._send(text)
        deadline = sent + timeout_s
        found = None
        with self._cond:
            while True:
                lines = [t for _, t in self._lines[start:]]
                found = next((i for i, t in enumerate(lines)
                              if pattern.search(t)), None)
                if found is not None:
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(min(left, 0.1))
        if found is not None:
            # Lines the command printed after the matched one, until quiet
            seen = len(lines)
            quiet = time.monotonic() + GRACE_S
            with self._cond:
                while time.monotonic() < quiet:
                    self._cond.wait(quiet - time.monotonic())
                    now = len(self._lines) - start
                    if now != seen:
                        seen = now
                        quiet = time.monotonic() + GRACE_S
                lines = [t for _, t in self._lines[start:]]
        self.transcript.append({"command": text, "lines": lines,
                                "seconds": round(time.monotonic() - sent, 3),
                                "ended": found is not None})
        if check and found is None:
            raise ConsoleTimeout(text, timeout_s, lines)
        if check and lines and lines[-1] == "?":
            raise ValueError(f"{text!r}: the radio's console refused it (?)")
        return lines

    def wait_for(self, pattern: str, timeout_s: float,
                 since: int | None = None) -> str | None:
        """The first line matching pattern since a mark, waiting for it."""
        rx = re.compile(pattern)
        start = self.mark() if since is None else since
        deadline = time.monotonic() + timeout_s
        with self._cond:
            while True:
                for _, t in self._lines[start:]:
                    if rx.search(t):
                        return t
                left = deadline - time.monotonic()
                if left <= 0:
                    return None
                self._cond.wait(min(left, 0.1))

    def close(self) -> None:
        """Stop listening."""


class SerialConsole(Console):
    """A radio's console on a serial port; every byte read goes to `log`."""

    def __init__(self, port: str, baud: int = 38400,
                 log: Path | None = None, line_end: str = "\r",
                 specs=ID5100_SPECS):
        super().__init__(specs)
        self.port = port
        self.line_end = line_end.encode("ascii")
        speed = getattr(termios, f"B{int(baud)}", None)
        if speed is None:
            raise ValueError(f"{port}: no standard rate {baud} baud")
        self._fd = os.open(port, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        tty.setraw(self._fd, termios.TCSANOW)
        attrs = termios.tcgetattr(self._fd)
        attrs[4] = attrs[5] = speed
        # 8N1, no flow control, ignore modem lines
        attrs[2] &= ~(termios.CSIZE | termios.PARENB | termios.CSTOPB
                      | getattr(termios, "CRTSCTS", 0))
        attrs[2] |= termios.CS8 | termios.CLOCAL | termios.CREAD
        termios.tcsetattr(self._fd, termios.TCSANOW, attrs)
        termios.tcflush(self._fd, termios.TCIOFLUSH)
        self._log = open(log, "ab") if log else None
        self._partial = b""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read, daemon=True,
                                        name=f"console {port}")
        self._thread.start()

    def _send(self, text: str) -> None:
        data = text.encode("ascii") + self.line_end
        if self._log:
            self._log.write(b"\n>>> " + text.encode("ascii") + b"\n")
            self._log.flush()
        while data:
            try:
                n = os.write(self._fd, data)
            except BlockingIOError:
                time.sleep(0.005)
                continue
            data = data[n:]

    def _read(self):
        while not self._stop.is_set():
            ready, _, _ = select.select([self._fd], [], [], 0.1)
            if not ready:
                continue
            try:
                data = os.read(self._fd, 4096)
            except BlockingIOError:
                continue
            except OSError:
                break
            if not data:
                continue
            if self._log:
                self._log.write(data)
                self._log.flush()
            parts = re.split(rb"\r\n|\n|\r", self._partial + data)
            self._partial = parts.pop()
            for p in parts:
                self._add_line(p.decode("ascii", "replace"))

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=1.0)
        try:
            os.close(self._fd)
        except OSError:
            pass
        if self._log:
            self._log.close()
            self._log = None


class SimConsole(Console):
    """
    A console answering from a table: each command's reply lines, by its
    longest matching prefix, or a function of the command. Commands it
    doesn't know get "?".
    """

    def __init__(self, replies: dict | None = None, specs=ID5100_SPECS):
        super().__init__(specs)
        self.replies = dict(replies or {})
        self.sent: list[str] = []

    def _send(self, text: str) -> None:
        self.sent.append(text)
        reply = None
        for prefix in sorted(self.replies, key=len, reverse=True):
            if text == prefix or text.startswith(prefix + " "):
                reply = self.replies[prefix]
                break
        if callable(reply):
            reply = reply(text)
        if reply is None:
            reply = ["?"]
        if isinstance(reply, str):
            reply = reply.splitlines()
        for line in reply:
            self._add_line(line)


def make_console(cfg: dict | None, log: Path | None = None) -> Console | None:
    """The bench's radio console from its `control:` section, or None."""
    if not cfg:
        return None
    kind = cfg.get("type")
    if kind == "id5100":
        return SerialConsole(cfg["port"], int(cfg.get("baud", 38400)), log)
    if kind == "sim":
        from oat.id5100 import SimID5100Console
        return SimID5100Console()
    raise ValueError(f"unknown control type {kind!r}: id5100 or sim")


# Parsing ------------------------------------------------------------------

_NUM = re.compile(r"^-?(0x[0-9A-Fa-f]+|\d+(\.\d+)?|inf)$")


def _value(text: str):
    if _NUM.match(text):
        if text.lower().startswith(("0x", "-0x")):
            return int(text, 0)
        if "." in text or "inf" in text:
            return float(text)
        return int(text)
    return text


def fields(line: str, prefix: str = "") -> dict:
    """
    The name/value pairs of a console line after its prefix: "name=value"
    and "name value" (a word followed by a number), as in
    "dsp voc dmr frames 504 refused 0" or "codec dsp starts=1 fails=0".
    Numbers come back as ints; text in parentheses after a pair, as in
    "vec 1 (960A228E fec 0)", is kept under "<name>_detail".
    """
    if prefix and line.startswith(prefix):
        line = line[len(prefix):]
    tokens = re.findall(r"\([^)]*\)|\S+", line)
    out, last, i = {}, None, 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("("):
            if last:
                out[f"{last}_detail"] = tok[1:-1]
            i += 1
        elif "=" in tok:
            k, v = tok.split("=", 1)
            out[k] = _value(v)
            last = k
            i += 1
        elif (i + 1 < len(tokens) and _NUM.match(tokens[i + 1])
              and not _NUM.match(tok)):
            out[tok] = _value(tokens[i + 1])
            last = tok
            i += 2
        else:
            i += 1
    return out


def find_line(lines: list[str], prefix: str) -> str | None:
    """The last line starting with prefix."""
    for line in reversed(lines):
        if line.startswith(prefix):
            return line
    return None
