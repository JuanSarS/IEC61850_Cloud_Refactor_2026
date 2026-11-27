"""
COMTRADE Data Source Module
Interactive COMTRADE replay producer that reads .cfg/.dat and publishes
per-sample messages consistent with CSV schema.
"""
from __future__ import annotations
import os
import time
import uuid
from typing import Dict, List, Tuple
from datetime import datetime, timezone, timedelta
import tempfile
import re
from dataclasses import dataclass
from fractions import Fraction

import logging
from pathlib import Path
from zoneinfo import ZoneInfo


def _sanitize_cfg_timestamps(cfg_path: str, logger) -> str:
    """Create a sanitized copy of the .cfg, replacing ONLY the two timestamp
    lines with a safe default to avoid parsing errors like 'month must be in 1..12'.
    Preserves data format (ASCII/BINARY) and tmul lines. Returns a temp file path.
    """
    with open(cfg_path, 'r', encoding='utf-8', errors='ignore') as f:
        lines = f.readlines()

    # COMTRADE 1991/1999: two timestamp lines appear before the 'ASCII'/'BINARY' line and tmul.
    # We'll detect lines that look like timestamps and replace them, leaving other lines intact.
    ts_re = re.compile(r"^\s*\d{2}/\d{2}/\d{4},\d{2}:\d{2}:\d{2}\.\d+\s*$")
    safe = "01/01/2000,00:00:00.000000\n"
    replaced = 0
    new_lines: List[str] = []
    for ln in lines:
        if replaced < 2 and ts_re.match(ln or ""):
            new_lines.append(safe)
            replaced += 1
        else:
            new_lines.append(ln)

    if replaced == 0:
        logger.warning("No timestamp lines matched for sanitization; cfg kept unchanged.")
    elif replaced == 1:
        logger.warning("Only one timestamp line replaced; cfg may still be non-standard.")
    else:
        logger.warning("Replaced two timestamp lines with safe defaults (01/01/2000).")

    with tempfile.NamedTemporaryFile(
        mode='w', encoding='utf-8', prefix='comtrade_sanitized_', suffix='.cfg', delete=False,
    ) as tmp:
        tmp.writelines(new_lines)
        tmp_path = tmp.name
    logger.warning(f"Sanitized COMTRADE cfg written to: {tmp_path}")
    return tmp_path


def _load_comtrade(cfg_path: str, dat_path: str, logger):
    try:
        from comtrade import Comtrade  # type: ignore
    except Exception as e:
        raise ImportError("Python package 'comtrade' is required. Install it in your venv: pip install comtrade") from e

    rec = Comtrade()
    try:
        rec.load(cfg_path, dat_path)
        return rec
    except Exception as e:
        logger.error(f"Failed to load COMTRADE due to: {e}. Attempting to sanitize cfg timestamps...")
        sanitized = _sanitize_cfg_timestamps(cfg_path, logger)
        try:
            rec = Comtrade()
            rec.load(sanitized, dat_path)
            return rec
        except Exception as e2:
            # Do NOT fallback to manual ASCII parsing to avoid losing scaling.
            raise RuntimeError(
                "COMTRADE load failed even after timestamp sanitization. "
                "Please verify the CFG complies with IEEE C37.111 and try again."
            ) from e2
        finally:
            Path(sanitized).unlink()


def _map_channels(rec) -> Tuple[List[int], List[int]]:
    """Heuristically map first three voltage and first three current channels by unit/name.
    Returns (voltage_indices, current_indices) as channel indices in rec.analog arrays.
    """
    ids = list(getattr(rec, 'analog_channel_ids', []))
    units = list(getattr(rec, 'analog_units', []))
    if not units:
        units = [channel.uu for channel in getattr(getattr(rec, 'cfg', None), 'analog_channels', [])]
    n = getattr(rec, 'analog_count', len(ids))

    v_idx: List[int] = []
    i_idx: List[int] = []

    for idx in range(n):
        name = ids[idx].lower() if idx < len(ids) else ''
        unit = units[idx].lower() if idx < len(units) else ''
        if ('kv' in unit) or (unit == 'v') or ('volt' in unit) or ('v_' in name) or ('vph' in name) or ('v_phase' in name):
            if len(v_idx) < 3:
                v_idx.append(idx)
        elif (unit == 'a') or ('amp' in unit) or ('i_' in name) or ('iph' in name) or ('i_phase' in name):
            if len(i_idx) < 3:
                i_idx.append(idx)

    # Fallback: take first three as voltages, next three as currents
    if len(v_idx) < 3:
        v_idx = list(range(min(3, n)))
    if len(i_idx) < 3 and n >= 6:
        i_idx = list(range(3, min(6, n)))

    return v_idx, i_idx


