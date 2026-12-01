import time
from types import SimpleNamespace
from threading import Event

import numpy as np
import pytest

from producer.sv_clock import SampleClock
from producer.sv_capture import FrameWorker
from signal_processing.harmonics import analyze_window


def test_wrap_gaps_duplicate_reordering_and_segments():
    clock = SampleClock()
    start = 1800000000000000000
    def add(count, rev=1, elapsed=0, stream="a"):
        return clock.observe(stream,rev,count,start+elapsed)
    a,b,c = add(4798),add(4799),add(0)
    assert [x["sample_index"] for x in (a,b,c)] == [0,1,2]
    jump=add(4)
    assert jump["missing_before"]==3 and jump["sample_timestamp_epoch_ns"]==start+1250000
    assert add(4) is None and add(3) is None
    assert clock.duplicates==clock.reordered==1
    reset=add(0,rev=2)
    assert reset["timing_segment"]!=jump["timing_segment"] and reset["sample_timestamp_epoch_ns"]>jump["sample_timestamp_epoch_ns"]
    pause=add(1,rev=2,elapsed=2000000000)
    assert pause["timing_segment"]!=reset["timing_segment"]
    assert add(4,stream="b")["sample_index"]==0


@pytest.mark.parametrize("loss",[0,.15,.25])
def test_verified_relative_grid_thd(loss):
    n=np.arange(960)
    keep=(n*17 % 100)>=loss*100
    n=n[keep]
    theta=2*np.pi*n/80
    wave=np.cos(theta)+.10*np.cos(5*theta)+.05*np.cos(7*theta)
    stamps=np.rint(n*1e9/4800).astype("int64")
    result=analyze_window(stamps,wave[:,None],0,200000000,source_rates=[4800]*len(n),
                          sequences=n,trusted_times=[False]*len(n),segments=["seg"]*len(n))
    assert result.method==("fft" if not loss else "least_squares")
    assert result.thd_percent[0]==pytest.approx(11.18034,abs=.001)
    assert result.coverage==pytest.approx(len(n)/960)
    assert result.quality==("degraded" if loss else "valid")


def test_queue_overflow_does_not_block_and_drains():
    proceed,entered=Event(),Event()
    records=[]
    def handle(frame,ts):
        entered.set()
        proceed.wait(timeout=2)
        records.append(frame)
    worker=FrameWorker(SimpleNamespace(handle_bytes=handle,kafka_output=None),2)
    worker.thread.start()
    worker.submit(b'0',0)
    assert entered.wait(1)
    for i in range(4):
        worker.submit(bytes([i]),0)
    assert worker.stats["queue_dropped_frames"]==2
    proceed.set()
    worker.close()
    assert len(records)==3 and worker.stats["queue_depth_frames"]==0

