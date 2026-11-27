"""Offline tests: no AWS, Kafka, Docker or COMTRADE package required."""
import sys
from pathlib import Path
from datetime import datetime,timezone
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from producer.batching import SampleBatchBuffer,expand_message
from producer.dummy_4800 import sample_at,run_dummy_4800
from producer.comtrade_source import list_comtrades,select_comtrade,_sample_messages

@pytest.mark.parametrize('batch_size, envelopes',[(1,4800),(100,48),(4800,1),(127,38)])
def test_batch_envelope_lossless(batch_size,envelopes):
    messages=[]
    batch=SampleBatchBuffer(batch_size,lambda msg,n: messages.append((msg,n)))
    for i in range(4800):
        batch.add({'MeasurePoint':'MOCK_GE_MU_4800','sample_index':i})
    batch.flush()
    assert len(messages)==envelopes
    assert sum(x[1] for x in messages)==4800
    data=[r for m,n in messages for r in expand_message(m)]
    assert [r['sample_index'] for r in data]==list(range(4800))
    if batch_size==1: assert all('schema' not in m for m,_ in messages)

@pytest.mark.parametrize('batch_size', [0,4801,-1])
def test_reject_invalid_batch_size(batch_size):
    with pytest.raises(ValueError): SampleBatchBuffer(batch_size,lambda m,n: None)

def test_fault_is_visibly_synthetic():
    start=datetime(2026,1,1,tzinfo=timezone.utc)
    pre=sample_at(4800,'mixed',start_utc=start)
    fault=sample_at(10000,'mixed',start_utc=start)
    assert pre['is_test'] is True and pre['mock_event_active'] is False
    assert fault['mock_event_active'] is True
    assert fault['source_type']=='synthetic_dummy_4800'

class FakeOutput:
    def __init__(self):self.samples=[]
    def send(self,x):self.samples.append(x)

def test_dummy_nominal_samples_0p1s():
    fake=FakeOutput()
    stats=run_dummy_4800(fake,0.1,'harmonics')
    assert len(fake.samples)==480
    assert stats['nominal_sample_rate_hz']==4800

def test_comtrade_folder_and_selection():
    pairs=list_comtrades(str(ROOT/'producer/comtrades'))
    assert len(pairs)>=3
    cfg,dat=select_comtrade(str(ROOT/'producer/comtrades'),'resultadosHVS.cfg')
    assert cfg.name=='resultadosHVS.cfg' and dat.is_file()
    chosen=select_comtrade(str(ROOT/'producer/comtrades'),input_fn=lambda prompt:'1')
    assert chosen[0]==pairs[0][0]

class FakeRecord:
    analog=[[1.,2.],[3.,4.],[5.,6.],[7.,8.],[9.,10.],[11.,12.]]
    analog_channel_ids=['Va','Vb','Vc','Ia','Ib','Ic']
    analog_units=['V','V','V','A','A','A']
    analog_count=6
    time=[0.,1./2400.]
    sampling_rates=[(2400.0,2)]

def test_comtrade_replay_preserves_original_sampling_rate_metadata():
    values=list(_sample_messages(FakeRecord(),'sample.cfg',4800,[3,4,5]))
    assert values[0]['comtrade_original_rate_hz']==2400
    assert values[1]['comtrade_original_offset_s']==pytest.approx(1/2400)
    assert values[1]['replay_sample_rate_hz']==4800
    assert values[0]['voltages']==[1.,3.,5.]
    assert values[0]['currents']==[7.,9.,11.]