def _pick_current_group(rec, logger) -> Tuple[List[int] | None, str | None]:
    """Detect current channel groups by name like '-HVS2A'/'-HCS2B', prompt user to pick one.
    Returns (indices_for_A_B_C, group_name) or (None, None) if not detected.
    """
    ids = list(getattr(rec, 'analog_channel_ids', []))
    n = getattr(rec, 'analog_count', len(ids))

    # Build groups purely by name pattern, independent of units
    # Pattern looks for a dash and a group token ending with A/B/C, e.g. "-HVS2A", "-HCS2B"
    groups: Dict[str, Dict[str, int]] = {}
    for idx in range(n):
        name_raw = ids[idx] if idx < len(ids) else f"CH{idx}"
        name = ''.join(str(name_raw).split())  # remove spaces
        m = re.search(r"-([A-Za-z0-9_]+?)([ABC])$", name, re.IGNORECASE)
        if not m:
            continue
        grp = m.group(1).upper()
        ph = m.group(2).upper()
        if ph not in ('A', 'B', 'C'):
            continue
        groups.setdefault(grp, {})[ph] = idx

    # Prepare options with complete or partial ABC sets
    options: List[Tuple[str, List[int]]] = []
    for grp, phase_map in groups.items():
        # Build ordered by A,B,C if present
        ordered = []
        for ph in ('A', 'B', 'C'):
            if ph in phase_map:
                ordered.append(phase_map[ph])
        if ordered:
            options.append((grp, ordered))

    if len(options) < 1:
        return None, None

    logger.info("Detected current groups:")
    for i, (grp, idxs) in enumerate(options):
        names = [ids[k] if k < len(ids) else f"ch{k}" for k in idxs]
        logger.info(f"  [{i}] {grp}: {names}")

    # Prompt selection
    default_idx = 0
    try:
        choice = input(f"Select current group [0..{len(options)-1}] (default {default_idx}): ").strip()
        sel = default_idx if choice == '' else int(choice)
        if sel < 0 or sel >= len(options):
            sel = default_idx
    except Exception:
        sel = default_idx

    grp_name, idxs = options[sel]
    return idxs, grp_name




def list_comtrades(base_dir: str):
    """List all .cfg/.dat pairs; ignore incomplete pairs."""
    base = Path(base_dir)
    if not base.is_dir():
        raise FileNotFoundError(f'COMTRADE folder not found: {base}')
    result = []
    for cfg in sorted(base.iterdir(), key=lambda x: x.name.casefold()):
        if cfg.suffix.lower() != '.cfg':
            continue
        dat = next((p for p in base.iterdir() if p.stem.lower() == cfg.stem.lower() and p.suffix.lower() == '.dat'), None)
        if dat:
            result.append((cfg, dat))
    if not result:
        raise FileNotFoundError(f'No valid COMTRADE .cfg/.dat pairs in {base}')
    return result


def select_comtrade(base_dir: str, filename: str | None = None, *, input_fn=input):
    pairs = list_comtrades(base_dir)
    print('\nCOMTRADE recordings available:')
    for idx, (cfg, dat) in enumerate(pairs, 1):
        print(f'  [{idx}] {cfg.name}  ({dat.stat().st_size} bytes)')
    if filename:
        name = Path(filename).name.casefold()
        found = next(((a,b) for a,b in pairs if a.name.casefold() == name or a.stem.casefold() == name), None)
        if not found:
            raise ValueError(f'COMTRADE selection not found: {filename}')
        print(f'[COMTRADE] Selected {found[0].name}')
        return found
    while True:
        choice = input_fn(f'Select COMTRADE [1-{len(pairs)}]: ').strip()
        try:
            pos = int(choice) - 1
        except ValueError:
            print('Choose the number shown in the list.'); continue
        if 0 <= pos < len(pairs):
            return pairs[pos]
        print('Invalid number.')


@dataclass(frozen=True)
class ReplayRecord:
    channels: object
    original_rate_hz: float
    replay_rate_hz: float
    original_count: int
    original_start_s: float


