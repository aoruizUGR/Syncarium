import time
import threading
from collections import deque

from syncarium.core import LocalManager, TrafficGenerator
from syncarium.core.experiment import Experiment
from syncarium.core.data_extractor import DataExtractor


class ExperimentOrchestrator:
    def __init__(self, local_manager: LocalManager, traffic_gen: TrafficGenerator) -> None:
        self.local_manager = local_manager
        self.traffic_gen = traffic_gen
        self.data_extractor = DataExtractor()
        self.queue: deque[Experiment] = deque()
        self.current_experiment: Experiment | None = None
        self.history: deque[Experiment] = deque(maxlen=100)
        self.thread: threading.Thread | None = None
        self.queue_thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self._finish_lock = threading.Lock()
        self.interexp_delay: int | None = 900

    def interrupted_sleep(self, seconds: float, stop_event: threading.Event) -> None:
        elapsed = 0.0
        while elapsed < seconds and not stop_event.is_set():
            time.sleep(min(0.5, seconds - elapsed))
            elapsed += 0.5

    def launch_first_exp(self) -> None:
        if not self.queue:
            return
        self.current_experiment = self.queue.popleft()
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run_current, daemon=True)
        self.thread.start()

    def _run_current(self) -> None:
        try:
            self.launch_an_experiment()
        except Exception as e:
            print(f"[Orchestrator] Error executing experiment: {e}")
            if self.current_experiment is not None and self.current_experiment.state == "Running":
                self.current_experiment.state = "Error"
            self._finish_current()

    def _finish_current(self) -> None:
        with self._finish_lock:
            exp = self.current_experiment
            if exp is None:
                return
            exp.end_ts = time.time()
            self.history.appendleft(exp)
            self.current_experiment = None

    def launch_an_experiment(self) -> None:
        exp = self.current_experiment
        if exp.ptp_start != -1:
            self.local_manager.stop_ptp()
            self.local_manager.load_clients(file_cfg=exp.fn_absolute_path)
        self.data_extractor.load_datasources(file_cfg=exp.fn_absolute_path)

        exp.state = "Running"
        start_time = time.time()
        exp.start_ts = start_time


        tasks = [
            (exp.data_extractor_start, lambda: self.data_extractor.start_extraction(
                csv_fn_out=exp.output_csv, duration_out=exp.data_extractor_duration), "DataExtractor"),
        ]
        if exp.ptp_start != -1:
            tasks.append((exp.ptp_start, lambda: self.local_manager.start_ptp(stop_existing=False), "LocalManager"))
        if exp.stl_start != -1:
            tasks.append((exp.stl_start, lambda: self.traffic_gen.start_stl_program(
                file_cfg=exp.fn_absolute_path), "TrafficGenerator"))

        for delay, func, label in sorted(tasks, key=lambda t: t[0]):
            wait_time = delay - (time.time() - start_time)
            if wait_time > 0:
                self.interrupted_sleep(wait_time, self.stop_event)
            if self.stop_event.is_set():
                break
            try:
                func()
            except Exception as e:
                print(f"[Orchestrator] Error launching {label}: {e}")

        remaining = exp.duration - (time.time() - start_time)
        if remaining > 0:
            self.interrupted_sleep(remaining, self.stop_event)

        if self.stop_event.is_set():
            self.interrupted_sleep(10, self.stop_event)
            exp.state = "Stopped"
        else:
            exp.state = "Finished"
            if exp.ptp_stop_at_end:
                self.local_manager.stop_ptp()
        self._finish_current()

    def stop_current_exp(self) -> None:
        if self.current_experiment is None or self.current_experiment.state != "Running":
            return
        errors: list[str] = []
        self.stop_event.set()
        for cond, fn, label in (
            (self.current_experiment.ptp_start != -1, self.local_manager.stop_ptp, "PTP"),
            (True, self.data_extractor.stop_extraction, "DataExtractor"),
            (self.current_experiment.stl_start != -1, self.traffic_gen.stop_stl_program, "STL"),
        ):
            if cond:
                try:
                    fn()
                except Exception as e:
                    errors.append(f"{label}: {e}")
        if self.thread is not None and self.thread.is_alive():
            self.thread.join(timeout=5)
        if self.current_experiment is not None:
            self.current_experiment.state = "Stopped"
            self._finish_current()
        if errors:
            print(f"[Orchestrator] Errors stopping experiment: {'; '.join(errors)}")

    def launch_queue(self) -> None:
        if not self.queue:
            return
        if self.queue_thread is not None and self.queue_thread.is_alive():
            return
        self.stop_event.clear()
        self.queue_thread = threading.Thread(target=self._queue_runner, daemon=True)
        self.queue_thread.start()

    def _queue_runner(self) -> None:
        while self.queue and not self.stop_event.is_set():
            self.launch_first_exp()
            if self.stop_event.is_set():
                break
            while self.current_experiment is not None and \
                    self.current_experiment.state == "Running" and \
                    not self.stop_event.is_set():
                time.sleep(0.5)
            if self.stop_event.is_set():
                break
            delay = self.interexp_delay or 0
            if delay > 0:
                self.interrupted_sleep(delay, self.stop_event)

    def stop_queue(self) -> None:
        self.stop_event.set()
        self.stop_current_exp()
        if self.queue_thread is not None and self.queue_thread.is_alive():
            self.queue_thread.join(timeout=5)
