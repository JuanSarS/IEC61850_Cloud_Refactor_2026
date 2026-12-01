"""Relative 9-2LE acquisition grid for the verified laboratory stream."""
from dataclasses import dataclass
from uuid import uuid4


@dataclass
class Segment:
    revision: int
    count: int
    index: int
    origin_ns: int
    first_index: int
    received_ns: int
    segment_id: str

    def timestamp(self):
        return self.origin_ns + ((self.index - self.first_index) * 1_000_000_000 + 2400) // 4800


class SampleClock:
    def __init__(self):
        self.streams = {}
        self.duplicates = 0
        self.reordered = 0

    def observe(self, stream, revision, count, received_ns):
        old = self.streams.get(stream)
        reset = old is None or old.revision != revision
        if old and not reset:
            elapsed = received_ns - old.received_ns
            delta = (count - old.count) % 4800
            reset = elapsed < -100_000_000 or elapsed >= 500_000_000
            if not reset and delta == 0:
                self.duplicates += 1
                return None
            if not reset and delta >= 4800-32 and count != 0:
                self.reordered += 1
                return None
            if not reset:
                # A counter reset or ambiguous forward jump starts another grid.
                reset = delta >= 2400 or (count == 0 and old.count < 4500 and
                                          abs(delta / 4800 - elapsed / 1e9) > .05)
        if reset:
            index = 0 if old is None else old.index + 1
            anchor = received_ns if old is None else max(received_ns,old.timestamp()+208334)
            current = Segment(revision,count,index,anchor,index,received_ns,uuid4().hex)
            self.streams[stream] = current
            missed = 0
        else:
            current = old
            current.index += delta
            current.count = count
            current.received_ns = received_ns
            missed = delta - 1
        return dict(sample_index=current.index, sample_timestamp_epoch_ns=current.timestamp(),
                    timing_segment=current.segment_id, relative_clock_quality="counter_grid",
                    sample_rate_hz=4800, missing_before=missed)

