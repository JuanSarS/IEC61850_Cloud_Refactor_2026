"""Local producer and batch tests without AWS, Kafka, or Docker."""
import sys
from pathlib import Path
from datetime import datetime,timezone,timedelta
import hashlib
import numpy as np
import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from producer.batching import SampleBatchBuffer,expand_message
from producer.dummy_4800 import sample_at,run_dummy_4800
from producer.comtrade_source import list_comtrades,select_comtrade,_sample_messages,_prepare_replay,run_comtrade_replay
from producer import comtrade_source

@pytest.mark.parametrize('batch_size, envelopes',[(1,4800),(10,480),(100,48),(480,10),(4800,1),(127,38)])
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

class VirtualClock:
    def __init__(self):
        self.now = 1.0

    def perf_counter(self):
        self.now += 0.00001
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_dummy_nominal_samples_0p1s(monkeypatch):
    from producer import dummy_4800
    monkeypatch.setattr(dummy_4800, 'time', VirtualClock())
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
    replay = _prepare_replay(FakeRecord(), 4800, [3, 4, 5])
    values = list(_sample_messages(replay, 'sample.cfg'))
    assert values[0]['comtrade_original_rate_hz'] == 2400
    assert values[2]['comtrade_original_offset_s'] == pytest.approx(1/2400)
    assert values[1]['replay_sample_rate_hz'] == 4800
    assert values[0]['voltages'] == pytest.approx([1., 3., 5.], rel=0.002)
    assert values[0]['currents'] == pytest.approx([7., 9., 11.], rel=0.002)
    assert len(values) == 4


def test_ref_base_comtrade_resampling_and_loop(monkeypatch):
    folder = ROOT / 'producer/comtrades'
    cfg = folder / 'REF_BASE_LOC_AG99.cfg'
    dat = cfg.with_suffix('.dat')
    digest = lambda p: hashlib.sha256(p.read_bytes()).digest()
    original = (digest(cfg), digest(dat))
    captured = {}

    def prepare_once(*args, **kwargs):
        assert not captured
        captured['record'] = args[0]
        captured['replay'] = prepare(*args, **kwargs)
        return captured['replay']

    prepare = comtrade_source._prepare_replay
    monkeypatch.setattr(comtrade_source, '_prepare_replay', prepare_once)
    monkeypatch.setattr(comtrade_source, 'time', VirtualClock())

    class LoopOutput(FakeOutput):
        batch_size = 100

        def send(self, item):
            if len(self.samples) == len(captured['replay'].channels) + 12:
                raise KeyboardInterrupt
            super().send(item)

    sink = LoopOutput()
    stats = run_comtrade_replay(sink, folder, cfg.name, 4800, loop=True)
    replay = captured['replay']
    out_count = len(replay.channels)
    assert stats['original_rate_hz'] == 10_000
    assert stats['replay_rate_hz'] == 4800
    assert replay.original_count == 20_001
    assert abs(out_count / 4800 - replay.original_count / 10_000) < 1 / 4800
    assert stats['samples_offered'] == out_count + 12
    assert sink.samples[out_count - 1]['replay_cycle'] == 0
    assert sink.samples[out_count]['replay_cycle'] == 1
    assert sink.samples[out_count]['sample_index'] == 0
    assert sink.samples[out_count]['replay_sample_index'] == out_count
    assert sink.samples[out_count]['voltages'] == sink.samples[0]['voltages']
    fmt = '%Y/%m/%d %H:%M:%S.%f'
    timestamps = [datetime.strptime(sample['timeStamp'], fmt) for sample in sink.samples]
    assert all(timedelta(microseconds=208) <= b-a <= timedelta(microseconds=209)
               for a, b in zip(timestamps, timestamps[1:]))

    def peak_near_60(samples, rate):
        # Ignore filter edges and estimate the near-nominal peak with sub-Hz FFT bins.
        samples = np.asarray(samples)[int(.05 * rate):-int(.05 * rate)]
        size = 8 * len(samples)
        bins = np.fft.rfftfreq(size, 1 / rate)
        power = abs(np.fft.rfft((samples - samples.mean()) * np.hanning(len(samples)), n=size))
        limits = (bins >= 45) & (bins <= 75)
        return bins[limits][np.argmax(power[limits])]

    original_peak = peak_near_60(captured['record'].analog[0], 10_000)
    replay_peak = peak_near_60(replay.channels[:, 0], 4800)
    assert original_peak == pytest.approx(60, abs=.25)
    assert replay_peak == pytest.approx(original_peak, abs=.1)
    assert (digest(cfg), digest(dat)) == original
