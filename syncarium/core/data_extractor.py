import csv
import multiprocessing
import queue
import time
import threading
import yaml

from pathlib import Path

import path_config.global_paths as global_paths
import syncarium.core.dsources as dsources


class DataExtractor:
    _ARG_KEYS = {
        "FileLogDataSource": ("pattern", "filepath"),
        "PPSAnalyzerDataSource": ("serial_port", "pps_inputs", "cable_delays"),
        "CounterDataSource": ("resource_name",),
    }

    def __init__(self) -> None:
        self.datasources_dir: Path = global_paths.DATASOURCES_DIR
        self.output_dir: Path = global_paths.OUTPUT_DIR
        self.loaded_datasources: list[dsources.DataSource] = []
        self.writer_process: multiprocessing.Process | None = None
        self.csv_output_filepath: Path | None = None
        self.yaml_output_filepath: Path | None = None
        self.start_time: float | None = None
        self.duration: int | None = None

    def load_datasources(self, file_cfg: Path | None = None) -> None:
        if self.writer_process is not None and self.writer_process.is_alive():
            return
        self.loaded_datasources.clear()

        if file_cfg is None:
            cfgs = sorted(Path(self.datasources_dir).glob("*.yaml"))
            if not cfgs:
                return
            file_cfg = cfgs[0]

        try:
            data = yaml.safe_load(file_cfg.read_text()).get("data_extractor_sources", {})
            for name, info in data.items():
                try:
                    cls_name = info.pop("data_class")
                    args = {k: info[k] for k in self._ARG_KEYS[cls_name]}
                    if cls_name == "FileLogDataSource":
                        log_path = global_paths.LOG_DIR / Path(args["filepath"])
                        log_path.parent.mkdir(parents=True, exist_ok=True)
                        log_path.touch()
                        args["filepath"] = str(log_path)
                    self.loaded_datasources.append(
                        {"class": getattr(dsources, cls_name), "name": name, "args": args}
                    )
                except Exception as e:
                    print(f"Error loading data source {name}: {e}")
        except Exception as e:
            print(f"Error loading datasources: {e}")

    def start_extraction(
        self, csv_fn_out: Path | None = None, duration_out: int | None = None
    ) -> None:
        if (self.writer_process is not None and self.writer_process.is_alive()) or not self.loaded_datasources:
            return

        duration = duration_out if duration_out is not None else 60
        if csv_fn_out is None:
            self.csv_output_filepath = self.output_dir / "metrics.csv"
            self.yaml_output_filepath = self.output_dir / "metrics.yaml"
        else:
            self.csv_output_filepath = csv_fn_out

        self.csv_output_filepath.parent.mkdir(exist_ok=True, parents=True)
        if self.yaml_output_filepath is not None:
            self.yaml_output_filepath.parent.mkdir(exist_ok=True, parents=True)

        self.start_time = time.time()
        self.duration = duration

        self.writer_process = multiprocessing.Process(
            target=self.write_metrics, args=(duration, list(self.loaded_datasources))
        )
        self.writer_process.start()

    def write_metrics(self, duration: int, source_configs: list[dict]) -> None:
        import signal

        event = threading.Event()
        q: queue.Queue = queue.Queue(maxsize=1000)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, lambda *_: event.set())

        sources = []
        for cfg in source_configs:
            try:
                source = cfg["class"](cfg["name"], q, event, **cfg["args"])
                source.start()
                sources.append(source)
            except Exception:
                continue

        try:
            with self.csv_output_filepath.open("w", newline="", buffering=1) as file:
                writer = csv.writer(file)
                writer.writerow(["timestamp", "metric", "value"])
                t_end = time.time() + duration
                while time.time() < t_end and not event.is_set():
                    try:
                        writer.writerow(q.get(timeout=1))
                    except queue.Empty:
                        continue
        finally:
            event.set()
            for source in sources:
                source.join()
            self.stop_time = time.time()

    def stop_extraction(self) -> None:
        if self.writer_process is None or not self.writer_process.is_alive():
            return
        self.writer_process.terminate()
        self.writer_process.join()
        self.loaded_datasources.clear()
        self.csv_output_filepath = None
        self.yaml_output_filepath = None
        self.start_time = None
        self.duration = None
