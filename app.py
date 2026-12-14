"""FastAPI and Gradio use the same scheduler, created once at server startup."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import math
from pathlib import Path
import threading
import time
import uuid

import gradio as gr
import numpy as np
import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from codec import (METHODS, BLOCK_SIZES, QUANTIZATION_STEPS, read_wav,
                   quality_metrics)
from scheduler import Scheduler

ROOT = Path(__file__).resolve().parent
PLOT_LOCK = threading.Lock()


def json_safe(value):
    """Represent nonfinite metrics explicitly; JSON does not support NaN/inf."""
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return 'undefined' if math.isnan(value) else '+infinity' if value > 0 else '-infinity'
    return value


def waveform_plot(original, restored, rate, destination):
    from matplotlib.figure import Figure
    with PLOT_LOCK:
        figure = Figure(figsize=(10, 3.5), layout='constrained')
        axis = figure.subplots()
        step = max(1, len(original) // 8000)
        for channel in range(original.shape[1]):
            t = np.arange(0, len(original), step) / rate
            axis.plot(t, original[::step, channel], alpha=.5, label=f'Original ch {channel + 1}')
            axis.plot(t, restored[::step, channel], alpha=.65, linewidth=.7, label=f'Restored ch {channel + 1}')
        axis.set(xlabel='Time (s)', ylabel='PCM amplitude')
        axis.legend(loc='upper right')
        figure.savefig(destination, dpi=150)
    return str(destination)


def timeline_plot(events, destination):
    from matplotlib import colormaps
    from matplotlib.figure import Figure
    with PLOT_LOCK:
        figure = Figure(figsize=(10, 3.5), layout='constrained')
        axis = figure.subplots()
        events = [e for e in events if 'start' in e and 'end' in e]
        if events:
            origin = min(e['start'] for e in events)
            names = list(dict.fromkeys(e['request_id'] for e in events))
            figure.set_size_inches(11, max(3.5, len(names) * .16))
            colors = {key: colormaps['turbo'](i / max(1, len(names) - 1)) for i, key in enumerate(names)}
            labeled = set()
            for event in events:
                key = event['request_id']
                axis.broken_barh([(event['start'] - origin, event['end'] - event['start'])],
                                (event['slot'] - .35, .7), facecolors=colors[key],
                                edgecolors='white', linewidth=.15,
                                label=key[:8] if key not in labeled else None)
                labeled.add(key)
            axis.set_yticks(sorted({e['slot'] for e in events}))
            if len(events) <= 30:
                for event in events:
                    axis.text((event['start'] + event['end']) / 2 - origin, event['slot'],
                              f"{event['channel']}:{event['block_id']}", ha='center', va='center', fontsize=6)
            axis.legend(loc='upper left', bbox_to_anchor=(1, 1), fontsize=7)
        axis.set(xlabel='Execution time from first block (s)', ylabel='Worker slot', title='Measured block execution')
        figure.savefig(destination, dpi=180)
    return str(destination)


def build_demo(server: FastAPI) -> gr.Blocks:
    def scheduler():
        return server.state.scheduler

    def preview(path):
        if not path:
            return None, {}
        samples, rate = read_wav(path)
        return path, dict(frames=len(samples), sample_rate_hz=rate, channels=samples.shape[1],
                          bit_depth=16, duration_seconds=len(samples) / rate, bytes=Path(path).stat().st_size)

    def compress(path, method, q, block_size):
        if not path:
            raise gr.Error('Upload a PCM16 WAV first.')
        q = int(q) if method.startswith('quantized') else 1
        pool = scheduler()
        encoded = pool.wait(pool.submit(path, method=method, q=q, block_size=int(block_size)))
        decoded = pool.wait(pool.submit(encoded['output'], 'decompress'))
        original, rate = read_wav(path)
        restored, _ = read_wav(decoded['output'])
        original_bytes = Path(path).stat().st_size
        compressed_bytes = encoded['compressed_bytes']
        metrics = dict(original_bytes=original_bytes, compressed_bytes=compressed_bytes,
                       compression_ratio=original_bytes / compressed_bytes,
                       saving_pct=(1 - compressed_bytes / original_bytes) * 100,
                       encoding_response_seconds=encoded['response_seconds'],
                       decoding_response_seconds=decoded['response_seconds'],
                       **quality_metrics(original, restored))
        plot = waveform_plot(original, restored, rate, ROOT / 'outputs' / f'{uuid.uuid4().hex}.png')
        return encoded['output'], decoded['output'], decoded['output'], json_safe(metrics), plot

    def decompress(path):
        if not path:
            raise gr.Error('Upload a .sac file first.')
        status = scheduler().wait(scheduler().submit(path, 'decompress'))
        return status['output'], status['output'], json_safe(status)

    def system_demo(files, policy, workers, block_size, count, interval):
        if not files:
            raise gr.Error('Upload at least one WAV; different durations make scheduling easier to compare.')
        pool = scheduler()
        pool.configure(int(workers), policy)
        selected = [files[i % len(files)] for i in range(int(count))]
        ids = []
        start = time.perf_counter()
        if float(interval) == 0:
            ids = pool.submit_batch([dict(source=p, block_size=int(block_size)) for p in selected])
        while True:
            # Advance arrivals while continuing to stream queue/worker status.
            while len(ids) < len(selected) and time.perf_counter() >= start + len(ids) * float(interval):
                ids.append(pool.submit(selected[len(ids)], block_size=int(block_size)))
            state = pool.snapshot()
            rows = [row for row in state['requests'] if row['request_id'] in ids]
            origin = min(row['arrival'] for row in rows)
            columns = ['request_id', 'arrival', 'pending', 'running', 'completed', 'block_count', 'progress_pct', 'status', 'response_seconds']
            table = pd.DataFrame(rows)[columns]
            table['arrival'] = table['arrival'] - origin
            table = table.rename(columns={'arrival': 'arrival_offset_seconds'}).round(4)
            finished = len(ids) == len(selected) and all(row['status'] in ('completed', 'failed') for row in rows)
            elapsed = ((max(row['completion'] for row in rows) if finished else time.perf_counter()) - origin)
            complete = sum(row['status'] == 'completed' for row in rows)
            throughput = dict(submitted=len(ids), planned=len(selected), completed=complete,
                              elapsed_seconds=elapsed, requests_per_second=complete / elapsed if elapsed else 0)
            plot = None
            if finished:
                plot = timeline_plot([e for e in state['events'] if e['request_id'] in ids],
                                     ROOT / 'outputs' / f'{uuid.uuid4().hex}.png')
            yield table, state['worker_status'], json_safe(throughput), plot
            if finished:
                return
            threading.Event().wait(.2)

    def experimental_results():
        summary = ROOT / 'results' / 'summary.md'
        csvs = sorted((ROOT / 'results' / 'csv').glob('*.csv'))
        figures = sorted((ROOT / 'results' / 'figures').glob('*.png'))
        text = summary.read_text(encoding='utf-8') if summary.exists() else 'No measurements yet. Run `python benchmark.py --experiment all --quick`.'
        return text, [str(p) for p in csvs], [str(p) for p in figures]

    with gr.Blocks(title='Scalable Audio Compression') as demo:
        gr.Markdown('# Scalable Audio Compression\nPCM16 audio · Four Huffman methods · Shared CPU scheduling')
        with gr.Tab('Audio Compression & Decompression'):
            with gr.Row():
                with gr.Column():
                    upload = gr.File(label='Original WAV', file_types=['.wav'], type='filepath', height=140)
                    original_audio = gr.Audio(label='Original audio', type='filepath')
                    metadata = gr.JSON(label='Audio information')
                    method = gr.Dropdown(list(METHODS), value='delta', label='Compression method')
                    q = gr.Dropdown(list(QUANTIZATION_STEPS), value=64, label='Q (quantized methods only)')
                    block_size = gr.Dropdown(list(BLOCK_SIZES), value=16384, label='Samples per block')
                    encode_button = gr.Button('Compress and compare', variant='primary')
                with gr.Column():
                    packed = gr.File(label='Download compressed SAC', height=100)
                    reconstructed = gr.File(label='Download reconstructed WAV', height=100)
                    restored_audio = gr.Audio(label='Reconstructed audio', type='filepath')
                    metrics = gr.JSON(label='Size and reconstruction metrics')
            waveform = gr.Image(label='Original and reconstructed waveforms', type='filepath')
            gr.Markdown('### Decode a saved SAC independently')
            sac = gr.File(label='Compressed SAC', file_types=['.sac'], type='filepath', height=140)
            decode_button = gr.Button('Decompress')
            decoded_download = gr.File(label='Decoded WAV', height=100)
            decoded_audio = gr.Audio(label='Decoded audio', type='filepath')
            decoded_status = gr.JSON(label='Decode status')
            upload.change(preview, upload, [original_audio, metadata], concurrency_limit=None)
            encode_button.click(compress, [upload, method, q, block_size],
                                [packed, reconstructed, restored_audio, metrics, waveform], concurrency_limit=None)
            decode_button.click(decompress, sac, [decoded_download, decoded_audio, decoded_status], concurrency_limit=None)
        with gr.Tab('Scalable System Demo'):
            files = gr.File(label='Workload WAVs (mixed durations)', file_count='multiple', file_types=['.wav'])
            with gr.Row():
                policy = gr.Radio(['FCFS', 'SRPT'], value='FCFS', label='Request policy')
                workers = gr.Dropdown([1, 2, 4, 8], value=2, label='Shared workers')
                system_block = gr.Dropdown(list(BLOCK_SIZES), value=16384, label='Block size')
                count = gr.Slider(1, 32, value=4, step=1, label='Requests (cycle uploaded files)')
                interval = gr.Number(value=0, minimum=0, maximum=60, label='Arrival interval (s), 0 = burst')
            launch = gr.Button('Run workload', variant='primary')
            requests = gr.Dataframe(label='Live request queue and progress', interactive=False)
            worker_status = gr.JSON(label='Live worker pool')
            throughput = gr.JSON(label='Measured throughput')
            gantt = gr.Image(label='Execution timeline', type='filepath')
            launch.click(system_demo, [files, policy, workers, system_block, count, interval],
                         [requests, worker_status, throughput, gantt], concurrency_limit=None)
        with gr.Tab('Experimental Results'):
            refresh = gr.Button('Load measured results')
            summary = gr.Markdown('Run `python benchmark.py --experiment all --quick`, then load results.')
            csv_files = gr.File(label='Download CSV measurements', file_count='multiple')
            gallery = gr.Gallery(label='Measured figures', columns=2)
            refresh.click(experimental_results, outputs=[summary, csv_files, gallery], concurrency_limit=None)
    return demo.queue(default_concurrency_limit=32)


def create_app(with_ui: bool = True, workers: int = 2, output_dir: str | Path | None = None) -> FastAPI:
    output_dir = Path(output_dir or ROOT / 'outputs').resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(server):
        server.state.scheduler = Scheduler(workers, output_dir=output_dir)
        try:
            yield
        finally:
            await asyncio.to_thread(server.state.scheduler.close)

    server = FastAPI(title='Scalable Audio Compression', lifespan=lifespan)

    async def save_upload(upload: UploadFile, extension: str) -> Path:
        path = output_dir / f'upload_{uuid.uuid4().hex}{extension}'
        # Chunked copying avoids a second full input copy in the web server.
        with path.open('wb') as destination:
            while chunk := await upload.read(1024 * 1024):
                destination.write(chunk)
        return path

    async def submit_upload(upload, operation, method='delta', q=1, block_size=16384):
        path = await save_upload(upload, '.wav' if operation == 'compress' else '.sac')
        try:
            key = await run_in_threadpool(server.state.scheduler.submit, path, operation, method, q, block_size)
        except (ValueError, OSError) as error:
            path.unlink(missing_ok=True)
            raise HTTPException(400, str(error)) from error
        return {'request_id': key}

    @server.post('/api/compress', status_code=202)
    async def compress(file: UploadFile = File(...), method: str = Form('delta'),
                       q: int = Form(1), block_size: int = Form(16384)):
        return await submit_upload(file, 'compress', method, q, block_size)

    @server.post('/api/decompress', status_code=202)
    async def decompress(file: UploadFile = File(...)):
        return await submit_upload(file, 'decompress')

    @server.get('/api/requests/{request_id}')
    def request_status(request_id: str):
        try:
            return json_safe(server.state.scheduler.status(request_id))
        except KeyError as error:
            raise HTTPException(404, 'Unknown request ID.') from error

    @server.get('/api/requests/{request_id}/result')
    def download(request_id: str):
        status = request_status(request_id)
        if status['status'] != 'completed':
            raise HTTPException(409, 'Request has not completed successfully.')
        return FileResponse(status['output'], filename=Path(status['output']).name)

    @server.get('/api/system')
    def system_status():
        return json_safe(server.state.scheduler.snapshot())

    @server.get('/', include_in_schema=False)
    def index():
        return RedirectResponse('/ui/' if with_ui else '/docs')

    if with_ui:
        server = gr.mount_gradio_app(server, build_demo(server), path='/ui',
                                    theme=gr.themes.Soft(primary_hue='teal'),
                                    allowed_paths=[str(output_dir), str(ROOT / 'results')])
    return server


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(create_app(), host='127.0.0.1', port=8000)
