import queue
import threading


class DataSource(threading.Thread):
    def __init__(self, name: str, queue: queue.Queue, event: threading.Event) -> None:
        super().__init__()
        self.name = name
        self.queue = queue
        self.event = event
        self.daemon = True

    def send_metric(self, timestamp: float, name: str, value: object) -> None:
        self.queue.put((timestamp, f"{name}_{self.name}", value))

    def stop(self) -> None:
        self.event.set()
        self.join()
