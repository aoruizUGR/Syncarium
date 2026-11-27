
import queue
import signal
import threading
import time

import pyvisa as visa
from pyvisa.resources import MessageBasedResource

from .datasource import DataSource


class CounterDataSource(DataSource):
    def __init__(self, name: str, queue: queue.Queue, event: threading.Event, resource_name: str) -> None:
        super().__init__(name, queue, event)
        self.resource_name = resource_name

    def run(self) -> None:
        signal.signal(signal.SIGINT, signal.SIG_IGN)

        instr = visa.ResourceManager().open_resource(self.resource_name)
        if not isinstance(instr, MessageBasedResource):
            raise ValueError("Instrument is not a message-based resource")

        instr.read_termination = instr.write_termination = "\n"
        instr.timeout = 10 * 1e3
        for cmd in (
            "*RST",
            "SYST:TIM 2.0E0",
            "CONF:TINT (@1),(@2)",
            "INP1:COUP DC; IMP 50; RANG 5; LEV 2.0; SLOP NEG",
            "INP2:COUP DC; IMP 50; RANG 5; LEV 1.5; SLOP POS",
        ):
            instr.write(cmd)

        while not self.event.is_set():
            instr.query("*OPC?")
            value = instr.query("READ?")
            self.send_metric(time.time_ns(), "offset_hw", value)
