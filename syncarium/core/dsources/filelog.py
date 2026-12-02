import os
import re
import time
import queue
import threading

from pathlib import Path
from typing import Generator, TextIO

import path_config.global_paths as global_paths
from .datasource import DataSource


class FileLogDataSource(DataSource):
    ALLOWED_BASES: tuple[Path, ...] = (global_paths.LOG_DIR,)

    def __init__(self, name: str, queue: queue.Queue, event: threading.Event, pattern: str, filepath: str) -> None:
        super().__init__(name, queue, event)
        self.pattern = re.compile(pattern)
        resolved = Path(filepath).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Log file not found: {filepath}")

        for base in self.ALLOWED_BASES:
            try:
                resolved.relative_to(base.resolve())
                break
            except ValueError:
                continue
        else:
            raise ValueError(
                f"Log file must be under allowed bases, got: {resolved}"
            )

        self.filepath = resolved

    def follow(self, file: TextIO) -> Generator[str, None, None]:
        file.seek(0, os.SEEK_END)
        while not self.event.is_set():
            line = file.readline()
            if line:
                yield line
            else:
                time.sleep(0.1)

    def run(self) -> None:
        try:
            with open(self.filepath, encoding="utf-8") as file:
                for line in self.follow(file):
                    match = self.pattern.search(line)
                    if match:
                        timestamp = time.time_ns()
                        for name, value in match.groupdict().items():
                            self.send_metric(timestamp, name, value)
        except Exception as e:
            print(f"[{self.name}] ERROR: {e}")
