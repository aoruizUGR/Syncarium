import csv
import multiprocessing
import queue
import signal
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

import yaml

import path_config.global_paths as global_paths


class DataExtractor:
    KNOWN_CLASSES: set[str] = {
        "FileLogDataSource",
        "PPSAnalyzerDataSource",
        "CounterDataSource",
    }

    _ARG_KEYS: Dict[str, tuple[str, ...]] = {
        "FileLogDataSource": ("pattern", "filepath"),
        "PPSAnalyzerDataSource": ("serial_port", "pps_inputs", "cable_delays"),
        "CounterDataSource": ("resource_name",),
    }

    def __init__(self) -> None:
        self.datasources_dir: Path = global_paths.DATASOURCES_DIR
        self.output_dir: Path = global_paths.OUTPUT_DIR
        self.loaded_datasources: list[dict] = []
        self._datasource_lock = threading.Lock()
        self.writer_process: multiprocessing.Process | None = None
        self.csv_output_filepath: Optional[Path] = None
        self.start_time: Optional[float] = None
        self.duration: Optional[int] = None

    def load_datasources(self, file_cfg: Optional[Path] = None) -> tuple[bool, Optional[str]]:
        if self.writer_process is not None and self.writer_process.is_alive():
            return False, "Extraction already running."

        if file_cfg is None:
            cfgs = sorted(self.datasources_dir.glob("*.yaml"))
            if not cfgs:
                return False, "No datasource config files found."
            file_cfg = cfgs[0]

        try:
            data = yaml.safe_load(file_cfg.read_text()).get("data_extractor_sources", {})
        except Exception as e:
            return False, f"Failed to read datasource config: {e}"

        new_sources: list[dict] = []
        loaded = 0
        for name, info in data.items():
            try:
                cls_name = info.get("data_class")
                if not cls_name:
                    print(f"Source '{name}' missing 'data_class' field.")
                    continue

                if cls_name not in self.KNOWN_CLASSES:
                    print(
                        f"Unknown data class '{cls_name}' for source '{name}'. "
                        f"Known: {', '.join(sorted(self.KNOWN_CLASSES))}"
                    )
                    continue

                arg_keys = self._ARG_KEYS[cls_name]
                args = {k: info[k] for k in arg_keys if k in info}
                missing = set(arg_keys) - args.keys()
                if missing:
                    print(f"Source '{name}' missing required args: {missing}")
                    continue

                if cls_name == "FileLogDataSource":
                    log_path = global_paths.LOG_DIR / Path(args["filepath"])
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    log_path.touch()
                    args["filepath"] = str(log_path)

                new_sources.append(
                    {"class_name": cls_name, "name": name, "args": args}
                )
                loaded += 1
            except Exception as e:
                print(f"Error loading data source '{name}': {e}")

        if not loaded:
            return False, f"No datasources successfully loaded from {file_cfg}"

        with self._datasource_lock:
            self.loaded_datasources.clear()
            self.loaded_datasources.extend(new_sources)

        return True, f"Loaded {loaded} datasource(s)."

    @staticmethod
    def _resolve_class(cls_name: str):
        import syncarium.core.dsources as dsources
        cls = getattr(dsources, cls_name, None)
        if cls is None:
            raise ValueError(f"Unknown data class: {cls_name}")
        return cls

    def start_extraction(
        self, csv_fn_out: Optional[Path] = None, duration_out: Optional[int] = None
    ) -> tuple[bool, Optional[str]]:
        if self.writer_process is not None and self.writer_process.is_alive():
            return False, "Extraction already running."

        with self._datasource_lock:
            source_configs = list(self.loaded_datasources)

        if not source_configs:
            return False, "No datasources loaded. Call load_datasources() first."

        duration = duration_out if duration_out and duration_out > 0 else 60
        if csv_fn_out is None:
            csv_path = self.output_dir / "metrics.csv"
        else:
            csv_path = Path(csv_fn_out)

        csv_path.parent.mkdir(exist_ok=True, parents=True)

        with self._datasource_lock:
            self.duration = duration
            self.csv_output_filepath = csv_path
            self.start_time = time.time()

        self.writer_process = multiprocessing.Process(
            target=self.write_metrics,
            args=(str(csv_path), duration, source_configs)
        )
        self.writer_process.start()
        return True, None

    @staticmethod
    def write_metrics(
        csv_filepath: str, duration: int, source_configs: list[dict]
    ) -> None:
        event = threading.Event()
        q: queue.Queue = queue.Queue(maxsize=1000)

        # Ignore SIGINT in child; handle SIGTERM to stop cleanly
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, lambda *_: event.set())

        sources = []
        init_errors: list[str] = []
        for cfg in source_configs:
            try:
                cls = DataExtractor._resolve_class(cfg["class_name"])
                source = cls(cfg["name"], q, event, **cfg["args"])
                source.start()
                sources.append(source)
            except Exception as e:
                init_errors.append(f"{cfg.get('name', '?')}: {e}")

        if init_errors:
            print(f"[DataExtractor] Failed to init {len(init_errors)} source(s): {'; '.join(init_errors)}")

        try:
            with open(csv_filepath, "w", newline="", buffering=1) as file:
                writer = csv.writer(file)
                writer.writerow(["timestamp", "metric", "value"])
                t_end = time.time() + duration
                while time.time() < t_end and not event.is_set():
                    try:
                        row = q.get(timeout=1)
                        writer.writerow(row)
                        writer.flush()
                    except queue.Empty:
                        continue
                    except queue.Full:
                        print("[DataExtractor] Queue full, dropping metric batch")
                        continue
        finally:
            event.set()
            for source in sources:
                source.join(timeout=5)

    def stop_extraction(self) -> tuple[bool, Optional[str]]:
        with self._datasource_lock:
            if self.writer_process is None or not self.writer_process.is_alive():
                self._clear_state_locked()
                return True, "Extraction not running."

            proc = self.writer_process
            proc.terminate()
            proc.join(timeout=5)

            if proc.is_alive():
                print("[DataExtractor] Process did not terminate on SIGTERM, sending SIGKILL")
                proc.kill()
                proc.join(timeout=3)

        self._clear_state()
        return True, None

    def _clear_state(self) -> None:
        with self._datasource_lock:
            self._clear_state_locked()

    def _clear_state_locked(self) -> None:
        self.loaded_datasources.clear()
        self.csv_output_filepath = None
        self.start_time = None
        self.duration = None
