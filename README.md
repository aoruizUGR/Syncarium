# Syncarium

**Syncarium** is a software tool developed as part of the doctoral thesis _"Time Transfer and High Precision Synchronization in Spine-Leaf Topologies for Datacenters"_ at the University of Granada. It is a **Streamlit web GUI** that simplifies the configuration, deployment, and monitoring of high-precision time synchronization (PTP) platforms in distributed environments.

---

## 🧪 Purpose

Syncarium enables:

- Automated deployment of PTP clients (`ptp4l` from [linuxptp](https://github.com/linuxptp/linuxptp)) inside Linux network namespaces, locally and on remote machines over SSH.
- Automated execution of traffic generation with [TRex](https://github.com/cisco-system-traffic-generator/trex-core) for controlled load during measurements.
- Scheduling of full experiments (PTP start/stop, traffic, data extraction) from a single YAML recipe.
- Extraction and storage of synchronization metrics (offsets, path delay, PPS counters, system counters) into CSV/YAML files for temporal data analysis and visualization.

---

## ✨ Features

| Module | Description |
|---|---|
| 📊 **Dashboard** | System telemetry: CPU/RAM/temperature metrics, kernel info, and network interfaces. |
| 🌐 **Local Manager** | Creates/destroys local network namespaces and runs `ptp4l` clients inside them (via `ip netns` + sudo). |
| 🌍 **External Manager** | Same capabilities on remote machines over SSH (Fabric), using a drop-in API of the local manager. |
| 🚦 **Traffic Generator** | TRex-based traffic generation: DPDK driver binding, hugepage setup, STL profile selection and arguments. |
| 🧪 **Experiment Orchestrator** | Queues, starts, stops, and monitors experiments defined in YAML: schedules PTP start/stop, traffic and data extraction by time offsets, with run history. |
| 📈 **Data Extractor** | Parses PTP logs (regex), PPS analyzer output and system counters while the experiment runs; writes one CSV + YAML per experiment into `output/`. |
| 🛑 **Emergency Shutdown** | Global button that stops every running component at once. |

Everything is driven by **YAML presets** (namespaces, PTP clients, remote machines, DPDK profiles, STL/traffic profiles, data sources and experiments), so an entire experiment can be reproduced from a single file.

---

## 📁 Project Structure

```
syncarium_dev/
├── syncarium/                      # Main package
│   ├── main.py                     # Streamlit entry point (all views)
│   ├── core/                       # Business logic
│   │   ├── local_manager.py        # Local netns + ptp4l management
│   │   ├── remote_manager.py       # Remote netns + ptp4l over SSH (Fabric)
│   │   ├── traffic_generator.py    # TRex / DPDK traffic generation
│   │   ├── experiment.py           # Experiment model (YAML → run)
│   │   ├── experiment_orchestrator.py  # Scheduling, queue and history
│   │   ├── data_extractor.py       # Multiprocessing metrics extraction
│   │   └── dsources/               # Data sources: FileLog, PPSAnalyzer, Counter
│   ├── ui/                         # Streamlit views (dashboard, managers, tgen, orchestrator)
│   ├── presets/                    # YAML configuration profiles
│   │   ├── namespaces/             # Network namespace definitions
│   │   ├── ptp/                    # ptp4l client definitions (+ linuxptp/*.conf)
│   │   ├── remote/machines.yaml    # SSH targets for the External Manager
│   │   ├── dpdk/                   # DPDK driver/PCI binding profiles
│   │   ├── stl_profile/            # TRex STL scripts/profiles
│   │   ├── traffic_profile/        # Traffic generator presets
│   │   ├── datasources/            # DataExtractor source presets
│   │   └── experiments/            # Full experiment recipes
│   └── utils/                      # Hugepage config, DPDK devbind helpers
├── path_config/global_paths.py     # All path constants + monitoring settings
├── scripts/                        # Hardware helper scripts (PPS, TimeStick)
├── logs/                           # Runtime PTP log files
├── output/                         # Experiment results (<name>_<hash>.csv / .yaml)
├── requirements.txt
└── run_syncarium.sh                # Launcher script
```

---

## 🖥️ Requirements

| Component | Requirement |
|---|---|
| OS | Linux x86_64 (root/sudo privileges at runtime) |
| Python | ≥ 3.10 |
| [linuxptp](https://github.com/linuxptp/linuxptp) | `ptp4l` binary. By default expected in a sibling checkout: `../linuxptp_versions/linuxptp-3.1.1` |
| [TRex](https://github.com/cisco-system-traffic-generator/trex-core) | Traffic generator with the `_t-rex-64` binary. By default expected in `../traffic_generators` |
| DPDK | Tools for PCI driver binding (`dpdk-devbind`) and hugepages |
| iproute2 | `ip netns` support |
| SSH | For the External Manager (key-based auth recommended) |

> ⚠️ The default locations of linuxptp and TRex are **sibling directories** of this repository. If yours differ, adjust `LINUXPTP_DIR` and `TGEN_DIR` in [`path_config/global_paths.py`](path_config/global_paths.py).

Optional hardware support:

- **Intel NICs (X710/X810)** — PPS SMA configuration via `scripts/config_pps_Intel710.sh` / `config_pps_Intel810.sh`.
- **TimeStick** — driver setup via `scripts/devdriver_TimeStick.sh`; ready-made presets in `presets/ptp/preset_timestick.yaml`, `presets/namespaces/preset_timestick.yaml` and `presets/datasources/preset_timestick_filelog.yaml`.

---

## 📦 Installation

There is no packaging step; install the Python dependencies directly:

```bash
git clone <repository-url> syncarium_dev
cd syncarium_dev

python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt   # streamlit, pyyaml, psutil, fabric
```

Then place (or point to) the external tools:

1. A linuxptp checkout with `ptp4l` built — default: `../linuxptp_versions/linuxptp-3.1.1`.
2. A TRex installation with `_t-rex-64` — default: `../traffic_generators`.

If either lives elsewhere, edit `path_config/global_paths.py`.

---

## 🚀 Running

The canonical launcher is:

```bash
chmod +x run_syncarium.sh
./run_syncarium.sh
```

which runs:

```bash
sudo env PATH="$PATH" python3 -m streamlit run syncarium/main.py --server.port=8501 --server.headless=true
```

Open `http://<host>:8501` in your browser.

> ⚠️ **The whole application runs as root** (required for network namespaces, `ptp4l`, DPDK and TRex). Only run it on machines you trust.

---

## 🧭 Basic Usage

### 1. Define your environment

- **Namespaces** — one YAML per topology in `syncarium/presets/namespaces/`:

  ```yaml
  namespaces:
    TimeStick_ns:
      IP/mask:   "10.102.0.10/24"
      gateway:   "10.102.0.1"
      interface: "PTP_TimeStick"
  ```

- **PTP clients** — in `syncarium/presets/ptp/`, referencing a linuxptp config file stored in `syncarium/presets/ptp/linuxptp/`:

  ```yaml
  ptp_clients:
    TimeStick:
      config: TimeStick.conf
      namespace: TimeStick_ns
      interface: PTP_TimeStick
  ```

- **Remote machines** (External Manager) — `syncarium/presets/remote/machines.yaml`:

  ```yaml
  machines:
    node1:
      host: 192.168.1.10
      user: root
      port: 22
      key_path: ~/.ssh/id_rsa
  ```

### 2. Manage PTP manually (optional)

Use the **🌐 Local Manager** or **🌍 External Manager** views to create/destroy namespaces and start/stop `ptp4l` clients on demand — useful for testing before running a full experiment.

### 3. Generate traffic (optional)

In the **🚦 Traffic Generator** view, select a DPDK binding profile (`presets/dpdk/`), an STL script/profile (`presets/stl_profile/`) and its arguments, then start TRex.

### 4. Run an experiment

An experiment is a single YAML recipe in `syncarium/presets/experiments/`. Example (see [`preset_experiment.yaml`](syncarium/presets/experiments/preset_experiment.yaml)):

```yaml
namespaces:
  TimeStick_ns: { IP/mask: "10.102.0.10/24", gateway: "10.102.0.1", interface: "PTP_TimeStick" }

ptp_clients:
  TimeStick: { config: TimeStick.conf, namespace: TimeStick_ns, interface: PTP_TimeStick }

stl_profile: "stl_1.py"
stl_profile_args:
  duration: 20
  load_percentage: 10
  traffic_model: "SPTM"

data_extractor_sources:
  TimeStick_PTP_Log:
    data_class: FileLogDataSource
    pattern: "master offset\\s+(?P<offset>-?\\d+)\\s+s2\\s+freq\\s+(?P<freq>[+-]?\\d+)\\s+path delay\\s+(?P<delay>\\d+)"
    filepath: ptp-TimeStick.log

ptp_start: 10            # seconds after t0 to start PTP
stl_start: 10            # seconds after t0 to start traffic
data_extractor_start: 15 # seconds after t0 to start metric extraction
ptp_stop_at_end: true
total_duration: 60
output_filepath: "PresetExperiment"
```

Load it in the **🧪 Experiment Orchestrator** view and queue it. The orchestrator schedules PTP, traffic and data extraction by their offsets; results are written to `output/<name>_<hash>.csv` (plus a `.yaml` copy) and raw logs land in `logs/`.

---

## ⚙️ Configuration

All paths and connection settings are centralized in [`path_config/global_paths.py`](path_config/global_paths.py). Per-feature YAML profiles live under `syncarium/presets/`:

| Directory | Configures |
|---|---|
| `namespaces/` | Network namespaces to create (IP, gateway, interface) |
| `ptp/` | `ptp4l` clients (linuxptp config, namespace, interface) |
| `remote/` | SSH targets for the External Manager |
| `dpdk/` | DPDK driver/PCI binding profiles (e.g. `8ports_ice.yaml`, `8ports_vfio.yaml`) |
| `stl_profile/`, `traffic_profile/` | TRex STL scripts and traffic generator presets |
| `datasources/` | DataExtractor source presets (file log, PPS analyzer, counters) |
| `experiments/` | Full experiment recipes combining all of the above |

---

## 🛠️ Helper Scripts

```bash
# Configure a 1PPS SMA on Intel X710/X810 NICs
sudo ./scripts/config_pps_Intel810.sh <interface> <SMA1|SMA2> <IN|OUT>
sudo ./scripts/config_pps_Intel710.sh <interface> <SMA1|SMA2> <IN|OUT>

# TimeStick driver setup
sudo ./scripts/devdriver_TimeStick.sh
```

---

## 📜 License

This software is distributed under the **GPL-3.0** license. You can find it in the `LICENSE` file.

> If you are a researcher and wish to reuse Syncarium in your experiments, please cite this tool and its authorship appropriately.

---

## 👨‍🔬 Author

**Alberto Ortega Ruiz**  
PhD Student  
Time-based Technologies and Networks Lab  
University of Granada  
aoruiz@ugr.es

---

## 🤝 Contributions

- Víctor Vázquez Rodríguez  
- NetTimeLogic GmbH, Switzerland

Contributions are welcome from researchers and developers interested in time synchronization. Please open an _issue_ or submit a _pull request_.
