#!/usr/bin/env python3
"""Configure system hugepages for DPDK.

Writes nr_hugepages to /proc/sys/vm/ and mounts hugetlbfs at /mnt/huge.
Requires root privileges (uid 0).
"""
import os
import subprocess
import sys

# Default hugepage count — should be configurable via preset in future
DEFAULT_HUGEPAGES = 1024


def run_command(command: str) -> bool:
    try:
        subprocess.run(command, shell=True, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except subprocess.CalledProcessError:
        return False


def configure_hugepages(nr_hugepages: int = DEFAULT_HUGEPAGES) -> bool:
    """Configure hugepages and mount hugetlbfs.

    Args:
        nr_hugepages: Number of 2MB hugepages to allocate (default 1024).

    Returns:
        True if successful, False on any failure.
    """
    try:
        with open("/proc/sys/vm/nr_hugepages", "w") as f:
            f.write(str(nr_hugepages))
    except IOError:
        return False

    mount_point = "/mnt/huge"
    if not os.path.exists(mount_point):
        try:
            os.makedirs(mount_point, exist_ok=True)
        except OSError:
            return False

    try:
        result = subprocess.run(["mount", "-l"], capture_output=True, text=True, check=True)
        if "hugetlbfs" not in result.stdout:
            if not run_command(f"sudo mount -t hugetlbfs nodev {mount_point}"):
                return False
    except subprocess.CalledProcessError:
        return False

    return True


def main() -> int:
    if os.geteuid() != 0:
        return 1

    if configure_hugepages():
        return 0
    else:
        return 1


if __name__ == "__main__":
    sys.exit(main())
