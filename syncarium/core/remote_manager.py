import time
import threading
import yaml
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fabric import Connection

import path_config.global_paths as global_paths


class RemoteManager:
    """Manages PTP processes on remote machines over SSH using Fabric.

    Exposes the same PTP API as LocalManager (load_clients, start_ptp,
    stop_ptp, ping_server, show_logs) so it can be used as a drop-in
    replacement in ExperimentOrchestrator. The remote user must have
    enough privileges to run ptp4l (root is recommended).
    """

    REMOTE_WORKDIR = "/tmp/syncarium_ptp"

    def __init__(self) -> None:
        self.remote_profile_dir = global_paths.REMOTE_PROFILE_DIR
        self.ptp_clients_profile_dir = global_paths.PTP_CLIENTS_PROFILE_DIR
        self.linuxptp_profile_dir = global_paths.LINUXPTP_PROFILE_DIR
        self.log_dir = global_paths.LOG_DIR

        self.machines: Dict[str, Dict[str, Any]] = {}
        self.loaded_clients: Dict[str, Dict[str, Any]] = {}
        self._connections: Dict[str, Connection] = {}
        self._lock = threading.Lock()

    def _resolve_config_path(self, file_cfg: str, base_dir: Path) -> Path:
        path = Path(file_cfg)
        return path if path.is_absolute() else base_dir / path

    def _read_yaml(self, filepath: Path) -> Optional[Dict[str, Any]]:
        with open(filepath, 'r') as f:
            return yaml.safe_load(f)

    def _connection_for(self, machine_name: str) -> Connection:
        if machine_name not in self._connections:
            m = self.machines[machine_name]
            connect_kwargs: Dict[str, Any] = {}
            if m.get("key_path"):
                connect_kwargs["key_filename"] = str(Path(m["key_path"]).expanduser())

            self._connections[machine_name] = Connection(
                host=m["host"],
                user=m.get("user", "root"),
                port=int(m.get("port", 22)),
                connect_kwargs=connect_kwargs,
                timeout=10,
            )
        return self._connections[machine_name]

    @staticmethod
    def _is_valid_pid(pid: str) -> bool:
        try:
            pid_int = int(pid)
            return 1 <= pid_int <= 4194304  # Linux PID max
        except (ValueError, OverflowError):
            return False

    def _run_remote(
        self, cmd: str, conn: Connection, timeout: int = 60
    ) -> Tuple[bool, Optional[str]]:
        try:
            result = conn.run(cmd, warn=True, hide=True, timeout=timeout)
            if result.return_code != 0:
                msg = (result.stderr or result.stdout).strip() or f"Exit code {result.return_code}"
                return False, msg
            return True, (result.stdout or result.stderr).strip()
        except Exception as e:
            # Connection error — remove from pool if present
            self._connections.clear()
            return False, str(e)

    def _put_file(
        self, local_path: Path, remote_path: str, conn: Connection
    ) -> Tuple[bool, Optional[str]]:
        """Copy a file to the remote host with verification."""
        try:
            conn.put(str(local_path), remote_path)
            ok, err = self._run_remote(f"test -f {remote_path}", conn)
            if not ok:
                return False, "File verification failed after put"
            return True, None
        except Exception as e:
            return False, str(e)

    def load_machines(
        self, file_cfg: Optional[str] = None
    ) -> Tuple[bool, Optional[str]]:
        if not file_cfg:
            return False, "Configuration file path is missing."

        filepath_cfg = self._resolve_config_path(file_cfg, self.remote_profile_dir)
        if not filepath_cfg.exists():
            return False, f"Configuration file not found: {filepath_cfg}"

        try:
            config = self._read_yaml(filepath_cfg)
            if config is None or config.get("machines") is None:
                return False, "Configuration file does not contain a 'machines' key."

            for name, m in config["machines"].items():
                if not m.get("host"):
                    return False, f"Machine '{name}' is missing the 'host' field."

            self.machines = config["machines"]
            return True, None
        except Exception as e:
            return False, f"YAML Parsing Error: {str(e)}"

    def test_connections(self) -> List[Dict[str, str]]:
        results = []
        for name in self.machines:
            try:
                self._connection_for(name).run("true", hide=True, warn=True)
                results.append({"machine": name, "status": "Connected"})
            except Exception as e:
                first_line = str(e).strip().splitlines()[0] if str(e).strip() else "Unknown error"
                results.append({"machine": name, "status": f"Error: {first_line}"})
        return results

    def load_clients(
        self, file_cfg: Optional[str] = None
    ) -> Tuple[bool, Optional[str]]:
        if not file_cfg:
            return False, "Configuration file path is missing."

        filepath_cfg = self._resolve_config_path(file_cfg, self.ptp_clients_profile_dir)
        if not filepath_cfg.exists():
            return False, f"Configuration file not found: {filepath_cfg}"

        try:
            yaml_data = self._read_yaml(filepath_cfg) or {}
            clients = yaml_data.get("ptp_clients", {})

            valid_clients = {}
            for client_name, client_data in clients.items():
                machine = client_data.get("machine")
                config_file = client_data.get("config")
                if not machine or machine not in self.machines:
                    print(f"Warning: client '{client_name}' references unknown machine '{machine}'")
                    continue
                if not config_file or not (self.linuxptp_profile_dir / config_file).exists():
                    print(f"Warning: client '{client_name}' references missing config '{config_file}'")
                    continue
                valid_clients[client_name] = client_data

            with self._lock:
                self.loaded_clients.clear()
                self.loaded_clients.update(valid_clients)

            return True, f"Loaded {len(self.loaded_clients)} clients"
        except Exception as e:
            return False, str(e)

    def start_ptp(self, stop_existing: bool = True) -> List[Dict[str, Any]]:
        if stop_existing:
            self.stop_ptp()

        with self._lock:
            if not self.loaded_clients:
                return []
            clients_snapshot = dict(self.loaded_clients)

        launched_processes: List[Dict[str, Any]] = []

        for client_name, data in clients_snapshot.items():
            machine = data.get("machine")
            config_file = data["config"]
            namespace = data.get("namespace")
            remote_log_path = f"{self.REMOTE_WORKDIR}/ptp-{client_name}.log"

            try:
                conn = self._connection_for(machine)

                ok, err = self._run_remote(
                    f"mkdir -p {self.REMOTE_WORKDIR}", conn
                )
                if not ok:
                    data["status"] = "Failed"
                    continue

                ok, err = self._put_file(
                    self.linuxptp_profile_dir / config_file,
                    f"{self.REMOTE_WORKDIR}/{config_file}",
                    conn,
                )
                if not ok:
                    data["status"] = "Failed"
                    continue

                ptp_cmd = (
                    f"ptp4l -f {self.REMOTE_WORKDIR}/{config_file} "
                    f"-H -q -m"
                )

                if namespace:
                    cmd_base = f"ip netns exec {namespace}"
                    ptp_cmd = f"{cmd_base} {ptp_cmd}"

                launch_cmd = (
                    f"setsid nohup bash -c '{ptp_cmd}' "
                    f"> {remote_log_path} 2>&1 < /dev/null & echo $!"
                )

                ok, result_output = self._run_remote(launch_cmd, conn)

                if not ok:
                    data["status"] = "Failed"
                    continue

                pid = result_output.strip().splitlines()[-1].strip() if result_output.strip() else ""
                if not pid or not self._is_valid_pid(pid):
                    data["status"] = "Failed (invalid PID)"
                    continue

                time.sleep(0.8)

                check_ok, check_out = self._run_remote(
                    f"kill -0 {pid} 2>/dev/null && echo alive || echo dead", conn
                )
                if not check_ok or "alive" not in (check_out or ""):
                    data["status"] = "Failed (not running)"
                    continue

                info = {"pid": pid, "status": "Running"}
                data.update(info)
                launched_processes.append({
                    "client": client_name,
                    "machine": machine,
                    "log": f"{machine}:{remote_log_path}",
                    **info
                })

            except Exception:
                data["status"] = "Error"

        return launched_processes

    def stop_ptp(self) -> bool:
        if not self.machines:
            with self._lock:
                self.loaded_clients.clear()
            return True

        for machine_name in self.machines:
            conn = self._connection_for(machine_name)
            ok, output = self._run_remote("pgrep -x ptp4l", conn)
            if ok and output:
                for line in output.strip().splitlines():
                    pid = line.strip()
                    if self._is_valid_pid(pid):
                        self._run_remote(f"kill -9 {pid}", conn)

        with self._lock:
            self.loaded_clients.clear()

        return True

    def ping_server(self) -> List[Dict[str, str]]:
        with self._lock:
            if not self.loaded_clients:
                return []
            clients_snapshot = dict(self.loaded_clients)

        results: List[Dict[str, str]] = []
        for client_name, data in clients_snapshot.items():
            machine = data.get("machine")
            namespace = data.get("namespace")
            config_path = self.linuxptp_profile_dir / data["config"]

            try:
                server_ip = next(
                    (line.strip().split()[1] for line in config_path.read_text().splitlines()
                     if "UDPv4" in line and len(line.split()) >= 2),
                    None
                )
                if not server_ip:
                    results.append({"client": client_name, "status": "No Server IP in Config"})
                    continue

                conn = self._connection_for(machine)
                ping_cmd = f"ping -c 5 {server_ip}"
                if namespace:
                    ping_cmd = f"ip netns exec {namespace} {ping_cmd}"

                ok, output = self._run_remote(ping_cmd, conn)
                if not ok:
                    results.append({"client": client_name, "status": f"Error: {output}"})
                else:
                    last_line = output.strip().split('\n')[-1] if output else ""
                    results.append({
                        "client": client_name,
                        "status": "Success",
                        "output": last_line
                    })

            except Exception as e:
                results.append({"client": client_name, "status": f"Error: {str(e)}"})

            time.sleep(0.5)
        return results

    def show_logs(self, client_name: str) -> str:
        with self._lock:
            if client_name not in self.loaded_clients:
                return f"Error: Client '{client_name}' is not loaded."
            machine = self.loaded_clients[client_name].get("machine")
            remote_log_path = f"{self.REMOTE_WORKDIR}/ptp-{client_name}.log"

        try:
            conn = self._connection_for(machine)
            ok, output = self._run_remote(f"tail -n 100 {remote_log_path}", conn)
            if not ok or not output or not output.strip():
                return f"Error: Log file for {client_name} does not exist on {machine}."
            return output
        except Exception as e:
            return f"Error reading log file: {e}"
