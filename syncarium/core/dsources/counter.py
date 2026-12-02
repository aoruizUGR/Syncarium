import queue
import re
import signal
import threading
import time

import pyvisa as visa
from pyvisa.resources import MessageBasedResource

from .datasource import DataSource

# Expected resource format: GPIB0::1::INSTR, USB0::0x0957::0xA10A::..., TCPIP0::host::instr
_RESOURCE_PATTERN = re.compile(
    r"^(?:GPIB|USB|TCPIP|ASRL)\S+::\d+\w*::\S*"
)


class CounterDataSource(DataSource):
    def __init__(self, name: str, queue: queue.Queue, event: threading.Event, resource_name: str) -> None:
        super().__init__(name, queue, event)
        if not isinstance(resource_name, str) or not _RESOURCE_PATTERN.match(resource_name):
            raise ValueError(f"Invalid VISA resource name format: {resource_name}")
        self.resource_name = resource_name

    def run(self) -> None:
        signal.signal(signal.SIGINT, signal.SIG_IGN)

        instr = visa.ResourceManager().open_resource(self.resource_name)
        if not isinstance(instr, MessageBasedResource):
            raise ValueError("Instrument is not a message-based resource")

        instr.read_termination = instr.write_termination = "\n"
        instr.timeout = 10 * 1e3

        # SCPI configuration for Keysight 34410A/3446xA (nanosecond resolution counter)
        for cmd in (
            "*RST",
            "SYST:TIM 2.0E0",
            "CONF:TINT (@1),(@2)",
            "INP1:COUP DC; IMP 50; RANG 5; LEV 2.0; SLOP NEG",
            "INP2:COUP DC; IMP 50; RANG 5; LEV 1.5; SLOP POS",
        ):
            instr.write(cmd)

        while not self.event.is_set():
            try:
                instr.query("*OPC?")
                value = instr.query("READ?")
                self.send_metric(time.time_ns(), "offset_hw", value)
            except Exception as e:
                print(f"[{self.name}] Counter error (will retry): {e}")
                time.sleep(1)
