"""Acquire raw Npcap frames without waiting for parsing, batching or Kafka."""
from ctypes import byref
from decimal import Decimal
from queue import Queue, Empty, Full
from threading import Thread
import time


class FrameWorker:
    def __init__(self, consumer, capacity):
        self.consumer = consumer
        self.queue = Queue(capacity)
        self.error = None
        self.stats = dict(captured_frames=0, queue_dropped_frames=0, queue_depth_frames=0,
                          queue_peak_frames=0, queue_capacity_frames=capacity, npcap_drops=None)
        if consumer.kafka_output:
            consumer.kafka_output.capture_stats = self.stats
        self.thread = Thread(target=self.run, name="SV decoding and publication")

    def submit(self, frame, stamp):
        self.stats["captured_frames"] += 1
        try:
            self.queue.put_nowait((frame, stamp))
        except Full:
            self.stats["queue_dropped_frames"] += 1
        depth = self.queue.qsize()
        self.stats.update(queue_depth_frames=depth, queue_peak_frames=max(depth,self.stats["queue_peak_frames"]))

    def run(self):
        try:
            while True:
                try:
                    item = self.queue.get(timeout=.1)
                except Empty:
                    if self.consumer.kafka_output:
                        self.consumer.kafka_output.producer.poll(0)
                        self.consumer.kafka_output._heartbeat()
                    continue
                if item is None:
                    return
                self.consumer.handle_bytes(*item)
                self.stats["queue_depth_frames"] = self.queue.qsize()
        except Exception as exc:
            self.error = exc

    def close(self):
        while self.thread.is_alive():
            try:
                self.queue.put(None,timeout=.1)
                break
            except Full:
                continue
        self.thread.join()
        if self.error:
            raise RuntimeError("SV publication worker stopped") from self.error


def capture(args, consumer, bpf):
    from scapy.all import conf
    from scapy.libs.winpcapy import pcap_stat, pcap_stats
    sock = conf.L2listen(iface=args.iface, filter=bpf)
    worker = FrameWorker(consumer, 4800 * args.queue_seconds)
    started = time.monotonic()
    deadline = started + args.duration if args.duration else float("inf")
    worker.thread.start()
    try:
        while time.monotonic() < deadline and not worker.error:
            _, frame, stamp = sock.recv_raw()
            if frame is None:
                continue
            # Scapy's float timestamp loses precision. Npcap supplies a timeval.
            stamp_raw = sock.pcap_fd.header.contents.ts
            stamp = Decimal(stamp_raw.tv_sec) + Decimal(stamp_raw.tv_usec).scaleb(-6)
            worker.submit(frame, stamp)
            if args.count and worker.stats["captured_frames"] >= args.count:
                break
    finally:
        worker.stats["capture_elapsed_s"] = time.monotonic() - started
        try:
            stats = pcap_stat()
            if pcap_stats(sock.pcap_fd.pcap,byref(stats)) == 0:
                worker.stats["npcap_drops"] = stats.ps_drop
        finally:
            sock.close()
            worker.close()
            print("[capture]", worker.stats)

