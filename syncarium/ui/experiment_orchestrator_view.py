import time

import streamlit as st

import path_config.global_paths as global_paths

from syncarium.core.experiment_orchestrator import ExperimentOrchestrator
from syncarium.core.experiment import Experiment


def _exp_row(exp: Experiment, pos) -> dict:
    """Fila común para las tablas de experimento actual y cola."""
    return {
        "Pos": pos,
        "Name": exp.fn_hashid,
        "PTP Clients": ", ".join(exp.ptp_clients) or "—",
        "Data Extractor Sources": ", ".join(exp.data_extractor_sources) or "—",
        "STL Profile": exp.stl_fn or "—",
        "PTP Start (s)": exp.ptp_start,
        "STL Start (s)": exp.stl_start,
        "DExt Start (s)": exp.data_extractor_start,
        "Duration (s)": exp.duration,
        "State": exp.state,
    }


def _list_experiment_presets() -> list[str]:
    try:
        return sorted(f.name for f in global_paths.EXPERIMENTS_DIR.glob("*.yaml"))
    except Exception:
        return []


def render_exp_orchestra(objs: dict) -> None:
    if "experiment_orchestrator" not in objs:
        objs["experiment_orchestrator"] = ExperimentOrchestrator(
            objs["local_manager"], objs["traffic_generator"]
        )
    eo: ExperimentOrchestrator = objs["experiment_orchestrator"]

    st.header("🧪 Experiment Orchestrator")
    st.markdown("---")

    st.markdown("### 🏃 Current Experiment")
    if eo.current_experiment is not None:
        exp = eo.current_experiment
        st.table([_exp_row(exp, "▶")])
        if exp.start_ts is not None:
            started = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(exp.start_ts))
            elapsed = max(0.0, time.time() - exp.start_ts)
            st.caption(f"Started at {started} · Elapsed: {elapsed:.0f}s / {exp.duration}s")
        if exp.state == "Running":
            if st.button("⏹️ Stop Current Experiment", key="stop_current_exp_btn"):
                eo.stop_current_exp()
                st.success("Current experiment stopped")
                st.rerun()
    else:
        st.info("No experiment currently running")

    st.markdown("### 📊 Experiment Queue")
    if eo.queue:
        st.table([_exp_row(exp, i + 1) for i, exp in enumerate(eo.queue)])
    else:
        st.info("Queue is empty")

    st.markdown("### 📋 Queue Management")
    col_add, col_remove = st.columns(2)
    with col_add:
        st.markdown("**Add Experiment to Queue**")
        presets = _list_experiment_presets()
        if presets:
            selected_preset = st.selectbox(
                "Select experiment configuration", presets, key="exp_preset_select"
            )
            if st.button("➕ Add to Queue", key="add_exp_btn"):
                preset_path = global_paths.EXPERIMENTS_DIR / selected_preset
                try:
                    ok, msg = eo.queue_experiment(file_cfg=str(preset_path))
                    if ok:
                        st.success(f"Experiment '{selected_preset}' added to queue")
                    else:
                        st.error(msg or "Failed to add experiment to queue.")
                except Exception as e:
                    st.error(f"Error adding experiment: {e}")
                st.rerun()
        else:
            st.warning(f"No experiment presets found in {global_paths.EXPERIMENTS_DIR}")

    with col_remove:
        st.markdown("**Remove Experiment from Queue**")
        if eo.queue:
            options = [
                f"{i + 1}. {exp.fn_hashid} (Duration: {exp.duration}s, State: {exp.state})"
                for i, exp in enumerate(eo.queue)
            ]
            selected = st.selectbox(
                "Choose experiment to remove:", options, key="remove_exp_select"
            )
            if st.button("🗑️ Remove Selected Experiment", key="remove_exp_btn"):
                idx = int(selected.split(".")[0]) - 1
                if 0 <= idx < len(eo.queue):
                    removed = eo.queue.pop(idx)
                    st.success(f"Experiment '{removed.fn_hashid}' removed from queue")
                else:
                    st.error(f"Invalid index: {idx}")
                st.rerun()
        else:
            st.info("Queue is empty, nothing to remove")

    st.markdown("### 🚀 Launch Controls")
    queue_running = eo.queue_thread is not None and eo.queue_thread.is_alive()
    exp_running = (
        eo.current_experiment is not None and eo.current_experiment.state == "Running"
    )
    busy = queue_running or exp_running

    c1, c2, c3 = st.columns(3)
    with c1:
        if st.button(
            "▶️ Launch First Experiment",
            disabled=busy or not eo.queue,
            key="launch_first_btn",
        ):
            eo.launch_first_exp()
            st.success("First experiment launched")
            st.rerun()
    with c2:
        if st.button(
            "🚀 Launch Full Queue", disabled=busy or not eo.queue, key="launch_queue_btn"
        ):
            eo.launch_queue()
            st.success("Queue launched")
            st.rerun()
    with c3:
        if st.button("🛑 Stop Queue", disabled=not busy, key="stop_queue_btn"):
            eo.stop_queue()
            st.success("Queue stopped")
            st.rerun()

    st.markdown("### 📈 Queue Launch Status")
    s1, s2, s3 = st.columns(3)
    s1.metric("Experiments in Queue", len(eo.queue))
    s2.metric("Queue Thread", "Active" if queue_running else "Idle")
    s3.metric(
        "Current Experiment",
        eo.current_experiment.state if eo.current_experiment is not None else "None",
    )

    st.markdown("#### 🕘 Experiment History")
    if eo.history:
        history_rows = []
        for i, exp in enumerate(eo.history):
            row = _exp_row(exp, i + 1)
            if exp.start_ts is not None and exp.end_ts is not None:
                row["Started"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(exp.start_ts))
                row["Duration (s)"] = f"{exp.end_ts - exp.start_ts:.0f}"
            history_rows.append(row)
        st.table(history_rows)
    else:
        st.info("No finished experiments yet")

    st.markdown("---")

    st.markdown("### ⏱️ Inter-Experiment Delay")
    st.markdown("Configure delay between experiments")
    delay = st.number_input(
        "Delay (seconds)",
        min_value=0,
        max_value=3600,
        value=eo.interexp_delay or 900,
        key="interexp_delay",
    )
    if st.button("💾 Set Delay", key="set_delay_btn"):
        eo.interexp_delay = delay
        st.success(f"Inter-experiment delay set to {delay} seconds")
        st.rerun()
