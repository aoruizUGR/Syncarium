import time
import threading
from collections import deque
from typing import Optional, Dict, Any

from syncarium.core import LocalManager, TrafficGenerator
from syncarium.core.experiment import Experiment
from syncarium.core.data_extractor import DataExtractor


class ExperimentOrchestrator:
    def __init__(self, local_manager: LocalManager, traffic_gen: TrafficGenerator) -> None:
        self.local_manager = local_manager
        self.traffic_gen = traffic_gen
        self.data_extractor = DataExtractor()
        self.queue: deque[Experiment] = deque()
        self.current_experiment: Optional[Experiment] = None
        self.history: deque[Experiment] = deque(maxlen=100)
        self._queue_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._state_lock = threading.Lock()
        self._finish_lock = threading.Lock()
        self.interexp_delay: float = 900.0

    def interrupted_sleep(self, duration: float) -> None:
        """Sleep for up to ``duration`` seconds, returning early if stopped."""
        end = time.time() + duration
        while not self._stop_event.is_set():
            remaining = end - time.time()
            if remaining <= 0:
                return
            self._stop_event.wait(timeout=min(remaining, 0.5))

    def enqueue(self, experiment: Experiment) -> None:
        with self._state_lock:
            experiment.state = "Queued"
            self.queue.append(experiment)
            if (self._queue_thread is None 
                    or not self._queue_thread.is_alive()):
                self._stop_event.clear()
                self._queue_thread = threading.Thread(
                    target=self._queue_runner, daemon=True
                )
                self._queue_thread.start()

    def _queue_runner(self) -> None:
        while self.queue and not self._stop_event.is_set():
            exp = self._pop_next()
            if exp is None:
                break

            self._start_experiment(exp)

    def _pop_next(self) -> Optional[Experiment]:
        with self._state_lock:
            if not self.queue:
                return None
            exp = self.queue.popleft()
            self.current_experiment = exp
            return exp

    def _start_experiment(self, exp: Experiment) -> None:
        with self._state_lock:
            exp.state = "Running"

        try:
            if self._stop_event.is_set():
                with self._state_lock:
                    exp.state = "Stopped"
                return

            self._run_current(exp)

            if not self._stop_event.is_set():
                delay = self.interexp_delay or 0.0
                if delay > 0:
                    self.interrupted_sleep(delay)
        finally:
            if self.current_experiment is exp:
                self._finish_current(exp)

    def _run_current(self, exp: Experiment) -> None:
        try:
            self.launch_an_experiment(exp)
        except Exception as e:
            print(f"[Orchestrator] Error executing experiment: {e}")
            with self._state_lock:
                if exp.state == "Running":
                    exp.state = "Error"
            # Propagate error: stop queue processing after failure
            self._stop_event.set()

    def _finish_current(self, exp: Experiment) -> None:
        with self._finish_lock:
            if exp.end_ts is None:
                exp.end_ts = time.time()
            self.history.appendleft(exp)

        with self._state_lock:
            if self.current_experiment is exp:
                self.current_experiment = None

    def launch_an_experiment(self, exp: Experiment) -> None:
        if exp.ptp_start != -1:
            self.local_manager.stop_ptp()
            self.local_manager.load_clients(file_cfg=exp.file_path)

        self.data_extractor.load_datasources(file_cfg=exp.file_path)

        exp.start_ts = time.time()
        start_time = exp.start_ts

        tasks: list[tuple[int, Any, str]] = [
            (exp.data_extractor_start, lambda: self.data_extractor.start_extraction(
                csv_fn_out=exp.output_csv, duration_out=exp.data_extractor_duration
            ), "DataExtractor"),
        ]
        if exp.ptp_start != -1:
            tasks.append((
                exp.ptp_start,
                lambda: self.local_manager.start_ptp(stop_existing=False),
                "LocalManager"
            ))
        if exp.stl_start != -1:
            tasks.append((
                exp.stl_start,
                lambda: self.traffic_gen.start_stl_program(file_cfg=exp.file_path),
                "TrafficGenerator"
            ))

        for delay, func, label in sorted(tasks, key=lambda t: t[0]):
            wait_time = delay - (time.time() - start_time)
            if wait_time > 0:
                self.interrupted_sleep(wait_time)
            if self._stop_event.is_set():
                break
            try:
                func()
            except Exception as e:
                print(f"[Orchestrator] Error launching {label}: {e}")

        if not self._stop_event.is_set():
            remaining = exp.duration - (time.time() - start_time)
            if remaining > 0:
                self.interrupted_sleep(remaining)
            with self._state_lock:
                exp.state = "Finished"
            if exp.ptp_stop_at_end:
                self.local_manager.stop_ptp()
        else:
            with self._state_lock:
                exp.state = "Stopped"

    def stop_current_exp(self) -> None:
        with self._state_lock:
            if (self.current_experiment is None 
                    or self.current_experiment.state != "Running"):
                return
            exp = self.current_experiment
            exp.state = "Stopping"

        errors: list[str] = []
        self._stop_event.set()

        try:
            if exp.ptp_start != -1:
                self.local_manager.stop_ptp()
        except Exception as e:
            errors.append(f"PTP: {e}")

        try:
            self.data_extractor.stop_extraction()
        except Exception as e:
            errors.append(f"DataExtractor: {e}")

        try:
            if exp.stl_start != -1:
                self.traffic_gen.stop_stl_program()
        except Exception as e:
            errors.append(f"STL: {e}")

        with self._state_lock:
            exp.state = "Stopped"

    def stop_queue(self) -> None:
        self._stop_event.set()
        self.stop_current_exp()
        if (self._queue_thread is not None 
                and self._queue_thread.is_alive()):
            self._queue_thread.join(timeout=5)
        with self._state_lock:
            self.queue.clear()
            self.current_experiment = None

    def queue_experiment(self, file_cfg: str) -> tuple[bool, Optional[str]]:
        """Load an experiment from YAML and add it to the queue."""
        try:
            exp = Experiment(file_cfg=file_cfg)
            with self._state_lock:
                if exp in self.queue:
                    return False, f"Experiment already in queue: {exp.fn}"
            self.enqueue(exp)
            return True, None
        except Exception as e:
            return False, f"Failed to load experiment '{file_cfg}': {e}"

    def get_status(self) -> Dict[str, Any]:
        with self._state_lock:
            current_data = None
            if self.current_experiment is not None:
                exp = self.current_experiment
                current_data = {
                    "name": exp.fn,
                    "hash": exp.hash_id,
                    "state": exp.state,
                    "duration": exp.duration,
                }
                if exp.start_ts is not None:
                    current_data["elapsed_s"] = time.time() - exp.start_ts
            return {
                "queue_length": len(self.queue),
                "current": current_data,
                "history_count": len(self.history),
            }
