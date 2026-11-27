"""Small Kafka envelope adapter. Does not modify source signal samples."""
from __future__ import annotations

class SampleBatchBuffer:
    def __init__(self, batch_size: int, emit):
        if not 1 <= int(batch_size) <= 4800:
            raise ValueError('--batch-size must be 1..4800 logical samples')
        self.batch_size = int(batch_size)
        self.emit = emit
        self.pending = []

    def add(self, sample: dict):
        if len(self.pending) >= self.batch_size:
            self.flush()
        self.pending.append(sample)
        if len(self.pending) >= self.batch_size:
            self.flush()

    def flush(self):
        if not self.pending:
            return
        records = self.pending
        if self.batch_size == 1:
            payload = records[0]  # LEGACY wire format: one JSON sample per message
        else:
            payload = {
                'schema': 'iec61850.samples.batch.v1',
                'sample_count': len(records),
                'nominal_sample_rate_hz': 4800,
                'MeasurePoint': records[0].get('MeasurePoint', 'UNKNOWN'),
                'samples': records,
            }
        self.emit(payload, len(records))
        self.pending = []


def expand_message(message):
    """Common contract for existing consumers; backward compatible with single samples."""
    if isinstance(message, dict) and message.get('schema') == 'iec61850.samples.batch.v1':
        data = message.get('samples')
        if not isinstance(data, list) or len(data) == 0 or len(data) > 4800:
            raise ValueError('invalid or oversized batch')
        if not all(isinstance(x, dict) for x in data):
            raise ValueError('batch must contain individual sample objects')
        return data
    if isinstance(message, dict):
        return [message]
    raise ValueError('invalid Kafka payload')
