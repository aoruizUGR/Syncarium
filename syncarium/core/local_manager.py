import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import path_config.global_paths as global_paths
import psutil
import yaml


class LocalManager:

    def __init__(self) -> None:
        self.config_dir = global_paths.NAMESPACES_PROFILE_DIR
        self.linuxptp_dir = global_paths.LINUXPTP_DIR
        self.ptp_clients_profile_dir = global_paths.PTP_CLIENTS_PROFILE_DIR
        self.linuxptp_profile_dir = global_paths.LINUXPTP_PROFILE_DIR
        self.log_dir = global_paths.LOG_DIR
        self.loaded_clients: Dict[str, Any] = {}
        self._client_lock = threading.Lock()

    @staticmethod
    def _sanitize_name(name: str) -> str:
        return name.replace('"', '\\"').replace("'", "'\\''").replace("$", "\\$")

    @staticmethod
    def _run(
        cmd: str, timeout: int = 30, shell: bool = True
    ) -> tuple[bool, Optional[str]]:
        try:
            result = subprocess.run(
                cmd, shell=shell, capture_output=True, text=True, timeout=timeout
            )
            if result.returncode != 0:
                msg = (result.stderr or result.stdout).strip()
                return False, msg or f"Exit code {result.returncode}"
            return True, None
        except subprocess.TimeoutExpired:
            return False, f"Timed out after {timeout}s"
        except Exception as e:
            return False, str(e)

    @staticmethod
    def _run_list(
        args: list[str], timeout: int = 30
    ) -> tuple[bool, Optional[str]]:
        try:
            result = subprocess.run(
                args, capture_output=True, text=True, timeout=timeout
            )
            if result.returncode != 0:
                msg = (result.stderr or result.stdout).strip()
                return False, msg or f"Exit code {result.returncode}"
            return True, result.stdout
        except subprocess.TimeoutExpired:
            return False, f"Timed out after {timeout}s"
        except Exception as e:
            return False, str(e)

    def _list_namespaces(self) -> list[str]:
        ok, output = self._run_list(["ip", "netns", "list"])
        if not ok or not output:
            return []
        return [line.split()[0] for line in output.strip().splitlines() if line]

    @staticmethod
    def _resolve_config_path(file_cfg: str, base_dir: Path) -> Path:
        path = Path(file_cfg)
        return path if path.is_absolute() else base_dir / path

    @staticmethod
    def _read_yaml(filepath: Path) -> Optional[Dict[str, Any]]:
        with open(filepath, "r") as f:
            return yaml.safe_load(f)

    @staticmethod
    def _is_valid_pid(pid_str: str) -> bool:
        try:
            pid = int(pid_str)
            return pid > 0 and psutil.pid_exists(pid)
        except (ValueError, OSError):
            return False

    def load_namespaces(
        self, file_cfg: Optional[str] = None
    ) -> tuple[bool, Optional[str]]:
        if not file_cfg:
            return False, "Configuration file path is missing."

        filepath_cfg = self._resolve_config_path(file_cfg, self.config_dir)
        if not filepath_cfg.exists():
            return False, f"Configuration file not found: {filepath_cfg}"

        try:
            config = self._read_yaml(filepath_cfg)
            if config is None:
                return False, "Configuration file is empty."
            if "namespaces" not in config:
                return False, "Configuration file does not contain a 'namespaces' key."
            return True, None
        except Exception as e:
            return False, f"YAML Parsing Error: {str(e)}"

    def start_namespaces(
        self, file_cfg: Optional[str] = None
    ) -> tuple[bool, Optional[str]]:
        ok, err = self.load_namespaces(file_cfg)
        if not ok:
            return False, err

        filepath_cfg = self._resolve_config_path(file_cfg, self.config_dir)
        try:
            config = self._read_yaml(filepath_cfg)
        except Exception as e:
            return False, f"Error reading file: {str(e)}"

        errors: list[str] = []
        for ns_name, cfg in (config.get("namespaces") or {}).items():
            ip_mask = cfg.get("IP/mask")
            gw = cfg.get("gateway")
            iface = cfg.get("interface")
            if not all([ns_name, ip_mask, iface]):
                continue

            sn = self._sanitize_name(ns_name)
            si = self._sanitize_name(iface)

            ops = [
                f"ip netns add {sn}",
                f"ip link set {si} netns {sn}",
                f"ip netns exec {sn} ip addr add {ip_mask} dev {si}",
                f"ip netns exec {sn} ip link set dev {si} up",
            ]
            if gw:
                ops.append(
                    f"ip netns exec {sn} ip route add default via {gw} dev {si}"
                )
            ops.append(
                f"ip netns exec {sn} sysctl -w "
                f"net.ipv6.conf.{si}.disable_ipv6=1"
            )

            for op in ops:
                ok, err = self._run(op)
                if not ok:
                    errors.append(f"{ns_name}: {err}")

        if errors:
            return False, "; ".join(errors)
        return True, f"Namespaces started: {', '.join((config.get('namespaces') or {}).keys())}"

    def _kill_all_processes_in_ns(
        self,
        ns_name: str,
        proc_root: Path = Path("/proc"),
        ns_dir: Path = Path("/var/run/netns"),
    ) -> tuple[bool, Optional[str]]:
        """Kill all user-space processes (PID >= 2) inside a network namespace.

        `ip netns exec` only switches the network namespace, not the PID
        namespace, so a `pgrep` run inside it would see the whole host. A
        process belongs to the namespace when the inode of its
        /proc/<pid>/ns/net matches the inode of the /var/run/netns/<name>
        bind mount; only those PIDs are killed (plain `kill`, since PIDs are
        system-wide).
        """
        ns_file = ns_dir / ns_name
        try:
            target_ino = os.stat(ns_file).st_ino
        except OSError:
            return True, None  # namespace file gone — nothing to kill

        pids_to_kill: list[str] = []
        try:
            entries = list(proc_root.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid < 2:  # Skip kernel/init processes
                continue
            try:
                ino = os.stat(entry / "ns" / "net").st_ino
            except OSError:
                continue  # process exited or not readable
            if ino == target_ino:
                pids_to_kill.append(str(pid))

        if not pids_to_kill:
            return True, None

        killed_err = []
        for pid_str in pids_to_kill:
            k, e = self._run_list(["kill", "-9", pid_str], timeout=5)
            if not k:
                killed_err.append(f"{pid_str}: {e}")

        if killed_err:
            return False, f"Failed to kill PIDs: {'; '.join(killed_err)}"
        return True, None

    def stop_namespaces(self) -> tuple[bool, Optional[str]]:
        """Stop and delete all network namespaces.

        For each namespace it:
        1. Kills all processes inside the namespace (including ptp4l).
        2. Waits for processes to fully exit so kernel releases resources.
        3. Deletes the namespace, retrying if the kernel isn't ready yet.

        Returns (success, message) where *message* is a human-readable summary
        of per-namespace results, suitable for display in the UI.
        """
        ns_results: list[str] = []

        # Kill all processes inside each namespace AND globally
        for ns in self._list_namespaces():
            ok, err = self._kill_all_processes_in_ns(ns)
            if not ok:
                ns_results.append(f"⚠ {ns}: process kill failed — {err}")

        # Kill ptp4l from root namespace too (global cleanup)
        self.stop_ptp()

        # Wait for kernel to release network resources after processes exit
        time.sleep(0.5)

        # Retry loop for namespace deletion (kernel may not be ready immediately)
        max_retries = 3
        for attempt in range(max_retries):
            remaining: list[str] = []
            for ns in self._list_namespaces():
                ok, err = self._run_list(["ip", "netns", "delete", ns], timeout=10)
                if not ok:
                    remaining.append(ns)

            if not remaining:
                break

            # Some namespaces survived — wait and retry only those
            time.sleep(1.0)
            for ns in remaining:
                ok, err = self._run_list(["ip", "netns", "delete", ns], timeout=10)
                if not ok:
                    ns_results.append(f"✗ {ns}: delete failed — {err}")

        # Build result summary
        if ns_results:
            summary = "Namespace cleanup completed with errors:\n" + "\n".join(ns_results)
            return False, summary

        return True, "All namespaces deleted successfully."

    def load_clients(
        self, file_cfg: Optional[str] = None
    ) -> tuple[bool, Optional[str]]:
        if not file_cfg:
            return False, "No config file provided."

        filepath_cfg = self._resolve_config_path(file_cfg, self.ptp_clients_profile_dir)
        if not filepath_cfg.exists():
            return False, f"Config file not found: {filepath_cfg}"

        try:
            data = self._read_yaml(filepath_cfg) or {}
        except Exception as e:
            return False, f"YAML parse error: {e}"

        ptp_clients = data.get("ptp_clients")
        if not isinstance(ptp_clients, dict):
            return False, "'ptp_clients' section missing or invalid."

        existing_namespaces = set(self._list_namespaces())
        with self._client_lock:
            filtered: Dict[str, Any] = {}
            for name, info in ptp_clients.items():
                ns = info.get("namespace")
                iface = info.get("interface")
                if ns not in existing_namespaces:
                    continue
                if not iface:
                    continue
                info.setdefault("priority", 128)
                info.setdefault("config_file", "default")
                filtered[name] = info

            self.loaded_clients = filtered

        return True, f"Loaded {len(filtered)} PTP clients"

    def start_ptp(self, stop_existing: bool = True) -> list[dict[str, Any]]:
        # Snapshot BEFORE stop_ptp(), which clears loaded_clients
        with self._client_lock:
            if not self.loaded_clients:
                return []
            clients_snapshot = dict(self.loaded_clients)

        if stop_existing:
            self.stop_ptp()

        self.log_dir.mkdir(parents=True, exist_ok=True)
        launched: list[dict[str, Any]] = []
        failures: list[str] = []

        for client_name, data in clients_snapshot.items():
            config_path = self.linuxptp_profile_dir / data["config"]
            namespace = data["namespace"]
            log_path = self.log_dir / f"ptp-{client_name}.log"
            log_path.write_text(f"[{datetime.now()}] Log reset for {client_name}\n")

            command = [
                "ip", "netns", "exec", namespace,
                str(self.linuxptp_dir / "ptp4l"),
                "-f", str(config_path), "-H", "-q", "-m",
            ]

            try:
                with open(log_path, "a") as lf:
                    ptp_process = subprocess.Popen(
                        command,
                        stdout=lf, stderr=subprocess.STDOUT,
                        stdin=subprocess.DEVNULL, close_fds=True,
                        preexec_fn=os.setpgrp,
                    )

                if not self._wait_for_child_ptp4l(ptp_process.pid, timeout=3):
                    data["status"] = "Failed"
                    failures.append(f"{client_name}: no ptp4l child spawned")
                    continue

                child = self._find_ptp4l_child(ptp_process.pid)
                if not child:
                    data["status"] = "Failed"
                    failures.append(f"{client_name}: could not find ptp4l process")
                    continue

                data.update({"pid": child.pid, "status": "Running"})
                launched.append({
                    "client": client_name, "log": str(log_path),
                    "pid": child.pid, "status": "Running",
                })

            except Exception as e:
                data["status"] = "Error"
                failures.append(f"{client_name}: {e}")

        for item in launched:
            clients_snapshot[item["client"]].update(
                {"pid": item.get("pid"), "status": item.get("status")}
            )

        if failures:
            print(f"PTP start warnings: {'; '.join(failures)}")
        return launched

    def _wait_for_child_ptp4l(self, parent_pid: int, timeout: float = 3.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            try:
                if not psutil.pid_exists(parent_pid):
                    return False
                proc = psutil.Process(parent_pid)
                for child in proc.children(recursive=True):
                    if "ptp4l" in child.name():
                        return True
            except (psutil.NoSuchProcess, ProcessLookupError):
                pass
            time.sleep(0.1)
        return False

    @staticmethod
    def _find_ptp4l_child(parent_pid: int) -> Optional[psutil.Process]:
        try:
            if not psutil.pid_exists(parent_pid):
                return None
            for child in psutil.Process(parent_pid).children(recursive=True):
                if "ptp4l" in child.name():
                    return child
        except (psutil.NoSuchProcess, ProcessLookupError):
            pass
        return None

    def stop_ptp(self) -> bool:
        ok, output = self._run_list(["pgrep", "-x", "ptp4l"])
        pids_to_kill: list[str] = []
        if ok and output:
            for line in output.strip().splitlines():
                parts = line.split()
                if parts and self._is_valid_pid(parts[0]):
                    pids_to_kill.append(parts[0])

        failed_pids = []
        if pids_to_kill:
            for pid_str in pids_to_kill:
                self._run_list(["kill", "-9", pid_str], timeout=5)
            # Wait up to 10s for processes to actually terminate
            end_time = time.time() + 10
            while time.time() < end_time:
                still_alive = [
                    pid for pid in pids_to_kill
                    if psutil.pid_exists(int(pid))
                ]
                if not still_alive:
                    break
                time.sleep(0.2)
            # Any PIDs that survived the wait are truly deadlocked
            for pid_str in pids_to_kill:
                if psutil.pid_exists(int(pid_str)):
                    failed_pids.append(pid_str)
            if failed_pids:
                print(
                    f"Warning: could not kill ptp4l PID {', '.join(failed_pids)}"
                )

        if self.log_dir.exists():
            with self._client_lock:
                names_to_clean = list(self.loaded_clients.keys())
            for client_name in names_to_clean:
                log_path = self.log_dir / f"ptp-{client_name}.log"
                if log_path.is_file():
                    log_path.unlink(missing_ok=True)

        with self._client_lock:
            self.loaded_clients.clear()

        return not failed_pids

    def ping_server(self) -> List[Dict[str, str]]:
        with self._client_lock:
            clients_snapshot = dict(self.loaded_clients)

        results: List[Dict[str, str]] = []
        errors: list[str] = []

        for client_name, data in clients_snapshot.items():
            namespace = data["namespace"]
            config_path = self.linuxptp_profile_dir / data["config"]

            try:
                text = config_path.read_text()
                server_ip = None
                for line in text.splitlines():
                    if "UDPv4" in line and len(line.split()) >= 2:
                        server_ip = line.strip().split()[1]
                        break

                if not server_ip:
                    errors.append(f"{client_name}: No Server IP in Config")
                    continue

                ok, output = self._run_list(
                    ["sudo", "ip", "netns", "exec", namespace,
                     "ping", "-c", "5", server_ip],
                    timeout=10,
                )
                if not ok or not output:
                    errors.append(f"{client_name}: {output or 'No response'}")
                else:
                    last_line = output.strip().split("\n")[-1]
                    results.append(
                        {"client": client_name, "status": "Success", "output": last_line}
                    )

            except Exception as e:
                errors.append(f"{client_name}: {e}")

        if errors:
            print(f"Ping errors: {'; '.join(errors)}")
        return results

    def show_logs(self, client_name: str) -> str:
        with self._client_lock:
            loaded = dict(self.loaded_clients)

        if client_name not in loaded:
            return f"Error: Client '{client_name}' is not loaded."

        log_path = self.log_dir / f"ptp-{client_name}.log"
        if not log_path.exists():
            return f"Error: Log file for {client_name} does not exist."

        try:
            lines = log_path.read_text().splitlines(keepends=True)
            return "".join(lines[-100:])
        except Exception as e:
            return f"Error reading log file: {e}"
