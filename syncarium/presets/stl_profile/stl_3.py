import stl_path
from trex_stl_lib.api import *

import sys
import time
import json
from datetime import datetime, timedelta
from interval_timer import IntervalTimer

def create_stream (port_id, perc):

    streams_size = 10
    bandwidth_load   = perc
    bandwidth_total  = 10000000000
    bandwidth_usable = bandwidth_load * bandwidth_total / 100

    big_packets_load = 60
    med_packets_load = 10
    lit_packets_load = 30

    big_packets_bandwidth = big_packets_load * bandwidth_usable / 100
    med_packets_bandwidth = med_packets_load * bandwidth_usable / 100
    lit_packets_bandwidth = lit_packets_load * bandwidth_usable / 100

    big_packets_payload = 1476
    med_packets_payload = 534
    lit_packets_payload = 22

    ip_udp    = 28
    eth       = 18
    preamble  = 7
    sfd       = 1
    ipg       = 12

    big_packets = big_packets_payload + ip_udp + eth + preamble + sfd + ipg
    med_packets = med_packets_payload + ip_udp + eth + preamble + sfd + ipg
    lit_packets = lit_packets_payload + ip_udp + eth + preamble + sfd + ipg

    rate_pps_big_total = (big_packets_bandwidth / 8) / big_packets
    rate_pps_med_total = (med_packets_bandwidth / 8) / med_packets
    rate_pps_lit_total = (lit_packets_bandwidth / 8) / lit_packets

    rate_pps_big_stream = rate_pps_big_total / streams_size
    rate_pps_med_stream = rate_pps_med_total / streams_size
    rate_pps_lit_stream = rate_pps_lit_total / streams_size

    Streams = [None] * (streams_size * 3)
    MACs = [None] * streams_size * 3

    if   port_id == 0:
        src_mac  = "0xa00000000000"
        dest_mac = "b0:00:00:00:00:01"
    elif port_id == 1:
        src_mac  = "0xb00000000000"
        dest_mac = "a0:00:00:00:00:01"
    elif port_id == 2:
        src_mac  = "0xc00000000000"
        dest_mac = "d0:00:00:00:00:01"
    elif port_id == 3:
        src_mac  = "0xd00000000000"
        dest_mac = "c0:00:00:00:00:01"

    for i in range(streams_size *3):
        src_mac = "{:012X}".format(int(src_mac, 16) + 1)
        MACs[i] = ':'.join(src_mac[i]+src_mac[i+1] for i in range(0, len(src_mac), 2))

    for i in range(streams_size):
        big_packet = Ether(src=MACs[i], dst=dest_mac)/IP()/UDP(dport=12,sport=1025)/(big_packets_payload * 'b')
        stream_big = STLStream( packet = STLPktBuilder(pkt = big_packet), mode = STLTXCont( pps = rate_pps_big_stream ),)
        Streams[i] = stream_big

        med_packet = Ether(src=MACs[i+streams_size], dst=dest_mac)/IP()/UDP(dport=12,sport=1025)/(med_packets_payload * 'm')
        stream_med = STLStream( packet = STLPktBuilder(pkt = med_packet), mode = STLTXCont( pps = rate_pps_med_stream ),)
        Streams[i+streams_size] = stream_med

        lit_packet = Ether(src=MACs[i+streams_size+streams_size], dst=dest_mac)/IP()/UDP(dport=12,sport=1025)/(lit_packets_payload * 'l')
        stream_lit = STLStream( packet = STLPktBuilder(pkt = lit_packet), mode = STLTXCont( pps = rate_pps_lit_stream ),)
        Streams[i+streams_size+streams_size] = stream_lit

    return Streams

def net_overload(fn,sec,init,fin):

    c = STLClient()
    passed = True

    try:
        min_load = init
        max_load = fin
        steps    = max_load - min_load
        time_steps = (sec/steps)/2

        c.connect()
        c.reset(ports = [0,1,2,3])

        stream_port_0 = create_stream(0, min_load)
        stream_port_1 = create_stream(1, min_load)
        stream_port_2 = create_stream(2, min_load)
        stream_port_3 = create_stream(3, min_load)
        c.add_streams(stream_port_0, ports = [0])
        c.add_streams(stream_port_1, ports = [1])
        c.add_streams(stream_port_2, ports = [2])
        c.add_streams(stream_port_3, ports = [3])

        time.sleep(15)
        c.clear_stats(ports=[0,1,2,3])
        start_exec = time.time_ns()

        done = False
        actual_load=min_load
        c.start(ports = [0,1,2,3],force=True)

        for i in range(steps+1):
            done = False
            for interval in IntervalTimer(time_steps):
                if done == False:
                    if i==0:
                        c.start(ports = [0,1,2,3],force=True)
                    else:
                        next_load = actual_load+1
                        multi = 100*(next_load-actual_load)/actual_load
                        c.update(ports=[0,1,2,3],mult=str(multi)+"%+")
                        actual_load = next_load
                    done = True
                else:
                    break
        
        actual_load=max_load
        for i in range(steps):
            done = False
            for interval in IntervalTimer(time_steps):
                if done == False:
                    next_load = actual_load-1
                    multi = -(100*(next_load-actual_load)/actual_load)
                    c.update(ports=[0,1,2,3],mult=str(multi)+"%-")
                    actual_load = next_load
                    done = True
                else:
                    break

        c.stop(ports = [0,1,2,3])

        stop_exec = time.time_ns()
        elapsed = stop_exec - start_exec
        time.sleep(15)

        stats = c.get_stats()
        opackets_total = stats[0]["opackets"] + stats[1]["opackets"] + stats[2]["opackets"] + stats[3]["opackets"]
        ipackets_total = stats[0]["ipackets"] + stats[1]["ipackets"] + stats[2]["ipackets"] + stats[3]["ipackets"]

        filename =  "./results/" + fn + "-" + datetime.fromtimestamp(start_exec // 1000000000).strftime("%Y%m%d-%H%M%S") + ".json"

        output_json_file = open(filename, 'w')

        output_json = {
            "timestamps": { },
            "hr": { },
            "traffic_packets":{ }
        }
        output_json_timestamps = {
            "start_ns"  : start_exec,
            "stop_ns"   : stop_exec,
            "elapsed_ns": elapsed
        }
        output_json_hr = {
            "start_hr"  : str(datetime.fromtimestamp(start_exec // 1000000000)),
            "stop_hr"   : str(datetime.fromtimestamp(stop_exec  // 1000000000)),
            "elapsed_hr": str(timedelta(seconds=elapsed // 1000000000))
        }
        output_json_traffic_packets = {
            "output_packets" : opackets_total,
            "input_packets"  : ipackets_total,
            "packet_loss"    : 100 - (ipackets_total/opackets_total*100)
        }

        output_json["timestamps"] = output_json_timestamps
        output_json["hr"] = output_json_hr
        output_json["traffic_packets"] = output_json_traffic_packets

        json.dump(output_json, output_json_file, indent=4)
        output_json_file.close()

    except STLError as e:
        passed = False
        print (e)

    finally:
        c.disconnect()


if __name__ == "__main__":
    if (len(sys.argv) != 5):
        print("\tScript usage: # python ./stl_net_overload_tg0.py filename n_seconds initial_load final_load")
        sys.exit(0)

    net_overload(sys.argv[1],int(sys.argv[2]),int(sys.argv[3]),int(sys.argv[4]))
