"""Replay recorded Ethernet frames at nominal rate to a local librdkafka mock broker."""
import sys
import time
from pathlib import Path
from decimal import Decimal

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from confluent_kafka import Producer
from scapy.utils import RawPcapNgReader
from producer.sv_capture import FrameWorker
from sv_consumer_generic import Consumer, KafkaOutput

def main(path):
    mock=Producer({"test.mock.num.brokers":1})
    broker=next(iter(mock.list_topics(timeout=5).brokers.values()))
    output=KafkaOutput(f"{broker.host}:{broker.port}","sv-benchmark",batch_size=960)
    output.source_name="sv"
    consumer=Consumer("9-2le",None,0x4001,None,"MU01_MU01",0,200000,output)
    worker=FrameWorker(consumer,4800*15)
    worker.thread.start()
    started=time.monotonic()
    with RawPcapNgReader(path) as source:
        for index,(frame,meta) in enumerate(source):
            if index%48==0:
                delay=started+index/4800-time.monotonic()
                if delay>0: time.sleep(delay)
            timestamp=Decimal((meta.tshigh<<32)+meta.tslow)/meta.tsresol
            worker.submit(frame,timestamp)
    worker.close()
    output.close()
    elapsed=time.monotonic()-started
    print("REPLAY",elapsed,output.samples_acked/elapsed,worker.stats,flush=True)
    assert not worker.stats["queue_dropped_frames"]
    assert consumer.accepted==output.samples_acked==output.samples_offered
    assert output.samples_acked/elapsed >= .99*4800

if __name__=="__main__":
    main(sys.argv[1])