def _prepare_replay(record, send_rate_hz: float, selected_currents=None) -> ReplayRecord:
    import numpy as np
    from scipy.signal import resample_poly

    if not 1 <= send_rate_hz <= 100_000:
        raise ValueError('invalid COMTRADE replay rate')
    rates = getattr(getattr(record, 'cfg', None), 'sample_rates', None)
    if rates is None:
        rates = getattr(record, 'sampling_rates', None)
    if rates is None or len(rates) != 1 or not rates[0][0] > 0:
        raise ValueError('COMTRADE replay requires one positive sampling rate declared in the CFG')
    original_rate = float(rates[0][0])

    voltage, current = _map_channels(record)
    if selected_currents is not None:
        current = selected_currents
    if len(voltage) != 3 or len(current) != 3:
        raise ValueError('COMTRADE requires three voltage and three current channels')
    channels = np.array([record.analog[i] for i in (*voltage, *current)], dtype=float).T
    count = len(channels)
    if count < 2 or count != int(rates[0][1]) or not np.isfinite(channels).all():
        raise ValueError('COMTRADE sample count or analog data is invalid')
    times = np.asarray(record.time, dtype=float)
    if len(times) != count or not np.isfinite(times).all() or np.any(np.diff(times) <= 0):
        raise ValueError('COMTRADE timestamps must be finite and strictly increasing')
    if np.max(np.abs(times - times[0] - np.arange(count) / original_rate)) > 0.25 / original_rate:
        raise ValueError('COMTRADE timestamps contradict the declared uniform sampling rate')

    ratio = (Fraction(str(send_rate_hz)) / Fraction(str(original_rate))).limit_denominator(1000)
    effective_rate = original_rate * ratio.numerator / ratio.denominator
    if abs(effective_rate - send_rate_hz) / send_rate_hz > 1e-6:
        raise ValueError('COMTRADE rate ratio cannot be represented accurately for replay')
    if ratio != 1:
        channels = resample_poly(channels, ratio.numerator, ratio.denominator, axis=0, padtype='line')
    return ReplayRecord(channels, original_rate, effective_rate, count, float(times[0]))


def _sample_messages(replay: ReplayRecord, cfg_name: str, *, start_local=None, sample_offset=0):
    """Render one cycle from the prepared array on the continuous replay clock."""
    if start_local is None:
        start_local = datetime.now(ZoneInfo('America/Bogota'))
    rate = replay.replay_rate_hz
    measure = f'COMTRADE_{Path(cfg_name).stem}'
    for idx, row in enumerate(replay.channels):
        sample_dt = start_local + timedelta(seconds=(sample_offset + idx) / rate)
        yield {
            'timeStamp': sample_dt.strftime('%Y/%m/%d %H:%M:%S.%f'),
            'message_id': str(uuid.uuid4()),
            'MeasurePoint': measure,
            'voltages': row[:3].tolist(),
            'currents': row[3:].tolist(),
            'source_type': 'comtrade_replay', 'is_test': True,
            'comtrade_file': cfg_name, 'sample_index': idx,
            'replay_sample_rate_hz': rate,
            'comtrade_original_rate_hz': replay.original_rate_hz,
            'comtrade_original_offset_s': replay.original_start_s + idx / rate,
            'timestamp_origin': 'replay_synthetic_clock_not_gnss_ptp',
        }


def run_comtrade_replay(output, folder, filename=None, send_rate_hz=4800.0, *, loop=False):
    if output is None:
        raise SystemExit('--comtrade requires Kafka. Run scripts/status.ps1 to generate config/producer.env')
    logger = logging.getLogger('comtrade_source')
    logger.setLevel(logging.INFO)
    if not logger.handlers:
        logger.addHandler(logging.StreamHandler())
    cfg, dat = select_comtrade(folder, filename)
    rec = _load_comtrade(str(cfg), str(dat), logger)
    _, i_idx = _map_channels(rec)
    if not filename:  # Only ask for channel grouping when interactive
        candidate, group = _pick_current_group(rec, logger)
        if candidate and len(candidate) == 3:
            i_idx = candidate
            print(f'[COMTRADE] Currents: {group} -> {i_idx}')
    replay = _prepare_replay(rec, send_rate_hz, i_idx)
    del rec
    rate = replay.replay_rate_hz
    start_local = datetime.now(ZoneInfo('America/Bogota'))
    start = time.perf_counter()
    n = 0
    cycle = 0

    print(f'[COMTRADE LOCAL] {cfg.name}')
    print(f'Original rate: {replay.original_rate_hz:g} Hz; replay rate: {rate:g} Hz')
    print(f'Batch size: {output.batch_size}')
    print(f'Continuous replay: {loop}')

    try:
        while True:
            for item in _sample_messages(
                replay, cfg.name,
                start_local=start_local, sample_offset=n
            ):
                due = start + n / rate
                delay = due - time.perf_counter()

                if delay > 0.002:
                    time.sleep(delay - 0.001)

                item['replay_cycle'] = cycle
                item['replay_sample_index'] = n

                item['producerSentTime'] = datetime.now(timezone.utc).strftime('%Y/%m/%d %H:%M:%S.%f')
                output.send(item)
                n += 1

            cycle += 1

            if not loop:
                break

            print(f'[COMTRADE] Cycle {cycle} completed. Total samples: {n}')

    except KeyboardInterrupt:
        print('\nCOMTRADE replay stopped by user.')

    elapsed = max(time.perf_counter()-start, 1e-9)
    print(f'[COMTRADE LOCAL] offered {n} samples in {elapsed:.3f}s ({n/elapsed:.1f} samples/s)')
    return {'samples_offered': n, 'elapsed_s': elapsed, 'replay_rate_hz': rate,
            'original_rate_hz': replay.original_rate_hz}
