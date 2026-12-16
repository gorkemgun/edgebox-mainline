#!/usr/bin/env python3
"""Passively record the serial console (no input is sent).

Usage: serial_capture.py [PORT] [SECONDS] > boot.log

Raw bytes go to stdout unchanged (no decoding, so a console encoding can never
crash it). The port is reopened if it disappears, e.g. across a power cycle.
"""
import sys
import time

import serial

port_name = sys.argv[1] if len(sys.argv) > 1 else "COM3"
duration = int(sys.argv[2]) if len(sys.argv) > 2 else 600

start, total, port = time.time(), 0, None
while time.time() - start < duration:
    try:
        if port is None:
            port = serial.Serial(port_name, 1500000, timeout=1)
        b = port.read(4096)
    except (serial.SerialException, OSError) as e:
        sys.stdout.buffer.write(("\n### port error, reopening: %s ###\n" % e).encode())
        sys.stdout.buffer.flush()
        try:
            port.close()
        except Exception:
            pass
        port = None
        time.sleep(1)
        continue
    if b:
        sys.stdout.buffer.write(b)
        sys.stdout.buffer.flush()
        total += len(b)
print(f"\n### {total} bytes in {time.time() - start:.0f}s ###")
if port:
    port.close()
