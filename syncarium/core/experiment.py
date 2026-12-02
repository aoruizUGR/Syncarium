import secrets
import yaml
from pathlib import Path
from typing import Optional

import path_config.global_paths as global_paths


class Experiment:
    _DEFAULT_STL_END_BUFFER = 60  # seconds before experiment end for STL stop

    def __init__(self, file_cfg: Optional[Path] = None) -> None:
        if file_cfg is None:
            raise ValueError("Experiment requires a configuration file.")

        self.file_path = file_cfg.resolve()
        try:
            with self.file_path.open('r') as f:
                data = yaml.safe_load(f)
        except Exception as e:
            raise ValueError(
                f"Failed to parse experiment config '{file_cfg}': {e}"
            )

        if not isinstance(data, dict):
            raise ValueError(
                f"Experiment config must be a YAML mapping, got {type(data).__name__}"
            )

        self._validate_required_fields(data)
        self._load_fields(data)

    def _validate_required_fields(self, data: dict) -> None:
        required = ("total_duration", "ptp_start")
        for field in required:
            if field not in data:
                raise ValueError(f"Experiment config missing required field '{field}'")

    def _load_fields(self, data: dict) -> None:
        self.fn = self.file_path.stem
        self.hash_id = secrets.token_hex(6)
        self.fn_hashid = f"{self.fn}_{self.hash_id}"
        self.start_ts = None
        self.end_ts = None

        duration = int(data["total_duration"])
        if duration <= 0:
            raise ValueError(
                f"Experiment 'total_duration' must be positive, got {duration}"
            )
        self.duration = duration

        ptp_start = int(data["ptp_start"])
        if ptp_start < 0 or ptp_start > duration:
            raise ValueError(
                f"Experiment 'ptp_start' ({ptp_start}) must be in [0, {duration}]"
            )
        self.ptp_start = ptp_start

        self.state = "Queued"
        output_path = data.get("output_filepath", f"{self.fn_hashid}_output")
        self.exp_output_dir = global_paths.OUTPUT_DIR / Path(output_path)
        self.exp_output_dir.mkdir(parents=True, exist_ok=True)

        self.output_yaml = self.exp_output_dir / f"{self.fn_hashid}.yaml"
        self.output_csv  = self.exp_output_dir / f"{self.fn_hashid}.csv"

        self.stl_fn = data.get("stl_profile")
        self.data_extractor_sources = list(
            data.get("data_extractor_sources", {}).keys()
        )
        self.ptp_clients = list(data.get("ptp_clients", {}).keys())

        stl_start = int(data.get("stl_start", -1))
        if stl_start > 0 and stl_start > duration:
            raise ValueError(
                f"Experiment 'stl_start' ({stl_start}) exceeds "
                f"total_duration ({duration})"
            )
        self.stl_start = stl_start

        # STL runs from stl_start until buffer before experiment end
        end_buffer = int(data.get("stl_end_buffer", self._DEFAULT_STL_END_BUFFER))
        self.stl_duration = max(0, duration - end_buffer - (stl_start if stl_start > 0 else 0))

        de_start = int(data.get("data_extractor_start", 0))
        if de_start < 0 or de_start >= duration:
            raise ValueError(
                f"Experiment 'data_extractor_start' ({de_start}) "
                f"must be in [0, {duration})"
            )
        self.data_extractor_start = de_start
        self.data_extractor_duration = max(0, duration - de_start)

        self.ptp_stop_at_end = bool(data.get("ptp_stop_at_end", False))

    def __repr__(self) -> str:
        return (
            f"Experiment(name={self.fn!r}, hash={self.hash_id!r}, "
            f"duration={self.duration}s, state={self.state!r})"
        )

    def __str__(self) -> str:
        return self.__repr__()
