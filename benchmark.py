"""Reproducible real-code experiments. Synthetic signals are labeled explicitly."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import struct
import subprocess
import threading
import time
import urllib.parse
import urllib.request

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from codec import (read_wav, write_wav, quality_metrics, BLOCK_SIZES,
                   transform, read_compressed, BLOCK_HEADER)
from scheduler import Scheduler

ROOT = Path(__file__).resolve().parent
CATEGORIES = ('speech', 'music', 'environment')
SEED = 232
FSDD_REV = '26eb9aaf76e81b692f806f9140c2d2777410d7a1'
ESC_REV = '33c8ce9eb2cf0b1c2f8bcf322eb349b6be34dbb6'


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={'User-Agent': 'CS232-audio-benchmark/1.0'})
    with urllib.request.urlopen(request, timeout=45) as response:
        return response.read()


def read_aiff_pcm16(raw: bytes) -> tuple[np.ndarray, int]:
    """Read uncompressed big-endian AIFF for offline dataset preparation only."""
    if raw[:4] != b'FORM' or raw[8:12] != b'AIFF':
        raise ValueError('Expected uncompressed AIFF.')
    position, common, sound = 12, None, None
    while position + 8 <= len(raw):
        kind, length = struct.unpack_from('>4sI', raw, position)
        body = raw[position + 8:position + 8 + length]
        if kind == b'COMM':
            common = body
        elif kind == b'SSND':
            offset, _ = struct.unpack_from('>II', body)
            sound = body[8 + offset:]
        position += 8 + length + length % 2
    if common is None or sound is None:
        raise ValueError('Missing AIFF audio chunks.')
    channels, frames, depth = struct.unpack_from('>hIh', common)
    exponent, mantissa = struct.unpack_from('>HQ', common, 8)
    rate = round(math.ldexp(mantissa, (exponent & 0x7fff) - 16383 - 63))
    if depth != 16 or channels not in (1, 2) or len(sound) < frames * channels * 2:
        raise ValueError('Unsupported AIFF PCM format.')
    return np.frombuffer(sound[:frames * channels * 2], dtype='>i2').reshape(frames, channels).astype(np.int16), rate


def resample_offline(samples: np.ndarray, old_rate: int, new_rate: int = 44100) -> np.ndarray:
    """Linear interpolation for controlled preparation; never called by the codec."""
    mono = samples.astype(np.float64).mean(axis=1)
    count = max(1, round(len(mono) * new_rate / old_rate))
    converted = np.interp(np.arange(count) * old_rate / new_rate, np.arange(len(mono)), mono)
    return np.clip(np.rint(converted), -32768, 32767).astype(np.int16)[:, None]


def synthetic_audio(category: str, seconds: float, rate: int, seed: int) -> np.ndarray:
    """Analytic speech-like tones, musical chords, or noise; not real recordings."""
    rng = np.random.default_rng(seed)
    t = np.arange(round(seconds * rate)) / rate
    if category == 'speech':
        phase = 2 * np.pi * (130 * t + 3 * np.sin(2 * np.pi * 2 * t))
        signal = (np.sin(phase) + .3 * np.sin(3 * phase)) * np.maximum(0, np.sin(2 * np.pi * 3 * t))
    elif category == 'music':
        signal = sum(np.sin(2 * np.pi * f * t) for f in (220, 277.18, 329.63)) / 3
        signal *= .6 + .4 * np.sin(2 * np.pi * .5 * t)
    else:
        signal = .2 * rng.normal(size=len(t)) + .3 * np.sin(2 * np.pi * 47 * t)
    return np.clip(signal * 18000, -32768, 32767).astype(np.int16)[:, None]


def prepare_dataset(kind: str, quick: bool = False) -> pd.DataFrame:
    """Download small public subsets or generate clearly marked synthetic inputs."""
    data = ROOT / 'data'
    cache = data / 'source_cache'
    cache.mkdir(parents=True, exist_ok=True)
    if kind == 'public':
        notice = data / 'ESC-50-LICENSE.txt'
        if not notice.exists():
            notice.write_bytes(fetch(f'https://raw.githubusercontent.com/karolpiczak/ESC-50/{ESC_REV}/LICENSE'))
    manifest_path = data / f'{kind}_{"quick" if quick else "full"}_manifest.csv'
    if manifest_path.exists():
        manifest = pd.read_csv(manifest_path)
        if all((ROOT / p).exists() for p in manifest.file_path):
            return manifest
    count = 1 if quick else 10
    esc_rows = None
    if kind == 'public':
        esc_rows = pd.read_csv(io.BytesIO(fetch(f'https://raw.githubusercontent.com/karolpiczak/ESC-50/{ESC_REV}/meta/esc50.csv')))
        esc_rows = esc_rows[esc_rows.esc10].head(count)
    rows = []
    for category in CATEGORIES:
        for index in range(count):
            seconds = .3 if quick else 10 + index
            source, license_name, preparation = 'analytic synthetic signal; seed=232', 'CC0-1.0 (project-generated)', 'generated PCM16'
            digest = ''
            if kind == 'synthetic':
                samples = synthetic_audio(category, seconds, 44100, SEED + index)
            else:
                if category == 'speech':
                    source = f'https://raw.githubusercontent.com/Jakobovski/free-spoken-digit-dataset/{FSDD_REV}/recordings/{index}_jackson_0.wav'
                    license_name = 'CC BY-SA 4.0; Zohar Jackson et al., FSDD'
                elif category == 'environment':
                    source = f'https://raw.githubusercontent.com/karolpiczak/ESC-50/{ESC_REV}/audio/{esc_rows.iloc[index].filename}'
                    license_name = 'CC BY 3.0 (ESC-10 subset); Karol J. Piczak / original Freesound creators; see ESC-50 LICENSE'
                else:
                    note = ['C4', 'D4', 'E4', 'F4', 'G4', 'A4', 'B4', 'C5', 'D5', 'E5'][index]
                    source = 'https://theremin.music.uiowa.edu/' + urllib.parse.quote(f'sound files/MIS/Piano_Other/piano/Piano.ff.{note}.aiff')
                    license_name = 'Iowa MIS permission: use in any project without restrictions; Lawrence Fritts (no standard SPDX license)'
                cached = cache / (hashlib.sha256(source.encode()).hexdigest() + ('.aiff' if category == 'music' else '.wav'))
                if not cached.exists():
                    cached.write_bytes(fetch(source))
                raw = cached.read_bytes()
                digest = hashlib.sha256(raw).hexdigest()
                original, rate = read_aiff_pcm16(raw) if category == 'music' else read_wav(cached)
                samples = resample_offline(original, rate)
                target = round(seconds * 44100)
                samples = np.tile(samples, (math.ceil(target / len(samples)), 1))[:target]
                preparation = f'Offline mono average; linear {rate}->44100 Hz; repeat/crop to {seconds}s. Musical single notes, not complete songs.'
            # Stereo fixtures preserve two distinct channels through the actual codec.
            if index == count - 1 and not quick:
                samples = np.column_stack((samples[:, 0], np.roll(samples[:, 0], 17)))
                preparation += '; stereo fixture: right channel shifted 17 samples'
            file_id = f'{kind}_{"quick_" if quick else ""}{category}_{index:02d}'
            path = data / category / f'{file_id}.wav'
            path.parent.mkdir(parents=True, exist_ok=True)
            write_wav(path, samples, 44100)
            rows.append(dict(file_id=file_id, category=category, file_path=path.relative_to(ROOT).as_posix(),
                             duration_seconds=len(samples) / 44100, sample_rate_hz=44100,
                             channels=samples.shape[1], file_size_bytes=path.stat().st_size,
                             source=source, license=license_name, preparation=preparation,
                             source_sha256=digest, prepared_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                             dataset_kind=kind))
            print(f'Prepared {file_id}', flush=True)
    manifest = pd.DataFrame(rows)
    manifest.to_csv(manifest_path, index=False)
    return manifest


def machine_info() -> dict:
    """Collect hardware without adding a runtime dependency."""
    cpu, ram = platform.processor(), None
    if os.name == 'nt':
        import ctypes
        class MemoryStatus(ctypes.Structure):
            _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong)] + [
                (name, ctypes.c_ulonglong) for name in ('total_phys', 'avail_phys', 'total_page', 'avail_page', 'total_virtual', 'avail_virtual', 'avail_extended')]
        status = MemoryStatus()
        status.length = ctypes.sizeof(status)
        ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        ram = status.total_phys
        try:
            cpu = subprocess.check_output(['powershell', '-NoProfile', '-Command', '(Get-CimInstance Win32_Processor).Name'], text=True, timeout=10).strip()
        except (OSError, subprocess.SubprocessError):
            pass
    elif Path('/proc/meminfo').exists():
        ram = int(Path('/proc/meminfo').read_text().split('MemTotal:')[1].split()[0]) * 1024
        for line in Path('/proc/cpuinfo').read_text().splitlines():
            if line.startswith('model name'):
                cpu = line.split(':', 1)[1].strip()
                break
    return dict(cpu=cpu, logical_cores=os.cpu_count(), ram_bytes=ram, os=platform.platform(),
                python=platform.python_version(), numpy=np.__version__, pandas=pd.__version__,
                utc_timestamp=datetime.now(timezone.utc).isoformat(), seed=SEED)


def save_figure(figure, directory: Path, name: str):
    directory.mkdir(parents=True, exist_ok=True)
    figure.savefig(directory / f'{name}.png', dpi=220, bbox_inches='tight')
    svg = directory / f'{name}.svg'
    figure.savefig(svg, bbox_inches='tight')
    svg.write_text('\n'.join(line.rstrip() for line in svg.read_text(encoding='utf-8').splitlines()) + '\n',
                   encoding='utf-8', newline='\n')
    plt.close(figure)


def entropy(values) -> tuple[int, float]:
    if not len(values):
        return 0, 0.0
    counts = np.array(list(Counter(map(int, values)).values()), dtype=float)
    probabilities = counts / counts.sum()
    return len(counts), float(-np.sum(probabilities * np.log2(probabilities)))


def warmup(pool: Scheduler, directory: Path):
    source = directory / 'warmup.wav'
    write_wav(source, synthetic_audio('speech', max(.3, pool.workers * 1024 / 44100), 44100, SEED), 44100)
    warmed_pids = set()
    # Exercise real blocks until every process has executed work; a very short
    # first request may otherwise finish while other spawned workers import.
    for _ in range(100):
        request = pool.submit(source, block_size=1024)
        result = pool.wait(request)
        decoded = pool.wait(pool.submit(result['output'], 'decompress'))
        warmed_pids.update(e['pid'] for e in pool.snapshot()['events'] if 'pid' in e)
        Path(result['output']).unlink(missing_ok=True)
        Path(decoded['output']).unlink(missing_ok=True)
        if len(warmed_pids) >= pool.workers:
            return
    raise RuntimeError('Warm-up did not observe every worker process; no timing was recorded.')


def block_seconds(pool, request_id) -> float:
    return sum(e['end'] - e['start'] for e in pool.snapshot()['events']
               if e['request_id'] == request_id and 'start' in e and 'end' in e)


def codec_experiment(manifest, lossy: bool, repeats: int, quick: bool, out: Path):
    rows, symbol_rows = [], []
    methods = ('quantized', 'quantized_delta') if lossy else ('huffman', 'delta')
    qs = (1, 64, 1024) if quick else (1, 16, 64, 256, 1024, 4096)
    with Scheduler(1, output_dir=out / 'work') as pool:
        warmup(pool, out / 'work')
        for record in manifest.to_dict('records'):
            source = ROOT / record['file_path']
            original, rate = read_wav(source)
            for q in qs if lossy else (1,):
                reference = None
                for method in methods:
                    for repeat in range(repeats):
                        start = time.perf_counter()
                        key = pool.submit(source, method=method, q=q)
                        encoded = pool.wait(key)
                        encoding_seconds = time.perf_counter() - start
                        start = time.perf_counter()
                        decode_key = pool.submit(encoded['output'], 'decompress')
                        decoded = pool.wait(decode_key)
                        decoding_seconds = time.perf_counter() - start
                        restored, _ = read_wav(decoded['output'])
                        metrics = quality_metrics(original, restored)
                        if not lossy or q == 1:
                            if not metrics['exact_match']:
                                raise AssertionError('Lossless PCM mismatch in benchmark.')
                        if lossy:
                            if reference is None:
                                reference = restored.copy()
                            else:
                                np.testing.assert_array_equal(reference, restored)
                        rows.append(dict(file_id=record['file_id'], category=record['category'], dataset_kind=record['dataset_kind'],
                                         method=method, q=q, repeat=repeat, block_size=16384, workers=1,
                                         original_bytes=source.stat().st_size, compressed_bytes=encoded['compressed_bytes'],
                                         metadata_bytes=encoded['metadata_bytes'], compression_ratio=source.stat().st_size / encoded['compressed_bytes'],
                                         saving_pct=(1 - encoded['compressed_bytes'] / source.stat().st_size) * 100,
                                         encoding_seconds=encoding_seconds, decoding_seconds=decoding_seconds,
                                         encoding_worker_seconds=block_seconds(pool, key), decoding_worker_seconds=block_seconds(pool, decode_key),
                                         encoding_response_seconds=encoded['response_seconds'], decoding_response_seconds=decoded['response_seconds'], **metrics))
                        if lossy and repeat == 0 and record == manifest.to_dict('records')[0] and method == methods[0]:
                            write_wav(out / 'listening' / f'q{q}.wav', restored, rate)
                            from app import waveform_plot
                            waveform_plot(original, restored, rate, out / 'figures' / f'waveform_q{q}.png')
                        Path(encoded['output']).unlink(missing_ok=True)
                        Path(decoded['output']).unlink(missing_ok=True)
            if not lossy:
                for method in methods:
                    channel_symbols = []
                    for channel in range(original.shape[1]):
                        for start in range(0, len(original), 16384):
                            _, values = transform(original[start:start + 16384, channel], method, 1)
                            channel_symbols.append(values)
                    symbols = np.concatenate(channel_symbols) if channel_symbols else np.array([])
                    unique, value_entropy = entropy(symbols)
                    symbol_rows.append(dict(file_id=record['file_id'], category=record['category'], method=method,
                                            unique_symbols=unique, entropy_bits_per_symbol=value_entropy))
                if record == manifest.to_dict('records')[0]:
                    fig, axes = plt.subplots(1, 2, figsize=(10, 3.5), layout='constrained')
                    axes[0].hist(original.ravel(), bins=80)
                    axes[1].hist(symbols, bins=80)
                    for ax, title in zip(axes, ['PCM values', 'Delta values']):
                        ax.set(xlabel='Symbol value', ylabel='Count', title=title)
                    save_figure(fig, out / 'figures', 'symbol_histogram')
            print(f'{"Lossy" if lossy else "Lossless"}: {record["file_id"]}', flush=True)
    frame = pd.DataFrame(rows)
    name = 'lossy' if lossy else 'lossless'
    frame.to_csv(out / 'csv' / f'{name}.csv', index=False)
    if symbol_rows:
        pd.DataFrame(symbol_rows).to_csv(out / 'csv' / 'symbols.csv', index=False)
    return frame


def parallel_experiment(manifest, repeats, quick, out):
    rows = []
    sources = [ROOT / path for path in manifest.file_path]
    total_bytes = sum(p.stat().st_size for p in sources)
    configurations = [('parallel', p, 16384) for p in ([1, 2] if quick else [1, 2, 4, 8])]
    configurations += [('block_size', 2, b) for b in ([1024, 16384] if quick else BLOCK_SIZES)]
    all_events = []
    for group, workers, block_size in configurations:
        with Scheduler(workers, output_dir=out / 'work') as pool:
            warmup(pool, out / 'work')
            for repeat in range(repeats):
                start = time.perf_counter()
                ids = pool.submit_batch([dict(source=p, block_size=block_size) for p in sources])
                statuses = [pool.wait(key, 3600) for key in ids]
                duration = time.perf_counter() - start
                sizes = [row['compressed_bytes'] for row in statuses]
                rows.append(dict(group=group, workers=workers, block_size=block_size, repeat=repeat,
                                 dataset_kind=manifest.iloc[0].dataset_kind, input_bytes=total_bytes,
                                 execution_seconds=duration, throughput_mb_s=total_bytes / 1e6 / duration,
                                 compressed_bytes=sum(sizes), compression_ratio=total_bytes / sum(sizes),
                                 metadata_bytes=sum(s['metadata_bytes'] for s in statuses)))
                for event in pool.snapshot()['events']:
                    if event['request_id'] in ids:
                        all_events.append(dict(group=group, workers=workers, block_size=block_size, repeat=repeat, **event))
                for status in statuses:
                    Path(status['output']).unlink(missing_ok=True)
        print(f'{group}: workers={workers}, block={block_size}', flush=True)
    frame = pd.DataFrame(rows)
    parallel = frame[frame.group == 'parallel'].copy()
    baseline = parallel[parallel.workers == 1].set_index('repeat').execution_seconds
    parallel['speedup'] = parallel.apply(lambda r: baseline.loc[r['repeat']] / r.execution_seconds, axis=1)
    parallel['efficiency'] = parallel.speedup / parallel.workers
    parallel.to_csv(out / 'csv' / 'parallel.csv', index=False)
    frame[frame.group == 'block_size'].to_csv(out / 'csv' / 'block_size.csv', index=False)
    pd.DataFrame(all_events).to_csv(out / 'csv' / 'parallel_events.csv', index=False)


def scheduling_experiment(manifest, repeats, quick, out):
    """Same fixed source/arrival traces for both policies, measured on real workers."""
    workload = []
    # Offline 8 kHz controls the cost of long 120s fixtures; codec does not resample.
    for index, (group, duration) in enumerate(zip(('short', 'medium', 'long'),
                                                ((.2, .5, 1.2) if quick else (5, 20, 120)))):
        source = ROOT / manifest.iloc[index % len(manifest)].file_path
        samples, rate = read_wav(source)
        mono = resample_offline(samples, rate, 8000)
        target = round(duration * 8000)
        values = np.tile(mono, (math.ceil(target / len(mono)), 1))[:target]
        path = out / 'work' / f'scheduling_{group}.wav'
        write_wav(path, values, 8000)
        workload.append((path, group))
    counts = [1, 4] if quick else [1, 2, 4, 8, 16, 32]
    aggregate, per_request, events, traces = [], [], [], []
    workers = 2
    for count in counts:
        rng = np.random.default_rng(SEED + count)
        # Always include a long request followed by shorter requests.
        selection = [2, 0, 1] + rng.integers(0, 3, max(0, count - 3)).tolist()
        selection = selection[:count]
        for arrival_kind in ('burst', 'dynamic'):
            offsets = np.zeros(count) if arrival_kind == 'burst' else np.r_[0, np.cumsum(rng.uniform(.01, .04, count - 1))]
            for index, (item, offset) in enumerate(zip(selection, offsets)):
                traces.append(dict(concurrent_requests=count, arrival_kind=arrival_kind, ordinal=index,
                                   source=str(workload[item][0].relative_to(out)), duration_group=workload[item][1], planned_offset_seconds=offset))
            for policy in ('FCFS', 'SRPT'):
                with Scheduler(workers, policy, out / 'work') as pool:
                    warmup(pool, out / 'work')
                    for repeat in range(repeats):
                        ids = []
                        started = time.perf_counter()
                        if arrival_kind == 'burst':
                            ids = pool.submit_batch([dict(source=workload[i][0], block_size=4096) for i in selection])
                        else:
                            for i, offset in zip(selection, offsets):
                                delay = started + float(offset) - time.perf_counter()
                                if delay > 0:
                                    threading.Event().wait(delay)
                                ids.append(pool.submit(workload[i][0], block_size=4096))
                        statuses = [pool.wait(key, 3600) for key in ids]
                        makespan = max(s['completion'] for s in statuses) - min(s['arrival'] for s in statuses)
                        response = [s['response_seconds'] for s in statuses]
                        total_bytes = sum(workload[i][0].stat().st_size for i in selection)
                        common = dict(policy=policy, concurrent_requests=count, arrival_kind=arrival_kind, repeat=repeat,
                                      workers=workers, block_size=4096, dataset_kind=manifest.iloc[0].dataset_kind)
                        aggregate.append(dict(**common, average_response_seconds=np.mean(response), median_response_seconds=np.median(response),
                                              p95_response_seconds=np.percentile(response, 95), maximum_response_seconds=max(response),
                                              makespan_seconds=makespan, throughput_requests_s=count / makespan,
                                              throughput_mb_s=total_bytes / 1e6 / makespan))
                        for ordinal, (item, status) in enumerate(zip(selection, statuses)):
                            per_request.append(dict(**common, ordinal=ordinal, duration_group=workload[item][1],
                                                    actual_arrival_offset_seconds=status['arrival'] - started, **status))
                            Path(status['output']).unlink(missing_ok=True)
                        for event in pool.snapshot()['events']:
                            if event['request_id'] in ids:
                                events.append(dict(**common, **event))
                        if count == max(counts) and repeat == 0:
                            from app import timeline_plot
                            timeline_plot([e for e in pool.snapshot()['events'] if e['request_id'] in ids],
                                          out / 'figures' / f'gantt_{policy}_{arrival_kind}.png')
                print(f'Scheduling: {count}, {arrival_kind}, {policy}', flush=True)
    pd.DataFrame(aggregate).to_csv(out / 'csv' / 'scheduling.csv', index=False)
    pd.DataFrame(per_request).to_csv(out / 'csv' / 'requests.csv', index=False)
    pd.DataFrame(events).to_csv(out / 'csv' / 'scheduling_events.csv', index=False)
    pd.DataFrame(traces).to_csv(out / 'csv' / 'arrival_trace.csv', index=False)


def plot_results(out: Path):
    plt.rcParams.update({'figure.facecolor': 'white', 'axes.facecolor': 'white', 'font.size': 10,
                         'axes.spines.top': False, 'axes.spines.right': False})

    def lines(frame, x, y, group, name, xlabel, ylabel, ideal=False):
        fig, ax = plt.subplots(figsize=(7, 4), layout='constrained')
        for label, subset in frame.groupby(group):
            means = subset.groupby(x)[y].mean()
            legend = ('Measured' if ideal else f'{label} samples/block' if group == 'block_size'
                      else f'{label} workers' if group == 'workers' else str(label))
            ax.plot(means.index, means.values, 'o-', label=legend)
        if ideal:
            values = sorted(frame[x].unique())
            ax.plot(values, values, '--', color='gray', label='Ideal speedup')
        ax.set(xlabel=xlabel, ylabel=ylabel)
        if x == 'q':
            ticks = sorted(frame.q.unique())
            ax.set_xscale('log', base=2)
            ax.set_xticks(ticks, [str(q) for q in ticks])
        ax.legend()
        ax.grid(alpha=.18)
        save_figure(fig, out / 'figures', name)

    path = out / 'csv' / 'lossless.csv'
    if path.exists():
        frame = pd.read_csv(path)
        for metric, label in [('compression_ratio', 'Compression ratio (WAV/SAC)'), ('encoding_seconds', 'Encoding (s)'), ('decoding_seconds', 'Decoding (s)')]:
            fig, ax = plt.subplots(figsize=(7, 4), layout='constrained')
            frame.groupby(['category', 'method'])[metric].mean().unstack().plot.bar(ax=ax, rot=0)
            ax.set(xlabel='Category', ylabel=label)
            save_figure(fig, out / 'figures', f'lossless_{metric}')
    path = out / 'csv' / 'symbols.csv'
    if path.exists():
        frame = pd.read_csv(path)
        for metric in ('unique_symbols', 'entropy_bits_per_symbol'):
            fig, ax = plt.subplots(figsize=(7, 4), layout='constrained')
            frame.groupby(['category', 'method'])[metric].mean().unstack().plot.bar(ax=ax, rot=0)
            ax.set(xlabel='Category', ylabel=metric.replace('_', ' '))
            save_figure(fig, out / 'figures', metric)
    path = out / 'csv' / 'lossy.csv'
    if path.exists():
        frame = pd.read_csv(path).replace([np.inf, -np.inf], np.nan)
        for metric, label in [('compression_ratio', 'Compression ratio (WAV/SAC)'), ('mse', 'MSE (PCM units squared)'), ('snr_db', 'SNR (dB)')]:
            lines(frame, 'q', metric, 'method', f'lossy_{metric}', 'Quantization step Q', label)
        quality_means = frame.groupby(['method', 'q'])[['snr_db', 'compression_ratio']].mean().reset_index()
        lines(quality_means.dropna(subset=['snr_db']), 'snr_db', 'compression_ratio', 'method',
              'ratio_vs_snr', 'Mean SNR (dB)', 'Mean compression ratio (WAV/SAC)')
    path = out / 'csv' / 'parallel.csv'
    if path.exists():
        frame = pd.read_csv(path)
        for metric, label in [('execution_seconds', 'Execution (s)'), ('throughput_mb_s', 'Throughput (MB/s)'), ('speedup', 'Speedup (T1/Tp)'), ('efficiency', 'Parallel efficiency')]:
            lines(frame, 'workers', metric, 'block_size', f'parallel_{metric}', 'Worker count', label, metric == 'speedup')
    path = out / 'csv' / 'block_size.csv'
    if path.exists():
        frame = pd.read_csv(path)
        for metric, label in [('execution_seconds', 'Execution (s)'), ('throughput_mb_s', 'Throughput (MB/s)'), ('compression_ratio', 'Compression ratio (WAV/SAC)'), ('metadata_bytes', 'Metadata overhead (bytes)')]:
            lines(frame, 'block_size', metric, 'workers', f'block_size_{metric}', 'Samples per block', label)
    path = out / 'csv' / 'scheduling.csv'
    if path.exists():
        frame = pd.read_csv(path)
        for kind, subset in frame.groupby('arrival_kind'):
            for metric, label in [('average_response_seconds', 'Average response (s)'), ('p95_response_seconds', 'P95 response (s)'), ('throughput_requests_s', 'Throughput (requests/s)'), ('throughput_mb_s', 'Data throughput (MB/s)')]:
                lines(subset, 'concurrent_requests', metric, 'policy', f'scheduling_{kind}_{metric}', 'Concurrent requests', label)
        requests = pd.read_csv(out / 'csv' / 'requests.csv')
        largest = requests[requests.concurrent_requests == requests.concurrent_requests.max()]
        for kind, subset in largest.groupby('arrival_kind'):
            lines(subset, 'ordinal', 'response_seconds', 'policy', f'request_response_{kind}', 'Request ordinal', 'Response (s)')
            fig, ax = plt.subplots(figsize=(7, 4), layout='constrained')
            subset.groupby(['duration_group', 'policy']).response_seconds.mean().unstack().plot.bar(ax=ax, rot=0)
            ax.set(xlabel='Duration group', ylabel='Average response (s)')
            save_figure(fig, out / 'figures', f'response_by_duration_{kind}')


def markdown_table(frame: pd.DataFrame) -> str:
    """Small Markdown exporter avoids the optional tabulate dependency."""
    columns = list(frame.columns)
    lines = ['| ' + ' | '.join(columns) + ' |', '| ' + ' | '.join(['---'] * len(columns)) + ' |']
    for row in frame.itertuples(index=False, name=None):
        lines.append('| ' + ' | '.join(f'{x:.4f}' if isinstance(x, (float, np.floating)) else str(x) for x in row) + ' |')
    return '\n'.join(lines)


def summarize(out: Path, config: dict):
    paragraphs = ['# Measured experimental results',
                  f'Mode: **{config["mode"]}**. Dataset: **{config["dataset_kind"]}**, {config["file_count"]} files. Repetitions: {config["repeats"]}; separate warm-up excluded.',
                  'Inputs are prepared derivatives: repeated/cropped digit speech, isolated piano notes, and environmental clips for public data. Synthetic runs are analytic fixtures, not real-world recordings. See manifest for exact provenance. Results do not establish performance on natural long-form music or speech. Linear interpolation from 8 kHz speech to 44.1 kHz introduces local correlation and can favor delta coding; repeated clips and channel averaging also change symbol distributions. Native-rate and natural continuous recordings are useful follow-up controls.',
                  f'Hardware: {config["machine"]["cpu"]}; {config["machine"]["logical_cores"]} logical cores; RAM {config["machine"]["ram_bytes"]} bytes; {config["machine"]["os"]}; Python {config["machine"]["python"]}.',
                  'Times use perf_counter. Encoding/decoding seconds include preparation, dispatch, IPC and assembly. Worker seconds sum execution spans only. Response includes preparation and queueing, excluding HTTP upload/client download. Parallel warm-ups exclude process startup. MB = 1,000,000 bytes. Error bars are omitted; raw repetitions are retained for variability analysis. Measurements came from this development session, not an otherwise idle isolated host; background activity and thermal effects can affect timings.']
    for name, keys, metrics in [
        ('lossless', ['category', 'method'], ['compression_ratio', 'encoding_seconds', 'decoding_seconds', 'accuracy_pct']),
        ('lossy', ['method', 'q'], ['compression_ratio', 'mse', 'snr_db']),
        ('parallel', ['workers'], ['execution_seconds', 'throughput_mb_s', 'speedup', 'efficiency']),
        ('block_size', ['block_size'], ['compression_ratio', 'metadata_bytes', 'execution_seconds', 'throughput_mb_s']),
        ('scheduling', ['arrival_kind', 'concurrent_requests', 'policy'], ['average_response_seconds', 'p95_response_seconds', 'throughput_requests_s'])]:
        path = out / 'csv' / f'{name}.csv'
        if not path.exists():
            continue
        frame = pd.read_csv(path)
        paragraphs.extend([f'## {name.replace("_", " ").title()} (means across repetitions/files)',
                           markdown_table(frame.groupby(keys)[metrics].mean().reset_index())])
        if name == 'lossless':
            means = frame.groupby('method').compression_ratio.mean()
            paragraphs.append(f'Delta mean CR = {means["delta"]:.4f}; Huffman mean CR = {means["huffman"]:.4f}. All lossless outputs exact: {bool(frame.exact_match.all())}. Frequency table overhead can make SAC larger than WAV; CR below 1 is expansion.')
            symbols_path = out / 'csv' / 'symbols.csv'
            if symbols_path.exists():
                symbols = pd.read_csv(symbols_path)
                paragraphs.extend(['Observed symbol distributions (means per file, before Huffman):',
                                   markdown_table(symbols.groupby(['category', 'method'])[['unique_symbols', 'entropy_bits_per_symbol']].mean().reset_index())])
            frame['metadata_pct'] = 100 * frame.metadata_bytes / frame.compressed_bytes
            paragraphs.extend(['Metadata as a percentage of complete SAC size:',
                               markdown_table(frame.groupby(['category', 'method']).metadata_pct.mean().reset_index()),
                               'Compare symbol entropy with codebook cost: a lower-entropy residual stream can also reduce the number of distinct symbols and hence frequency-table bytes. Global empirical entropy is descriptive; Huffman trees are built per block, so it is not itself the measured packed file size.'])
        if name == 'lossy':
            paragraphs.append('Quantized and quantized-delta reconstructions were compared sample by sample at every Q. They match. CR depends on both transformed symbol distribution and table overhead; delta is not assumed to win.')
            paired = frame[frame.method == 'quantized'].merge(frame[frame.method == 'quantized_delta'],
                                                            on=['file_id', 'q', 'repeat'], suffixes=('_plain', '_delta'))
            wins = int((paired.compression_ratio_delta > paired.compression_ratio_plain).sum())
            ties = int((paired.compression_ratio_delta == paired.compression_ratio_plain).sum())
            paragraphs.append(f'Across {len(paired)} paired file/Q/repetition measurements, quantized-delta had higher CR in {wins}, equal CR in {ties}, and lower CR in {len(paired) - wins - ties}. These are dataset-specific observations, not a guarantee.')
        if name == 'parallel':
            means = frame.groupby('workers').execution_seconds.mean()
            paragraphs.append(f'Fastest tested count: {int(means.idxmin())} workers (mean {means.min():.4f} s). Python process overhead, IPC, serialization and serial preparation/assembly limit scaling; measured speedup may be below 1.')
        if name == 'scheduling':
            requests = pd.read_csv(out / 'csv' / 'requests.csv')
            paragraphs.extend(['Long-request response (s), averaged across counts and repetitions:',
                               markdown_table(requests[requests.duration_group == 'long'].groupby(['arrival_kind', 'policy']).response_seconds.mean().reset_index()),
                               'SRPT is a sample-count block-boundary approximation with two workers. Workloads are repeated/cropped to 5, 20 and 120 s at 8 kHz in full mode (scaled smoke durations in quick mode). Burst requests register together; dynamic arrival deadlines are paced, with actual arrivals retained. No artificial worker delay is used. Compare each policy at the same count and trace; do not interpret aggregated averages as a universal SRPT advantage.'])
    paragraphs += ['## Reproduce', 'See config.json, manifest.csv, csv/arrival_trace.csv, raw request/block events and CSV repetitions. Figures are generated from these CSVs. Full configurations differ from quick mode; results directories should remain separate.']
    (out / 'summary.md').write_text('\n\n'.join(paragraphs) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--experiment', choices=['lossless', 'lossy', 'parallel', 'scheduling', 'all'], default='all')
    parser.add_argument('--quick', action='store_true', help='Three 0.3 s files and reduced configurations; smoke test only.')
    parser.add_argument('--dataset', choices=['synthetic', 'public'], help='Default: synthetic for quick, public for full.')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--manifest', type=Path, help='Use an existing manifest with file paths relative to project root.')
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--output', type=Path, help='Default results/, results/quick/, or a separate synthetic-full/public-quick directory.')
    args = parser.parse_args()
    if args.repeats < 3:
        parser.error('Use at least 3 measured repetitions.')
    kind = args.dataset or ('synthetic' if args.quick else 'public')
    manifest = pd.read_csv(args.manifest) if args.manifest else prepare_dataset(kind, args.quick)
    if manifest.empty:
        parser.error('Benchmark manifest must contain at least one audio file.')
    if args.prepare_only:
        print(f'Prepared {len(manifest)} files. WAVs remain outside Git.')
        return
    default_output = (ROOT / 'results' / ('quick' if kind == 'synthetic' else 'public-quick') if args.quick else
                      ROOT / 'results' / 'synthetic-full' if kind == 'synthetic' else ROOT / 'results')
    out = (args.output or default_output).resolve()
    for directory in ('csv', 'figures', 'work', 'listening'):
        (out / directory).mkdir(parents=True, exist_ok=True)
    config = dict(mode='quick' if args.quick else 'full', experiment=args.experiment,
                  dataset_kind=str(manifest.iloc[0].dataset_kind), file_count=len(manifest),
                  repeats=args.repeats, machine=machine_info(),
                  manifest_sha256=hashlib.sha256(manifest.to_csv(index=False).encode()).hexdigest(),
                  warmup='Real encode/decode blocks until every worker PID has executed work')
    existing = out / 'config.json'
    if existing.exists():
        previous = json.loads(existing.read_text())
        if (previous['mode'], previous['dataset_kind']) != (config['mode'], config['dataset_kind']):
            parser.error('Output contains another mode/dataset. Select a different --output directory.')
        if previous['repeats'] != config['repeats']:
            parser.error('Output uses a different repetition count. Select a different --output directory.')
        previous_manifest = out / 'manifest.csv'
        if previous_manifest.exists():
            old_digest = hashlib.sha256(pd.read_csv(previous_manifest).to_csv(index=False).encode()).hexdigest()
            if old_digest != config['manifest_sha256']:
                parser.error('Output contains a different manifest. Select a different --output directory.')
        config['runs'] = previous.get('runs', [dict(experiment=previous['experiment'], utc_timestamp=previous['machine']['utc_timestamp'])])
    else:
        config['runs'] = []
    config['runs'].append(dict(experiment=args.experiment, utc_timestamp=config['machine']['utc_timestamp']))
    (out / 'config.json').write_text(json.dumps(config, indent=2), encoding='utf-8')
    manifest.to_csv(out / 'manifest.csv', index=False)
    for experiment in (['lossless', 'lossy', 'parallel', 'scheduling'] if args.experiment == 'all' else [args.experiment]):
        if experiment in ('lossless', 'lossy'):
            codec_experiment(manifest, experiment == 'lossy', args.repeats, args.quick, out)
        elif experiment == 'parallel':
            parallel_experiment(manifest, args.repeats, args.quick, out)
        else:
            scheduling_experiment(manifest, args.repeats, args.quick, out)
        plot_results(out)
        summarize(out, config)
    print(f'Results: {out / "summary.md"}', flush=True)


if __name__ == '__main__':
    main()
