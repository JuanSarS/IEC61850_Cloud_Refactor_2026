import unittest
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
        sink=Sink();result=run_dummy_4800(sink,duration=0.1)
        self.assertEqual(result['samples_offered'],480)
        self.assertEqual(len(sink.messages),480)

if __name__=='__main__':unittest.main()
