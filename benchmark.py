"""Thí nghiệm tái lập trên WAV MUSAN gốc, đo thực thi CPU thật."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import threading
import time
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

from codec import read_wav, write_wav, quality_metrics, BLOCK_SIZES, transform
from scheduler import Scheduler
from dataset import prepare_dataset

ROOT = Path(__file__).resolve().parent
SEED = 232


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


def scheduling_workload(manifest):
    short = manifest[manifest.duration_group == 'very_short'].sort_values('file_id')
    long = manifest[manifest.duration_group == 'very_long'].sort_values('file_id')
    if short.empty or long.empty:
        raise ValueError('Workload cần cả very_short và very_long; xem data/musan/report.md.')
    # Original paths only. Start long, then short to expose head-of-line waiting.
    rows = [long.iloc[0], short.iloc[0]]
    remaining = manifest[~manifest.file_id.isin([r.file_id for r in rows])].sort_values('file_id')
    rows.extend(row for _, row in remaining.iterrows())
    return [(ROOT / row.file_path, row.duration_group) for row in rows]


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
    labels = {'Category': 'Loại âm thanh', 'Compression ratio (WAV/SAC)': 'Tỷ lệ nén (WAV/SAC)',
              'Encoding (s)': 'Thời gian nén (giây)', 'Decoding (s)': 'Thời gian giải nén (giây)',
              'Quantization step Q': 'Bước lượng tử Q', 'Mean SNR (dB)': 'SNR trung bình (dB)',
              'Mean compression ratio (WAV/SAC)': 'Tỷ lệ nén trung bình (WAV/SAC)',
              'Execution (s)': 'Thời gian thực thi (giây)', 'Throughput (MB/s)': 'Thông lượng (MB/s)',
              'Speedup (T1/Tp)': 'Tăng tốc (T1/Tp)', 'Parallel efficiency': 'Hiệu suất song song',
              'Worker count': 'Số worker', 'Samples per block': 'Số mẫu mỗi block',
              'Metadata overhead (bytes)': 'Dung lượng metadata (byte)',
              'Average response (s)': 'Phản hồi trung bình (giây)', 'P95 response (s)': 'Phản hồi P95 (giây)',
              'Throughput (requests/s)': 'Thông lượng (yêu cầu/giây)', 'Data throughput (MB/s)': 'Thông lượng (MB/s)',
              'Concurrent requests': 'Số yêu cầu', 'Request ordinal': 'Thứ tự yêu cầu',
              'Response (s)': 'Thời gian phản hồi (giây)', 'Duration group': 'Nhóm thời lượng',
              'MSE (PCM units squared)': 'MSE (đơn vị PCM bình phương)',
              'unique symbols': 'Số symbol khác nhau', 'entropy bits per symbol': 'Entropy (bit/symbol)',
              'Symbol value': 'Giá trị symbol', 'Count': 'Số lượng', 'PCM values': 'Giá trị PCM', 'Delta values': 'Giá trị delta'}
    for axis in figure.axes:
        axis.set(xlabel=labels.get(axis.get_xlabel(), axis.get_xlabel()),
                 ylabel=labels.get(axis.get_ylabel(), axis.get_ylabel()),
                 title=labels.get(axis.get_title(), axis.get_title()))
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
        warmed_pids.update(e['pid'] for e in pool.snapshot([request])['events'] if 'pid' in e)
        Path(result['output']).unlink(missing_ok=True)
        Path(decoded['output']).unlink(missing_ok=True)
        if len(warmed_pids) >= pool.workers:
            return
    raise RuntimeError('Warm-up did not observe every worker process; no timing was recorded.')


def block_seconds(pool, request_id) -> float:
    return sum(e['end'] - e['start'] for e in pool.snapshot()['events']
               if e['request_id'] == request_id and 'start' in e and 'end' in e)


def codec_experiment(manifest, lossy: bool, repeats: int, quick: bool, out: Path):
    if quick:
        manifest = manifest.sort_values('duration_seconds').groupby('category', sort=True).head(1).reset_index(drop=True)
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
                            fig, ax = plt.subplots(figsize=(10, 3.5), layout='constrained')
                            step = max(1, len(original) // 8000)
                            times = np.arange(0, len(original), step) / rate
                            for channel in range(original.shape[1]):
                                ax.plot(times, original[::step, channel], alpha=.5, label=f'Original {channel + 1}')
                                ax.plot(times, restored[::step, channel], alpha=.65, linewidth=.7,
                                        label=f'Restored {channel + 1}')
                            ax.set(xlabel='Time (s)', ylabel='PCM amplitude')
                            ax.legend(loc='upper right')
                            save_figure(fig, out / 'figures', f'waveform_q{q}')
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
    eligible = manifest[manifest.duration_seconds > 300]
    if quick:
        eligible = eligible.sort_values('duration_seconds').head(1)
    if eligible.empty:
        raise ValueError('Thí nghiệm song song cần file gốc dài hơn 5 phút.')
    sources = [ROOT / path for path in eligible.file_path]
    eligible.to_csv(out / 'parallel_manifest.csv', index=False)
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
    workload = scheduling_workload(manifest)
    counts = [2, 4] if quick else [2, 4, 8, 16, 32]
    aggregate, per_request, events, traces = [], [], [], []
    workers = 2
    for count in counts:
        rng = np.random.default_rng(SEED + count)
        # Always include a long request followed by shorter requests.
        selection = [0, 1] + rng.integers(0, len(workload), max(0, count - 2)).tolist()
        selection = selection[:count]
        for arrival_kind in ('burst', 'dynamic'):
            offsets = np.zeros(count) if arrival_kind == 'burst' else np.r_[0, np.cumsum(rng.uniform(.01, .04, count - 1))]
            for index, (item, offset) in enumerate(zip(selection, offsets)):
                traces.append(dict(concurrent_requests=count, arrival_kind=arrival_kind, ordinal=index,
                                   source=str(workload[item][0].relative_to(ROOT)), duration_group=workload[item][1], planned_offset_seconds=offset))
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
                            from multiuser import timeline_plot, user_color
                            measured_events = pool.snapshot(ids)['events']
                            for event in measured_events:
                                index = ids.index(event['request_id'])
                                event.update(request_order=index, user_color=user_color(index))
                            timeline_plot(measured_events, out / 'figures' / f'gantt_{policy}_{arrival_kind}.png',
                                          min(s['arrival'] for s in statuses), workers, makespan)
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
    paragraphs = ['# Kết quả thí nghiệm đã đo',
                  f'Chế độ: **{config["mode"]}**. Dataset: **{config["dataset_kind"]}**, manifest {config["file_count"]} file. Số lượt đo: {config["repeats"]}; loại thời gian warm-up. Chế độ quick chỉ đo một phần manifest; xem file_id trong CSV.',
                  'Dữ liệu MUSAN giữ nguyên WAV, mẫu PCM, thời lượng và tần số lấy mẫu. Nguồn và mã SHA256 nằm trong manifest. Các nhóm thiếu được ghi trong data/musan/report.md.',
                  f'Phần cứng: {config["machine"]["cpu"]}; {config["machine"]["logical_cores"]} nhân logic; RAM {config["machine"]["ram_bytes"]} byte; {config["machine"]["os"]}; Python {config["machine"]["python"]}.',
                  'Đo bằng perf_counter. Mã hóa/giải mã gồm chuẩn bị, điều phối, IPC và ghép kết quả. Worker seconds chỉ cộng thời gian chạy block. Response gồm chờ hàng đợi, không gồm truyền HTTP. Warm-up loại chi phí khởi tạo tiến trình. MB = 1.000.000 byte. Lưu từng lượt đo để phân tích biến động; tải nền và nhiệt độ có thể ảnh hưởng kết quả.']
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
        titles = dict(lossless='Nén không mất mát', lossy='Nén có mất mát', parallel='Xử lý song song', block_size='Kích thước block', scheduling='Lập lịch yêu cầu')
        paragraphs.extend([f'## {titles[name]} — trung bình các lượt đo và file',
                           markdown_table(frame.groupby(keys)[metrics].mean().reset_index())])
        if name == 'lossless':
            means = frame.groupby('method').compression_ratio.mean()
            paragraphs.append(f'CR trung bình delta = {means["delta"]:.4f}; Huffman = {means["huffman"]:.4f}. Mọi đầu ra lossless chính xác: {bool(frame.exact_match.all())}. Metadata có thể khiến SAC lớn hơn WAV; CR < 1 nghĩa là tăng dung lượng.')
            symbols_path = out / 'csv' / 'symbols.csv'
            if symbols_path.exists():
                symbols = pd.read_csv(symbols_path)
                paragraphs.extend(['Phân bố symbol quan sát được (trung bình từng file, trước Huffman):',
                                   markdown_table(symbols.groupby(['category', 'method'])[['unique_symbols', 'entropy_bits_per_symbol']].mean().reset_index())])
            frame['metadata_pct'] = 100 * frame.metadata_bytes / frame.compressed_bytes
            paragraphs.extend(['Tỷ lệ metadata trong toàn bộ SAC (%):',
                               markdown_table(frame.groupby(['category', 'method']).metadata_pct.mean().reset_index()),
                               'Đối chiếu entropy với chi phí codebook: ít symbol khác nhau có thể giảm bảng tần suất. Entropy toàn file chỉ mang tính mô tả; cây Huffman được dựng riêng từng block.'])
        if name == 'lossy':
            paragraphs.append('Đã đối chiếu từng mẫu khôi phục của quantized và quantized-delta tại cùng Q: khớp nhau. CR phụ thuộc phân bố symbol và metadata; không mặc định delta tốt hơn.')
            paired = frame[frame.method == 'quantized'].merge(frame[frame.method == 'quantized_delta'],
                                                            on=['file_id', 'q', 'repeat'], suffixes=('_plain', '_delta'))
            wins = int((paired.compression_ratio_delta > paired.compression_ratio_plain).sum())
            ties = int((paired.compression_ratio_delta == paired.compression_ratio_plain).sum())
            paragraphs.append(f'Trong {len(paired)} cặp file/Q/lượt đo, quantized-delta có CR cao hơn ở {wins}, bằng ở {ties}, thấp hơn ở {len(paired) - wins - ties} cặp. Kết luận chỉ áp dụng dữ liệu đã đo.')
        if name == 'parallel':
            means = frame.groupby('workers').execution_seconds.mean()
            paragraphs.append(f'Cấu hình nhanh nhất đã thử: {int(means.idxmin())} worker, trung bình {means.min():.4f} giây. Chi phí tiến trình, IPC và phần tuần tự giới hạn mở rộng; speedup có thể dưới 1.')
        if name == 'scheduling':
            requests = pd.read_csv(out / 'csv' / 'requests.csv')
            paragraphs.extend(['Phản hồi yêu cầu rất dài (giây), trung bình các cấu hình/lượt đo:',
                               markdown_table(requests[requests.duration_group == 'very_long'].groupby(['arrival_kind', 'policy']).response_seconds.mean().reset_index()),
                               'SRPT ưu tiên số mẫu chưa hoàn tất tại ranh giới block. Hai chính sách dùng cùng file gốc và lịch đến dự kiến; không cắt, ghép hoặc đổi tần số lấy mẫu. Lịch đến thực tế được ghi lại.'])
    paragraphs += ['## Tái lập', 'Xem config.json, manifest.csv, csv/arrival_trace.csv, sự kiện và CSV từng lượt. Biểu đồ sinh từ CSV. Lưu riêng kết quả full và quick.']
    (out / 'summary.md').write_text('\n\n'.join(paragraphs) + '\n', encoding='utf-8')


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--experiment', choices=['lossless', 'lossy', 'parallel', 'scheduling', 'all'], default='all')
    parser.add_argument('--quick', action='store_true', help='Ít cấu hình và file hơn; vẫn giữ nguyên thời lượng WAV.')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--manifest', type=Path, help='Manifest có đường dẫn WAV tính từ gốc dự án.')
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--output', type=Path, help='Mặc định: results/musan hoặc results/quick.')
    args = parser.parse_args()
    if args.repeats < 3:
        parser.error('Use at least 3 measured repetitions.')
    manifest = pd.read_csv(args.manifest) if args.manifest else prepare_dataset()
    if manifest.empty:
        parser.error('Benchmark manifest must contain at least one audio file.')
    if args.prepare_only:
        print(f'Prepared {len(manifest)} files. WAVs remain outside Git.')
        return
    default_output = ROOT / 'results' / ('quick' if args.quick else 'musan')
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
