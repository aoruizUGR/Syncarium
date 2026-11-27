import os
import time
import subprocess
import threading
import yaml
import sys

from pathlib import Path
from typing import Optional, Dict, List, Any

import path_config.global_paths as global_paths
import syncarium.utils.config_hugepages as hugepages_module


class TrafficGenerator:

    def __init__(self) -> None:
        self.traffic_profile = global_paths.TRAFFIC_PROFILE_DIR
        self.utils_dir = global_paths.UTILS_DIR
        self.dpdk_profile_dir = global_paths.DPDK_PROFILE_DIR
        self.scripts_dir = global_paths.SCRIPTS_DIR
        self.trex_pid = None
        self.stl_env = None
        self.stl_process = None
        self.stl_output_thread: Optional[threading.Thread] = None
        self.stl_state = "Idle"
        self.stl_filename = None
        self.stl_args = None
        self.stl_duration = None
        self.stl_start_time = None
        self.traffic_gen_name = None
        self.traffic_gen_dir = global_paths.TGEN_DIR
        self.traffic_gen_server_dir = None
        self.stl_client = None
        self.stl_connected = False

    @staticmethod
    def _read_yaml(filepath) -> Optional[Dict[str, Any]]:
        with open(filepath, 'r') as f:
            return yaml.safe_load(f)

    @staticmethod
    def _find_trex_processes() -> List[str]:
        result = subprocess.run(["pgrep", "-a", "_t-rex-64"], capture_output=True, text=True)
        return [line.split()[0] for line in result.stdout.strip().splitlines() if line]

    @staticmethod
    def _extract_config_path(cmd: str) -> str:
        if "--cfg" not in cmd:
            return "Unknown"
        try:
            return cmd[cmd.find("--cfg") + 5:].split()[0].strip()
        except IndexError:
            return "Unknown"

    def _ensure_generator_selected(self) -> bool:
        pass
        if self.traffic_gen_server_dir is not None:
            return True
        try:
            generators = [f.name for f in global_paths.TGEN_DIR.iterdir() if f.is_dir()]
        except Exception:
            return False
        if not generators:
            return False
        return self.select_traffic_gen(generators[0])

    def select_traffic_gen(self, selected_name: str) -> bool:
        import streamlit as st
        self.traffic_gen_dir = global_paths.TGEN_DIR

        if not self.traffic_gen_dir.exists():
            return False

        self.traffic_gen_name = selected_name
        self.traffic_gen_server_dir = self.traffic_gen_dir / self.traffic_gen_name / "server"

        if not self.traffic_gen_server_dir.exists():
            return False

        self.stl_env = os.environ.copy()
        trex_interactive = self.traffic_gen_server_dir / "automation/trex_control_plane/interactive"
        trex_external_libs = self.traffic_gen_server_dir / "external_libs/scapy-2.4.3"

        for p in [str(trex_interactive), str(trex_external_libs)]:
            if p not in sys.path:
                sys.path.insert(0, p)

        pythonpath_entries = [e for e in self.stl_env.get("PYTHONPATH", "").split(os.pathsep) if e]
        for p in [str(trex_interactive), str(trex_external_libs)]:
            if p not in pythonpath_entries:
                pythonpath_entries.insert(0, p)
        self.stl_env["PYTHONPATH"] = os.pathsep.join(pythonpath_entries)

        st.session_state["selected_generator"] = selected_name

        return True

    def load_dpdk_driver(self, file_cfg: Optional[str] = None) -> bool:
        if file_cfg:
            filepath_cfg = (self.dpdk_profile_dir / file_cfg).resolve()
        else:
            files = [f.name for f in self.dpdk_profile_dir.iterdir() if f.suffix == ".yaml"]
            if not files:
                return False
            filepath_cfg = (self.dpdk_profile_dir / files[0]).resolve()

        try:
            config = self._read_yaml(filepath_cfg)
        except Exception as e:
            return False

        dpdk_driver = config.get("dpdk_driver")
        n_ports = config.get("n_ports")

        if not dpdk_driver or not isinstance(n_ports, int):
            return False

        ports = [config.get(f"pci_bus_port{i}") for i in range(n_ports)]
        ports = [p for p in ports if p is not None and str(p).strip() != ""]

        if not ports:
            return False

        try:
            subprocess.run(["sudo", "-S", "modprobe", dpdk_driver], check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            return False

        nic_bind_script = (self.utils_dir / "dpdk_devbind.py").resolve()
        cmd = ["sudo", "-S", "python3", str(nic_bind_script), "-b", dpdk_driver] + ports
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            return False

        return True

    def start_trex_server(self, sleep_seconds: int = 40, file_cfg: Optional[str] = None) -> bool:
        if not self._ensure_generator_selected():
            return False

        trex_pids = self._find_trex_processes()
        if trex_pids:
            self.stop_trex_server()

        if file_cfg is None:
            files = [f.name for f in self.traffic_gen_server_dir.iterdir() if f.name.startswith("trex_") and f.suffix == ".yaml"]
            if not files:
                return False
            filepath_cfg = self.traffic_gen_server_dir / files[0]
        else:
            filepath_cfg = self.traffic_gen_server_dir / file_cfg

        try:
            result = hugepages_module.configure_hugepages()
            if not result:
                return False
        except Exception as e:
            return False

        command = [str(self.traffic_gen_server_dir / "t-rex-64"), "-i", "--software", "--no-scapy-server", "--cfg", str(filepath_cfg.resolve())]

        try:
            process = subprocess.Popen(
                ["sudo"] + command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdin=subprocess.DEVNULL,
                cwd=self.traffic_gen_server_dir
            )
            self.trex_pid = process.pid
        except Exception as e:
            return False
        
        return True

    def connect_stl_client(self) -> bool:
        pass
        if self.stl_connected and self.stl_client is not None:
            return True

        try:
            from trex.stl.api import STLClient # type: ignore
            self.stl_client = STLClient()
            self.stl_client.connect()
            self.stl_connected = True
            return True
        except Exception as e:
            self.stl_client = None
            self.stl_connected = False
            return False

    def disconnect_stl_client(self) -> bool:
        pass
        if not self.stl_connected or self.stl_client is None:
            return True

        try:
            self.stl_client.disconnect()
        finally:
            self.stl_client = None
            self.stl_connected = False
        return True

    def stop_trex_server(self) -> bool:
        if self.stl_connected and self.stl_client:
            self.disconnect_stl_client()

        if self.trex_pid is not None:
            try:
                subprocess.run(["sudo", "kill", "-TERM", str(self.trex_pid)], check=True, capture_output=True)
                self.trex_pid = None
                return True
            except subprocess.CalledProcessError:
                pass

        for pid in self._find_trex_processes():
            try:
                subprocess.run(["sudo", "kill", "-9", pid], check=True)
            except subprocess.CalledProcessError:
                pass
        self.trex_pid = None
        return True

    def get_server_status(self) -> Dict[str, Any]:
        if self.trex_pid is not None:
            try:
                result = subprocess.run(["ps", "-p", str(self.trex_pid), "-o", "pid,cmd"], capture_output=True, text=True)
                if result.returncode == 0 and self.trex_pid == int(result.stdout.split()[0]):
                    return {
                        "pid": self.trex_pid,
                        "config": self._extract_config_path(result.stdout.strip()),
                        "status": "Running"
                    }
            except (subprocess.CalledProcessError, ValueError):
                self.trex_pid = None

        pids = self._find_trex_processes()
        if not pids:
            return {"pid": None, "config": "None", "status": "Stopped"}

        result = subprocess.run(["ps", "-p", pids[0], "-o", "cmd="], capture_output=True, text=True)
        self.trex_pid = int(pids[0])
        return {
            "pid": pids[0],
            "config": self._extract_config_path(result.stdout.strip()),
            "status": "Running"
        }

    def get_active_dpdk_drivers(self) -> List[Dict[str, str]]:
        active_devices = []

        result = subprocess.run(
            ["python3", str(self.utils_dir / "dpdk_devbind.py"), "-s"],
            capture_output=True,
            text=True,
            check=True
        )
        dpdk_drivers = {"igb_uio", "vfio-pci", "uio_pci_generic"}

        for line in result.stdout.splitlines():
            if not (line.strip() and line[0].isdigit() and ":" in line[:5]):
                continue
            parts = line.split()
            if len(parts) < 4:
                continue
            driver = next((part.split("=", 1)[1] for part in parts if part.startswith("drv=")), "None")
            if driver in dpdk_drivers:
                active_devices.append({
                    "slot": parts[0],
                    "device": parts[1].strip("'"),
                    "driver": driver
                })

        return active_devices

    def get_trex_stats(self) -> Optional[Dict[str, Any]]:
        server_status = self.get_server_status()
        if not server_status.get("pid"):
            error_msg = "TRex server is not running. Please start the TRex server first."
            return {"error": error_msg}

        if not self.stl_connected or self.stl_client is None:
            error_msg = "STL client is not connected. Please connect the STL client first."
            return {"error": error_msg}

        try:
            ports = self.stl_client.get_all_ports()
            return {
                "stats": self.stl_client.get_stats(ports),
                "port_attrs": {port_id: self.stl_client.get_port_attr(port_id) for port_id in ports}
            }
        except Exception as e:
            error_msg = f"Error comunicando con TRex: {e}"
            return {"error": error_msg}

    def clear_trex_stats(self) -> bool:
        if not self.stl_connected or self.stl_client is None:
            return False

        try:
            self.stl_client.clear_stats()
            return True
        except Exception as e:
            error_msg = f"Error clearing TRex stats: {e}"
            return False

    def start_stl_program(self, file_cfg: Optional[Path] = None) -> bool:

        if not self._ensure_generator_selected():
            return False

        if self.stl_process and self.stl_process.poll() is None:
            return False

        if file_cfg:
            filepath_cfg = Path(file_cfg)
        else:
            files = [f for f in self.traffic_profile.rglob("*.yaml") if f.is_file()]
            if not files:
                return False
            filepath_cfg = files[0]

        try:
            stl = self._read_yaml(filepath_cfg)
        except Exception as e:
            return False

        stl_filename = stl.get("stl_profile") if stl else None
        if not stl_filename:
            return False

        stl_filepath = global_paths.STL_PROFILE_DIR / stl_filename
        if not stl_filepath.exists():
            return False

        stl_args = stl.get("stl_profile_args") or {}
        self.stl_duration = stl_args.get("duration")
        self.stl_args = [str(v) for v in stl_args.values()]

        cmd = ["python3", str(stl_filepath)] + self.stl_args

        # Reenviamos la salida en vivo a la terminal
        try:
            self.stl_process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=self.stl_env,
                text=True,
                bufsize=1
            )
        except Exception as e:
            return False

        self.stl_output_thread = threading.Thread(
            target=self._stream_stl_output,
            args=(self.stl_process,),
            daemon=True
        )
        self.stl_output_thread.start()

        self.stl_filename = stl_filename
        self.stl_state = "Launched"
        self.stl_start_time = time.strftime("%Y-%m-%d %H:%M:%S")
        return True

    def _stream_stl_output(self, process: subprocess.Popen) -> None:
        """Reenvía la salida del proceso STL a la terminal."""
        try:
            for line in iter(process.stdout.readline, ""):
                if not line:
                    break
                sys.stdout.write(f"[STL] {line}")
                sys.stdout.flush()
        except (ValueError, OSError):
            pass
        finally:
            try:
                process.stdout.close()
            except Exception:
                pass

    def get_stl_status(self) -> Dict[str, Any]:
        if self.stl_process is not None:
            pid = self.stl_process.pid
            exit_code = self.stl_process.poll()
            if exit_code is None:
                status = "Running"
            else:
                status = "Finished" if exit_code == 0 else f"Error (exit {exit_code})"
                # Si el proceso terminó por sí mismo, actualizamos el estado
                # para que una llamada posterior a stop_stl_program no intente
                # detener un proceso ya finalizado.
                if self.stl_state == "Launched":
                    self.stl_state = "Finished"
            result = {
                "PID": pid,
                "Script": self.stl_filename or "Unknown",
                "Status": status,
                "Start Time": self.stl_start_time or "Unknown",
            }
            return result

        return {"PID": None, "Script": "None", "Status": "Stopped", "Start Time": "None"}

    def stop_stl_program(self, preconfirmation: bool = False) -> bool:
        if self.stl_process is not None and self.stl_process.poll() is not None:
            self.stl_state = "Finished"
            return True

        if self.stl_state != "Launched":
            return True

        try:
            if self.stl_process:
                self.stl_process.terminate()
                # Esperamos a que termine; si no, forzamos la parada.
                try:
                    self.stl_process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    self.stl_process.kill()
                    self.stl_process.wait(timeout=5)
            self.stl_state = "Forced Stop"
            return True
        except Exception:
            return False
