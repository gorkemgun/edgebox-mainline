#!/usr/bin/env python3
"""Interrupt U-Boot on the serial console and run a list of commands.

Usage: uboot_console.py COMMANDS_FILE [PORT] [BAUD] [WAIT_S] [AFTER_S]

Start it, then reboot or power-cycle the box. It spams Ctrl+C until the `=>`
prompt shows up, then sends each line of COMMANDS_FILE ('#' lines are
comments). If a command prints an error, the rest is skipped and `boot` is sent
so the box falls back to its normal boot. Output after the last command is
logged for AFTER_S seconds.

The box's console USB-UART is powered by the box itself, so a power cycle makes
the serial device disappear and come back. The port is reopened whenever it
fails or stays silent before the prompt is reached.
"""
import os
import sys
import time

import serial

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

CMD_FILE = sys.argv[1]
PORT = sys.argv[2] if len(sys.argv) > 2 else "COM3"
BAUD = int(sys.argv[3]) if len(sys.argv) > 3 else 1500000
WAIT = int(sys.argv[4]) if len(sys.argv) > 4 else 300
AFTER = int(sys.argv[5]) if len(sys.argv) > 5 else 120

ERRORS = (b"Unknown command", b"ERROR", b"Error", b"Bad ", b"error", b"FAILED",
          b"Usage:", b"not found", b"syntax")

with open(CMD_FILE, encoding="utf-8") as f:
    commands = [l.strip() for l in f if l.strip() and not l.strip().startswith("#")]

name = os.path.splitext(os.path.basename(CMD_FILE))[0]
log = open(f"uboot-{time.strftime('%Y%m%d-%H%M%S')}-{name}.log", "w", encoding="utf-8", newline="")
port = None


def open_port():
    global port
    try:
        port = serial.Serial(PORT, BAUD, timeout=0.05)
    except (serial.SerialException, OSError):
        port = None


def close_port():
    global port
    try:
        port.close()
    except Exception:
        pass
    port = None


def read() -> bytes:
    if port is None:
        open_port()
        if port is None:
            time.sleep(0.05)
            return b""
    try:
        return port.read(4096)
    except (serial.SerialException, OSError):
        close_port()
        return b""


def send(b: bytes):
    if port is None:
        return
    try:
        port.write(b)
    except (serial.SerialException, OSError):
        close_port()


def record(b: bytes):
    t = b.decode("utf-8", "replace")
    log.write(t)
    log.flush()
    sys.stdout.write(t)
    sys.stdout.flush()


def mark(m: str):
    record(f"\n##### [{time.strftime('%H:%M:%S')}] {m} #####\n".encode())


def read_until_prompt(timeout: float) -> bytes:
    end, got = time.time() + timeout, bytearray()
    while time.time() < end:
        b = read()
        if b:
            got += b
            record(b)
            if got.rstrip().endswith(b"=>"):
                break
    return bytes(got)


def type_line(cmd: str):
    for ch in cmd:
        send(ch.encode())
        time.sleep(0.002)
    send(b"\r")


mark(f"{len(commands)} commands; waiting on {PORT} @ {BAUD} for up to {WAIT} s")
deadline, buf, at_prompt = time.time() + WAIT, bytearray(), False
last_ctrl_c = last_data = time.time()
while time.time() < deadline and not at_prompt:
    b = read()
    now = time.time()
    if b:
        record(b)
        buf += b
        del buf[:-8192]
        last_data = now
    elif port is not None and now - last_data > 1.5:
        close_port()
        last_data = now
    if now - last_ctrl_c > 0.05:
        send(b"\x03")
        last_ctrl_c = now
    if b"=>" in buf[-256:]:
        send(b"\r")
        at_prompt = b"=>" in read_until_prompt(1.5)
        mark(f"prompt: {at_prompt}")
        if not at_prompt:
            buf.clear()

if at_prompt:
    for i, cmd in enumerate(commands):
        mark(f"command: {cmd}")
        type_line(cmd)
        if i == len(commands) - 1:
            break
        out = read_until_prompt(30 if cmd.startswith(("mmc read", "ext4load")) else 5)
        body = out.split(b"\n", 1)[1] if b"\n" in out else b""
        if any(e in body for e in ERRORS):
            mark("error seen, skipping the rest -> boot")
            type_line("boot")
            break

end = time.time() + AFTER
while time.time() < end:
    b = read()
    if b:
        record(b)
mark("done")
close_port()
