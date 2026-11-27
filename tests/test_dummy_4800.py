import unittest
from unittest.mock import Mock, patch
from datetime import datetime, timezone
from producer.dummy_4800 import RATE_HZ, sample_at, run_dummy_4800

class Sink:
    def __init__(self): self.messages=[]
    def send(self, obj): self.messages.append(obj)

class DummyTests(unittest.TestCase):
    def test_sample_rate_nominal(self):
        self.assertEqual(RATE_HZ, 4800)
        a=sample_at(0);b=sample_at(4800)
        fmt='%Y/%m/%d %H:%M:%S.%f'
        self.assertEqual((datetime.strptime(b['timeStamp'],fmt)-datetime.strptime(a['timeStamp'],fmt)).total_seconds(),1)
        self.assertTrue(a['is_test']);self.assertEqual(a['MeasurePoint'],'MOCK_GE_MU_4800')
        self.assertEqual(len(a['voltages']),3)
    def test_event(self):
        normal=sample_at(int(1.0*RATE_HZ),'mixed')
        event=sample_at(int(2.10*RATE_HZ),'mixed')
        self.assertFalse(normal['mock_event_active']);self.assertTrue(event['mock_event_active'])
    def test_run_short_without_broker(self):
        clock = Mock()
        ticks = iter(i / 1000 for i in range(1000))
        clock.perf_counter.side_effect = lambda: next(ticks)
        sink = Sink()
        with patch('producer.dummy_4800.time', clock):
            result = run_dummy_4800(sink, duration=0.1)
        self.assertEqual(result['samples_offered'],480)
        self.assertEqual(len(sink.messages),480)

if __name__=='__main__':unittest.main()


def test_mock_variable_profile_preserves_source_sample_clock(monkeypatch):
    from producer import dummy_4800

    class Clock:
        tick = 0

        def perf_counter(self):
            self.tick += .0025
            return self.tick

        def sleep(self, interval):
            self.tick += interval

    # A reduced simulated clock keeps the same cycles of deliberate omissions.
    monkeypatch.setattr(dummy_4800, "RATE_HZ", 40)
    monkeypatch.setattr(dummy_4800, "time", Clock())
    sink = Sink()
    stats = dummy_4800.run_dummy_4800(sink, 60, profile="variable")
    retained = [sample["sample_index"] for sample in sink.messages]
    assert [sum(lo <= i < lo + 800 for i in retained) for lo in (0, 800, 1600)] == [800, 600, 400]
    assert stats["samples_captured"] == 2400 and stats["synthetic_dropped"] == 600
    assert all(sample["sample_rate_hz"] == 40 for sample in sink.messages)
