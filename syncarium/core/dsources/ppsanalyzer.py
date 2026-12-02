import time
import queue
import threading
import serial
import re

from datetime import datetime, timedelta
from functools import reduce

from .datasource import DataSource


class PPSAnalyzerDataSource(DataSource):
    """DataSource for TimeStick TSU-6700 via serial UART.

    Reads nanosecond timestamps from up to 9 PPS inputs and emits
    them as metrics (PPS_0, PPS_1, ..., PPS_8).
    """
    NUM_TSU = 9

    REG = {
        "ENABLE": 0x00,
        "POLARITY": 0x08,
        "VERSION": 0x0C,
        "CABLE_DELAY": 0x20,
        "INT_CLEAR": 0x30,
        "INT_ENABLE": 0x34,
        "EVENT_COUNT": 0x38,
        "TS_NS": 0x44,
        "TS_S": 0x48,
    }

    def __init__(self, name: str, queue: queue.Queue, event: threading.Event, serial_port: str = "/dev/ttyUSB1", pps_inputs: list[int] | None = None, cable_delays: list[int] | None = None) -> None:
        super().__init__(name, queue, event)

        if not isinstance(serial_port, str) or not re.match(r"^/dev/tty(S|AMA)", serial_port):
            raise ValueError(f"Invalid serial port: {serial_port}")

        self.port = serial_port
        self.uart = None
        self.pps_inputs = pps_inputs if pps_inputs is not None else list(range(self.NUM_TSU))
        self.cable_delays = cable_delays if cable_delays is not None else [0] * self.NUM_TSU

        for idx in self.pps_inputs:
            if not isinstance(idx, int) or idx < 0 or idx >= self.NUM_TSU:
                raise ValueError(
                    f"PPS input index must be in [0, {self.NUM_TSU}), got {idx}"
                )

        if len(self.pps_inputs) != len(self.cable_delays):
            raise ValueError("'pps_inputs' and 'cable_delays' must have the same length.")

        for idx, delay in enumerate(self.cable_delays):
            if not isinstance(delay, int) or delay < 0:
                raise ValueError(f"Cable delay [{idx}] must be a non-negative int, got {delay}")

        self.tsu_state = [False] * self.NUM_TSU
        self.base_addrs = [0x10000000 * (i + 1) for i in range(self.NUM_TSU)]

    def _checksum(self, data: str) -> str:
        return format(reduce(lambda x, y: x ^ ord(y), data, 0), "X").zfill(2)

    def _comm(self, code: str, fields: list[str] = [], tries: int = 2) -> list[str]:
        for attempt in range(tries):
            try:
                payload = f"{code}{',' if fields else ''}{','.join(fields)}"
                tx = f"${payload}*{self._checksum(payload)}\r\n"
                self.uart.write(tx.encode())
                rx = self.uart.readline().decode().strip()
                if not rx.startswith("$"):
                    raise ValueError("Invalid response format")
                content, received_chk = rx[1:].split("*")
                if received_chk != self._checksum(content):
                    raise ValueError("Checksum mismatch")
                parts = content.split(",")
                if parts[0] == "ER":
                    raise ValueError("Device returned an error")
                return parts[1:]
            except Exception:
                if attempt == tries - 1:
                    raise
                self.uart.close()
                self.uart = serial.Serial(port=self.port, baudrate=1000000, timeout=3)

    def _addr(self, addr: int | str) -> str:
        return addr if isinstance(addr, str) else f"0x{addr:08X}"

    def _read(self, addr: int | str) -> int:
        return int(self._comm("RC", [self._addr(addr)])[1], 16)

    def _write(self, addr: int | str, val: int | str) -> None:
        if not isinstance(val, str):
            val = f"0x{val & 0xFFFFFFFF:08X}"
        self._comm("WC", [self._addr(addr), val])

    def setUp(self) -> None:
        self.uart = serial.Serial(port=self.port, baudrate=1000000, timeout=3)
        self._comm("CC")
        for i, delay in zip(self.pps_inputs, self.cable_delays):
            self.setEnable(i, True)
            self._write(self.base_addrs[i] + self.REG["CABLE_DELAY"], delay)

    def setEnable(self, idx: int, enable: bool) -> None:
        base = self.base_addrs[idx]
        self._write(base + self.REG["ENABLE"], int(enable))
        if enable:
            self._write(base + self.REG["INT_ENABLE"], 1)
            self._write(base + self.REG["INT_CLEAR"], 1)
        self.tsu_state[idx] = enable

    def hasTimestamp(self, idx: int) -> bool:
        return self._read(self.base_addrs[idx] + self.REG["INT_CLEAR"]) > 0

    def getEventCount(self, idx: int) -> int:
        return self._read(self.base_addrs[idx] + self.REG["EVENT_COUNT"])

    def readTimestamp(self, idx: int) -> tuple[int, int]:
        base = self.base_addrs[idx]
        ns = self._read(base + self.REG["TS_NS"])
        s = self._read(base + self.REG["TS_S"])
        self._write(base + self.REG["INT_CLEAR"], 1)
        return s, ns

    def run(self) -> None:
        self.setUp()
        counts = {i: self.getEventCount(i) if self.tsu_state[i] else 0 for i in self.pps_inputs}
        for i in self.pps_inputs:
            if self.tsu_state[i]:
                self.readTimestamp(i)
        nextCycle = datetime.now()
        while not self.event.is_set():
            for i in self.pps_inputs:
                if self.tsu_state[i] and self.hasTimestamp(i):
                    counts[i] = self.getEventCount(i)
                    s, ns = self.readTimestamp(i)
                    if ns > 5e8:
                        s += 1
                        ns -= int(1e9)
                    self.send_metric(time.time_ns(), f"PPS_{i}", ns)
            nextCycle += timedelta(seconds=0.5)
            sleep = (nextCycle - datetime.now()).total_seconds()
            if sleep > 0:
                time.sleep(sleep)

    def stop(self) -> None:
        for i in self.pps_inputs:
            if self.tsu_state[i]:
                self.setEnable(i, False)
        if self.uart:
            self.uart.close()
        super().stop()
