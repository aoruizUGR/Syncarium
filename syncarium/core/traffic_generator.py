import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

import path_config.global_paths as global_paths


class TrafficGenerator:

    def __init__(self) -> None:
        self.stl_process: Optional[subprocess.Popen] = None
        self.stl_thread: Optional[threading.Thread] = None
        self._stl_lock = threading.Lock()
        self._stop_stl = threading.Event()
        self.stl_connected = False
        self.stl_state: str = "Idle"
        self.traffic_gen_name: Optional[str] = None
        self.traffic_gen_server_dir: Optional[Path] = None
        self.traffic_gen_dir = global_paths.TGEN_DIR

    def interrupted_sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        end = time.time() + seconds
        while time.time() < end and not self._stop_stl.is_set():
            time.sleep(min(0.5, end - time.time()))

    @staticmethod
    def _run(cmd: str, timeout: int = 60) -> tuple[bool, Optional[str]]:
        try:
            result = subprocess.run(
                cmd, shell=True, capture_output=True, text=True, timeout=timeout
            )
            if result.returncode != 0:
                err = result.stderr.strip() or result.stdout.strip()
                return False, err
            return True, None
        except subprocess.TimeoutExpired as e:
            err = e.stderr.strip() if e.stderr else f"Timed out after {timeout}s"
            return False, err
        except Exception as e:
            return False, str(e)

    @staticmethod
    def _run_list(cmd: list[str], timeout: int = 60) -> tuple[bool, Optional[str]]:
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout
            )
            if result.returncode != 0:
                err = result.stderr.strip() or result.stdout.strip()
                return False, err
            return True, None
        except subprocess.TimeoutExpired as e:
            err = e.stderr.strip() if e.stderr else f"Timed out after {timeout}s"
            return False, err
        except Exception as e:
            return False, str(e)

    def _ensure_generator_selected(self) -> bool:
        if self.traffic_gen_server_dir is not None:
            return True
        try:
            generators = [f.name for f in self.traffic_gen_dir.iterdir() if f.is_dir()]
        except Exception:
            return False
        if not generators:
            return False
        success, _ = self.select_traffic_gen(generators[0])
        return success

    def select_traffic_gen(self, selected_name: str) -> tuple[bool, Optional[str]]:
        import streamlit as st

        if not self.traffic_gen_dir.exists():
            return False, f"Generator directory not found: {self.traffic_gen_dir}"

        self.traffic_gen_name = selected_name
        self.traffic_gen_server_dir = (
            self.traffic_gen_dir / selected_name / "server"
        )
        if not self.traffic_gen_server_dir.exists():
            return False, f"Server dir not found: {self.traffic_gen_server_dir}"

        trex_interactive = str(
            self.traffic_gen_server_dir / "automation/trex_control_plane/interactive"
        )
        trex_external_libs = str(
            self.traffic_gen_server_dir / "external_libs/scapy-2.4.3"
        )

        # Avoid duplicate entries in session state PYTHONPATH
        session_path = st.session_state.get("PYTHONPATH", "")
        existing_entries = [e for e in session_path.split(os.pathsep) if e]

        for p in [trex_interactive, trex_external_libs]:
            if p not in existing_entries:
                existing_entries.insert(0, p)

        st.session_state["PYTHONPATH"] = os.pathsep.join(existing_entries)
        st.session_state["selected_generator"] = selected_name
        return True, None

    def load_dpdk_driver(self, file_cfg: Optional[str] = None) -> tuple[bool, Optional[str]]:
        import yaml

        if file_cfg:
            filepath_cfg = (global_paths.DPDK_PROFILE_DIR / file_cfg).resolve()
        else:
            files = [
                f.name for f in global_paths.DPDK_PROFILE_DIR.iterdir()
                if f.suffix == ".yaml"
            ]
            if not files:
                return False, "No DPDK profiles found."
            filepath_cfg = (global_paths.DPDK_PROFILE_DIR / files[0]).resolve()

        try:
            with open(filepath_cfg) as f:
                config = yaml.safe_load(f)
        except Exception as e:
            return False, f"Failed to read DPDK config: {e}"

        dpdk_driver = config.get("dpdk_driver")
        n_ports = config.get("n_ports")

        if not dpdk_driver or not isinstance(n_ports, int):
            return False, "Missing 'dpdk_driver' or 'n_ports' in config."

        ports: list[str] = []
        for i in range(n_ports):
            pci = config.get(f"pci_bus_port{i}")
            if pci and str(pci).strip():
                ports.append(str(pci))

        if not ports:
            return False, "No PCI addresses found in config."

        ok, err = self._run_list(["sudo", "modprobe", dpdk_driver], timeout=10)
        if not ok:
            return False, f"Failed to load driver '{dpdk_driver}': {err}"

        nic_bind_script = global_paths.UTILS_DIR / "dpdk_devbind.py"
        cmd = ["sudo", "python3", str(nic_bind_script), "-b", dpdk_driver] + ports
        ok, err = self._run_list(cmd, timeout=10)
        if not ok:
            return False, f"Failed to bind ports to '{dpdk_driver}': {err}"
        return True, f"Loaded driver '{dpdk_driver}' on {ports}."

    def start_trex_server(self, sleep_seconds: int = 40, file_cfg: Optional[str] = None) -> tuple[bool, Optional[str]]:
        import syncarium.utils.config_hugepages as hugepages_module

        if not self._ensure_generator_selected():
            return False, "No traffic generator selected."

        trex_pids = self._find_trex_processes()
        if trex_pids:
            self.stop_trex_server()

        if file_cfg is None:
            files = [
                f.name for f in self.traffic_gen_server_dir.iterdir()
                if f.name.startswith("trex_") and f.suffix == ".yaml"
            ]
            if not files:
                return False, "No TRex config files found."
            filepath_cfg = self.traffic_gen_server_dir / files[0]
        else:
            filepath_cfg = self.traffic_gen_server_dir / file_cfg

        try:
            result = hugepages_module.configure_hugepages()
            if not result:
                return False, "Failed to configure hugepages."
        except Exception as e:
            return False, f"Hugepage error: {e}"

        command = [
            str(self.traffic_gen_server_dir / "t-rex-64"),
            "-i", "--software", "--no-scapy-server",
            "--cfg", str(filepath_cfg.resolve())
        ]

        try:
            process = subprocess.Popen(
                ["sudo"] + command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                cwd=str(self.traffic_gen_server_dir)
            )
            self.stored_pid = process.pid
        except Exception as e:
            return False, f"Failed to start TRex: {e}"

        return True, None

    def stop_trex_server(self) -> tuple[bool, Optional[str]]:
        if self.stl_connected and hasattr(self, "stl_client"):
            try:
                self.stl_client.disconnect()
            except Exception:
                pass
            self.stl_connected = False
            self.stl_client = None

        pids_to_kill = self._find_trex_processes()
        if pids_to_kill:
            for pid in pids_to_kill:
                ok, err = self._run_list(["sudo", "kill", "-9", pid], timeout=5)
                if not ok:
                    print(f"[TrafficGen] Warning: could not kill TRex PID {pid}: {err}")

        return True, None

    def _find_trex_processes(self) -> list[str]:
        result = subprocess.run(
            ["pgrep", "-a", "_t-rex-64"],
            capture_output=True, text=True
        )
        pids: list[str] = []
        for line in (result.stdout or "").strip().splitlines():
            if line.strip():
                parts = line.split()
                try:
                    pids.append(parts[0])
                except IndexError:
                    continue
        return pids

    def get_server_status(self) -> Dict[str, Any]:
        pids = self._find_trex_processes()
        if not pids:
            return {"pid": None, "config": "None", "status": "Stopped"}

        result = subprocess.run(
            ["ps", "-p", pids[0], "-o", "cmd="],
            capture_output=True, text=True
        )
        return {
            "pid": pids[0],
            "config": self._extract_config_path(result.stdout.strip()),
            "status": "Running"
        }

    @staticmethod
    def _extract_config_path(cmd_line: str) -> str:
        if "--cfg" not in cmd_line:
            return "Unknown"
        try:
            return cmd_line[cmd_line.find("--cfg") + 5:].split()[0].strip()
        except (IndexError, AttributeError):
            return "Unknown"

    def get_active_dpdk_drivers(self) -> List[Dict[str, str]]:
        ok, output = self._run(
            f"python3 {global_paths.UTILS_DIR}/dpdk_devbind.py -s", timeout=10
        )
        if not ok or not output:
            return []

        active_devices = []
        dpdk_drivers = {"igb_uio", "vfio-pci", "uio_pci_generic"}

        for line in output.splitlines():
            if not (line.strip() and line[0].isdigit() and ":" in line[:5]):
                continue
            parts = line.split()
            if len(parts) < 4:
                continue
            driver = next(
                (part.split("=", 1)[1] for part in parts if part.startswith("drv=")),
                "None"
            )
            if driver in dpdk_drivers:
                active_devices.append({
                    "slot": parts[0],
                    "device": parts[1].strip("'"),
                    "driver": driver
                })

        return active_devices

    @property
    def stl_client(self) -> Optional[Any]:
        return getattr(self, "_stl_client", None)

    @stl_client.setter
    def stl_client(self, value: Any) -> None:
        object.__setattr__(self, "_stl_client", value)

    def connect_stl_client(self) -> tuple[bool, Optional[str]]:
        if self.stl_connected:
            return True, "STL client already connected."

        try:
            from trex.stl.api import STLClient  # type: ignore
            self.stl_client = STLClient()
            self.stl_client.connect()
            self.stl_connected = True
            return True, None
        except Exception as e:
            self.stl_client = None
            self.stl_connected = False
            return False, f"Failed to connect STL client: {e}"

    def disconnect_stl_client(self) -> tuple[bool, Optional[str]]:
        if not self.stl_connected or self.stl_client is None:
            return True, "STL client not connected."

        try:
            self.stl_client.disconnect()
        finally:
            self.stl_client = None
            self.stl_connected = False
        return True, None

    def get_trex_stats(self) -> Optional[Dict[str, Any]]:
        server_status = self.get_server_status()
        if not server_status.get("pid"):
            return {"error": "TRex server is not running. Please start it first."}

        if not self.stl_connected or self.stl_client is None:
            return {"error": "STL client is not connected. Connect it first."}

        try:
            ports = self.stl_client.get_all_ports()
            return {
                "stats": self.stl_client.get_stats(ports),
                "port_attrs": {
                    port_id: self.stl_client.get_port_attr(port_id)
                    for port_id in ports
                }
            }
        except Exception as e:
            return {"error": f"Error communicating with TRex: {e}"}

    def clear_trex_stats(self) -> tuple[bool, Optional[str]]:
        if not self.stl_connected or self.stl_client is None:
            return False, "STL client not connected."

        try:
            self.stl_client.clear_stats()
            return True, None
        except Exception as e:
            return False, f"Failed to clear stats: {e}"

    def start_stl_program(self, file_cfg: Optional[str] = None) -> tuple[bool, Optional[str]]:
        import yaml

        if not self._ensure_generator_selected():
            return False, "No traffic generator selected."

        with self._stl_lock:
            if self.stl_process is not None and self.stl_process.poll() is None:
                return False, "STL program already running."

            filepath = Path(file_cfg) if file_cfg else None
            if not filepath or not filepath.exists():
                return False, f"Config file '{file_cfg}' not found."

            try:
                with open(filepath) as f:
                    stl = yaml.safe_load(f)
            except Exception as e:
                return False, f"Failed to read config: {e}"

            stl_filename = stl.get("stl_profile") if stl else None
            if not stl_filename:
                return False, "Profile missing 'stl_profile' field."

            stl_filepath = global_paths.STL_PROFILE_DIR / stl_filename
            if not stl_filepath.exists():
                return False, f"STL script not found: {stl_filepath}"

            stl_args_raw = stl.get("stl_profile_args") or {}
            raw_duration = stl_args_raw.get("duration")
            if raw_duration is None:
                return False, "Profile missing 'duration' in stl_profile_args."
            self.stl_duration = int(raw_duration)
            if self.stl_duration <= 0:
                return False, f"STL duration must be positive, got {self.stl_duration}"

            stl_args = [str(v) for v in stl_args_raw.values()]
            cmd = ["python3", str(stl_filepath)] + stl_args

            log_path = global_paths.LOG_DIR / "stl.log"
            try:
                with open(log_path, "w") as lf:
                    self.stl_process = subprocess.Popen(
                        cmd,
                        stdout=lf, stderr=lf,
                        stdin=subprocess.DEVNULL,
                        text=True, bufsize=1,
                    )
            except Exception as e:
                return False, f"Failed to start STL: {e}"

            self._stop_stl.set()
            self.stl_thread = threading.Thread(
                target=self._stream_stl_output, daemon=True
            )
            self.stl_thread.start()
            self.stl_state = "Running"
            self.stl_filename = stl_filename

        return True, None

    def _stream_stl_output(self) -> None:
        if not self.stl_process or not self.stl_process.stdout:
            return
        try:
            for line in iter(self.stl_process.stdout.readline, ""):
                if self._stop_stl.is_set():
                    break
                print(line.rstrip())
        except ValueError:
            pass
        finally:
            try:
                if self.stl_process and self.stl_process.stdout:
                    self.stl_process.stdout.close()
            except Exception:
                pass

    def get_stl_status(self) -> Dict[str, Any]:
        with self._stl_lock:
            process = self.stl_process

        if process is None:
            return {
                "PID": None,
                "Script": "None",
                "Status": "Stopped",
                "Start Time": "None"
            }

        exit_code = process.poll()
        if exit_code is None:
            status = "Running"
        else:
            status = f"Finished" if exit_code == 0 else f"Error (exit {exit_code})"

        return {
            "PID": process.pid,
            "Script": getattr(self, "stl_filename", "Unknown") or "Unknown",
            "Status": status,
            "Start Time": "Unknown"
        }

    def stop_stl_program(self) -> tuple[bool, Optional[str]]:
        with self._stl_lock:
            if not self.stl_process or self.stl_process.poll() is not None:
                self.stl_process = None
                return True, "STL program not running."

            pid = self.stl_process.pid
            # Close stdout to unblock _stream_stl_output thread
            try:
                if self.stl_process.stdout:
                    self.stl_process.stdout.close()
            except Exception:
                pass

        self._stop_stl.set()

        try:
            self.stl_process.terminate()
            try:
                self.stl_process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pid_str = str(pid) if pid else "unknown"
                ok, err = self._run_list(["sudo", "kill", "-9", pid_str], timeout=5)
                if not ok:
                    print(f"[TrafficGen] Warning: could not kill STL PID {pid_str}: {err}")
        except Exception as e:
            return False, str(e)
        finally:
            with self._stl_lock:
                self.stl_process = None
            self.stl_state = "Stopped"

        return True, None
