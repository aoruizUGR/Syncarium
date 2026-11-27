from trex_stl_lib.api import *
import argparse
import ast
import time
import yaml
import os
import signal
import sys
from typing import List, Dict, Tuple, Set

class stl_2:

    TRAFFIC_MODELS: Dict[str, Dict[str, int]] = {
        "TM1": {"big": 10, "med": 15, "lit": 75},
        "TM2": {"big": 33.33, "med": 33.33, "lit": 33.33},
        "TM3": {"big": 75, "med": 15, "lit": 10},
        "TMG": {"big": 100, "med": 0, "lit": 0},
        "TMM": {"big": 0, "med": 100, "lit": 0},
        "TML": {"big": 0, "med": 0, "lit": 100}
    }

    PORT_IPS: Dict[int, Tuple[str, str]] = {
        0: ("10.101.0.100", "10.102.0.100"),
        1: ("10.101.0.101", "10.102.0.101"),
        2: ("10.102.0.100", "10.101.0.100"),
        3: ("10.102.0.101", "10.101.0.101"),
        4: ("10.103.0.100", "10.104.0.100"),
        5: ("10.103.0.101", "10.104.0.101"),
        6: ("10.104.0.100", "10.103.0.100"),
        7: ("10.104.0.101", "10.103.0.101")
    }

    PAYLOADS: Dict[str, int] = {
        "big": 1476,
        "med": 534,
        "lit": 22
    }

    def __init__(
        self,
        duration_sec: int,
        load_percent: int,
        output_filename: str,
        traffic_model: str = "TM1",
        ports: List[int] = [0, 1],
        bandwith_total: int = 10_000_000_000,
        streams_size: int = 10,
        ramp_up_sec: int = 30
    ) -> None:
        self.duration_sec = duration_sec
        self.load_percent = load_percent
        self.output_filename = output_filename
        self.traffic_model = traffic_model
        self.ports = ports
        self.client = STLClient()
        self.bandwidth_total = bandwith_total
        self.streams_size = streams_size
        self.ramp_up_sec = ramp_up_sec

    def calculate_packet_size(self, payload: int) -> int:
        ip_udp, eth, preamble, sfd, ipg = 28, 18, 7, 1, 12
        return payload + ip_udp + eth + preamble + sfd + ipg

    def generate_ip_list(self, base_ip: str, count: int, exclude_ips: Set[str] = None) -> List[str]:
        if exclude_ips is None:
            exclude_ips = set()

        ip_parts = list(map(int, base_ip.split(".")))
        ips = []
        while len(ips) < count:
            ip_parts[-1] += 1
            for i in reversed(range(1, 4)):
                if ip_parts[i] > 254:
                    ip_parts[i] = 1
                    ip_parts[i - 1] += 1
            new_ip = ".".join(map(str, ip_parts))
            if new_ip not in exclude_ips:
                ips.append(new_ip)
        return ips
    
    def create_streams(self, port_id: int, src_ips: List[str], load_factor: float = 1.0) -> List[STLStream]:
        bandwidth_usable = self.load_percent * self.bandwidth_total / 100

        model = self.TRAFFIC_MODELS.get(self.traffic_model)
        if not model:
            raise ValueError(f"Unknown traffic model: {self.traffic_model}")

        sizes = {k: self.calculate_packet_size(v) for k, v in self.PAYLOADS.items()}
        bandwidths = {k: model[k] * bandwidth_usable / 100 for k in model}
        rates_pps = {k: ((bandwidths[k] / 8) / sizes[k] / self.streams_size) * load_factor for k in sizes}

        _, dst_ip = self.PORT_IPS.get(port_id, (None, None))
        if not dst_ip:
            raise ValueError(f"Invalid port_id: {port_id}")

        streams: List[STLStream] = []

        for i in range(self.streams_size):
            for j, pkt_type in enumerate(["big", "med", "lit"]):
                if model[pkt_type] == 0:
                    continue

                payload_char = pkt_type[0]
                payload = self.PAYLOADS[pkt_type] * payload_char
                src_ip = src_ips[i + j * self.streams_size]
                pkt = Ether() / IP(src=src_ip, dst=dst_ip) / UDP(dport=12, sport=1025) / payload
                stream = STLStream(packet=STLPktBuilder(pkt=pkt), mode=STLTXCont(pps=rates_pps[pkt_type]))
                streams.append(stream)
        return streams


    def run(self) -> None:
        def handle_sigterm(signum, frame):
            print("\n🔴 Señal de terminación recibida. Deteniendo tráfico y desconectando...")
            try:
                self.client.stop(self.ports)
                self.client.disconnect()
            except Exception as e:
                print(f"Error al detener el tráfico: {e}")
            sys.exit(0)

        signal.signal(signal.SIGTERM, handle_sigterm)
        signal.signal(signal.SIGINT, handle_sigterm)

        
        try:
            all_ports = list(range(8))

            self.client.connect()
            self.client.reset(all_ports)
            self.client.clear_stats(all_ports)

            used_ips = set()

            port_ips_map = {}
            for port in self.ports:
                src_ip_base, _ = self.PORT_IPS.get(port, (None, None))
                if not src_ip_base:
                    raise ValueError(f"Invalid port_id: {port}")

                new_ips = self.generate_ip_list(src_ip_base, self.streams_size * 3, exclude_ips=used_ips)
                used_ips.update(new_ips)
                port_ips_map[port] = new_ips

            for step in range(self.ramp_up_sec):
                factor = (step + 1) / self.ramp_up_sec
                print(f"Ramp-up step {step+1}/{self.ramp_up_sec} - carga: {factor * self.load_percent:.2f}%", end='\r', flush=True)

                for port in self.ports:
                    streams = self.create_streams(port, src_ips=port_ips_map[port], load_factor=factor)
                    self.client.remove_all_streams(port)
                    self.client.add_streams(streams, ports=[port])

                self.client.start(self.ports, force=True)
                time.sleep(1)
                self.client.stop(self.ports)

            self.client.clear_stats(all_ports)
            self.client.start(self.ports, force=True)
            time.sleep(30)
            
            start_exec = time.time_ns()
            print(f"Duración: {self.duration_sec} segundos")

            for i in range(self.duration_sec):
                print(f"{i + 1} segundo", end='\r', flush=True)
                time.sleep(1)

            stop_exec = time.time_ns()
            elapsed = stop_exec - start_exec

            print(f"Tiempo transcurrido: {elapsed / 1e9:.2f} segundos")

            self.client.stop(self.ports)
            time.sleep(10)

            stats = self.client.get_stats()
            opackets_total = sum(stats[port]["opackets"] for port in self.ports)
            ipackets_total = sum(stats[port]["ipackets"] for port in self.ports)

            lost_packets = opackets_total - ipackets_total
            loss_percent = (lost_packets / opackets_total * 100) if opackets_total > 0 else 0

            print(f"Paquetes enviados: {opackets_total}")
            print(f"Paquetes recibidos: {ipackets_total}")
            print(f"Paquetes perdidos: {lost_packets}")
            print(f"Porcentaje de pérdida: {loss_percent:.8f}%")

            self.save_results(opackets_total, ipackets_total)

        except STLError as e:
            print(f"STLError: {e}")
        finally:
            self.client.disconnect()



    def save_results(self, opackets: int, ipackets: int) -> None:
        if self.output_filename == "-":
            return

        if not os.path.exists(self.output_filename):
            print(f"File '{self.output_filename}' not found.")
            return

        new_data = {
            "traffic_packets": {
                "output_packets": opackets,
                "input_packets": ipackets,
                "packet_loss": 100 - (ipackets / opackets * 100)
            }
        }

        with open(self.output_filename, 'r+') as f:
            content = yaml.safe_load(f)    
            content.update(new_data)
            f.seek(0)
            yaml.dump(content, f, default_flow_style=False)
            f.truncate()



if __name__ == "__main__":

    parser = argparse.ArgumentParser(description="Traffic Generator Script")

    parser.add_argument("seconds", type=int, help="Duration in seconds")
    parser.add_argument("load_percentage", type=int, help="Load percentage")
    parser.add_argument("traffic_model", type=str, help="Traffic model")
    parser.add_argument("ports", type=str, help="List of ports, e.g.: \"[0,1]\"")
    parser.add_argument("output_filename", type=str, help="Output file name")

    args = parser.parse_args()

    duration = args.seconds
    load = args.load_percentage
    traffic_model = args.traffic_model
    ports = ast.literal_eval(args.ports)
    output_filename = args.output_filename

    tg = stl_2(
        duration_sec=duration,
        load_percent=load,
        output_filename=output_filename,
        traffic_model=traffic_model,
        ports=ports
    )
    tg.run()
