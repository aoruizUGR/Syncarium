import streamlit as st

from typing import Dict, Any

from syncarium.core.remote_manager import RemoteManager
from syncarium.ui.local_manager_view import render_preset_section, render_upload_section
from syncarium.ui.utils import show_success_refresh


def render_remote_manager(objs: Dict[str, Any]) -> None:
    rm: RemoteManager = objs["remote_manager"]
    st.header("🌍 External Manager Control")

    tab1, tab2 = st.tabs([
        "🖥️ Machines",
        "⏱️ PTP Management"
    ])

    with tab1:
        st.subheader("Remote Machines")
        if rm.machines:
            machines_status = [
                {
                    "Machine": name,
                    "Host": data.get("host"),
                    "User": data.get("user", "root"),
                    "Port": str(data.get("port", 22)),
                    "Key Path": data.get("key_path", "N/A")
                }
                for name, data in rm.machines.items()
            ]
            st.table(machines_status)
        else:
            st.info("No machines loaded. Use the configuration section below.")

        st.markdown("### Manage Machine Configurations")
        col_m1, col_m2 = st.columns(2)

        def load_machines_from_config(file_cfg: str) -> None:
            with st.spinner("Loading machines..."):
                success, error_msg = rm.load_machines(file_cfg=file_cfg)
                if success:
                    show_success_refresh("Machines loaded successfully!")
                else:
                    st.error(error_msg)

        with col_m1:
            render_preset_section(
                rm.remote_profile_dir, "Select Machines Configuration",
                "🚀 Load Machines from Preset", load_machines_from_config
            )

        with col_m2:
            render_upload_section(
                "Upload Custom Machines Config",
                "🚀 Load Machines from Upload", "machines_upload", load_machines_from_config
            )

        st.markdown("### Connection Check")
        if rm.machines:
            if st.button("🔌 Test Connections"):
                results = rm.test_connections()
                for res in results:
                    if "Error" in res["status"]:
                        st.error(f"{res['machine']}: {res['status']}")
                    else:
                        st.success(f"{res['machine']}: {res['status']}")

    with tab2:
        st.subheader("PTP Client Status")
        if rm.loaded_clients:
            clients_status = [
                {
                    "Client": client_name,
                    "Machine": data.get("machine"),
                    "PID": str(data.get("pid", "N/A")),
                    "Namespace": data.get("namespace", "N/A"),
                    "Interface": data.get("interface"),
                    "Config File": data.get("config", "N/A"),
                    "Status": data.get("status", "Loaded")
                }
                for client_name, data in rm.loaded_clients.items()
            ]
            st.table(clients_status)
        else:
            st.info("No PTP clients loaded. Use the configuration section below.")

        st.markdown("### Manage PTP Configurations")
        col_ptp1, col_ptp2 = st.columns(2)

        def start_ptp_from_config(file_cfg: str) -> None:
            with st.spinner("Loading and starting PTP..."):
                ok, msg = rm.load_clients(file_cfg=file_cfg)
                if ok:
                    processes = rm.start_ptp(stop_existing=True)
                    if processes:
                        show_success_refresh("PTP processes launched successfully!", 3)
                    else:
                        st.error("Configuration loaded but no processes were launched.")
                else:
                    st.error(msg or "Failed to load configuration. Check that every client references a loaded machine.")

        with col_ptp1:
            render_preset_section(
                rm.ptp_clients_profile_dir, "Select PTP Configuration",
                "🚀 Load and Start PTP from Preset", start_ptp_from_config
            )

        with col_ptp2:
            render_upload_section(
                "Upload Custom PTP Config",
                "🚀 Load and Start PTP from Upload", "remote_ptp_upload", start_ptp_from_config
            )

        st.markdown("### PTP Clients Cleanup")
        if st.button("Stop all PTP", type="primary", use_container_width=True):
            if rm.stop_ptp():
                show_success_refresh("All remote PTP processes stopped!")
            else:
                st.error("Error occurred while stopping PTP.")

        st.markdown("### Tools")
        if rm.loaded_clients:
            if st.button("📡 Ping PTP Server"):
                results = rm.ping_server()
                for res in results:
                    if "Error" in res["status"]:
                        st.error(f"{res['client']}: {res['status']}")
                    else:
                        st.success(f"{res['client']}: {res['status']}")
                        st.caption(f"Output: {res['output']}")

            selected_client = st.selectbox("Select Client to View Logs", options=list(rm.loaded_clients.keys()))
            if st.button("📄 Show PTP Logs"):
                log_content = rm.show_logs(selected_client)
                if log_content.startswith("Error:"):
                    st.error(log_content)
                else:
                    st.info(f"Showing last 100 lines of {selected_client}")
                    st.code(log_content, language="log")
        else:
            st.warning("No clients loaded to view logs.")
