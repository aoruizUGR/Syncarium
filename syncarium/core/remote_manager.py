import time
import yaml

from datetime import datetime
from pathlib import Path
from typing import Optional, List, Dict, Any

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


    def _resolve_config_path(self, file_cfg: str, base_dir: Path) -> Path:
        path = Path(file_cfg)
        return path if path.is_absolute() else base_dir / path

    def _read_yaml(self, filepath: Path) -> Optional[Dict[str, Any]]:
        with open(filepath, 'r') as f:
            return yaml.safe_load(f)


    def load_machines(self, file_cfg: Optional[str] = None) -> tuple[bool, Optional[str]]:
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
            )
        return self._connections[machine_name]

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


    def load_clients(self, file_cfg: Optional[str] = None) -> bool:
        if not file_cfg:
            return False

        filepath_cfg = self._resolve_config_path(file_cfg, self.ptp_clients_profile_dir)
        if not filepath_cfg.exists():
            return False

        try:
            yaml_data = self._read_yaml(filepath_cfg) or {}
            self.loaded_clients = yaml_data.get("ptp_clients", {})

            for client_name, client_data in list(self.loaded_clients.items()):
                machine = client_data.get("machine")
                if not machine or machine not in self.machines:
                    del self.loaded_clients[client_name]

            return len(self.loaded_clients) > 0
        except Exception:
            return False

    def start_ptp(self, stop_existing: bool = True) -> List[Dict[str, Any]]:
        if stop_existing:
            self.stop_ptp()

        if not self.loaded_clients:
            return []

        launched_processes = []

        for client_name, data in self.loaded_clients.items():
            machine = data.get("machine")
            config_file = data["config"]
            namespace = data.get("namespace")
            remote_log_path = f"{self.REMOTE_WORKDIR}/ptp-{client_name}.log"

            try:
                conn = self._connection_for(machine)
                conn.run(f"mkdir -p {self.REMOTE_WORKDIR}", hide=True, warn=True)
                conn.put(
                    str(self.linuxptp_profile_dir / config_file),
                    f"{self.REMOTE_WORKDIR}/{config_file}"
                )

                ptp_cmd = f"ptp4l -f {self.REMOTE_WORKDIR}/{config_file} -H -q -m"
                if namespace:
                    ptp_cmd = f"ip netns exec {namespace} {ptp_cmd}"

                launch_cmd = (
                    f"setsid nohup bash -c '{ptp_cmd}' "
                    f"> {remote_log_path} 2>&1 < /dev/null & echo $!"
                )
                result = conn.run(launch_cmd, hide=True, warn=True)
                pid = result.stdout.strip().splitlines()[-1].strip() if result.stdout.strip() else ""

                time.sleep(0.8)

                check = conn.run(f"kill -0 {pid} 2>/dev/null && echo alive || echo dead", hide=True, warn=True)
                if "alive" not in check.stdout:
                    data["status"] = "Failed"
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
            self.loaded_clients = {}
            return True

        try:
            for machine_name in self.machines:
                conn = self._connection_for(machine_name)
                result = conn.run("pgrep -a ptp4l", hide=True, warn=True)
                lines = result.stdout.strip().splitlines()
                for line in lines:
                    conn.run(f"kill -9 {line.split()[0]}", hide=True, warn=True)

            self.loaded_clients = {}
            return True
        except Exception:
            return False

    def ping_server(self) -> List[Dict[str, str]]:
        if not self.loaded_clients:
            return []

        results = []
        for client_name, data in self.loaded_clients.items():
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

                ping_cmd = f"ping -c 5 {server_ip}"
                if namespace:
                    ping_cmd = f"ip netns exec {namespace} {ping_cmd}"

                output = self._connection_for(machine).run(ping_cmd, hide=True, warn=True).stdout.strip()
                results.append({
                    "client": client_name,
                    "status": "Success",
                    "output": output.split('\n')[-1] if output else ""
                })

            except Exception as e:
                results.append({"client": client_name, "status": f"Error: {str(e)}"})

            time.sleep(0.5)
        return results

    def show_logs(self, client_name: str) -> str:
        if client_name not in self.loaded_clients:
            return f"Error: Client '{client_name}' is not loaded."

        machine = self.loaded_clients[client_name].get("machine")
        remote_log_path = f"{self.REMOTE_WORKDIR}/ptp-{client_name}.log"

        try:
            result = self._connection_for(machine).run(f"tail -n 100 {remote_log_path}", hide=True, warn=True)
            if not result.stdout.strip():
                return f"Error: Log file for {client_name} does not exist on {machine}."
            return result.stdout
        except Exception as e:
            return f"Error reading log file: {e}"
