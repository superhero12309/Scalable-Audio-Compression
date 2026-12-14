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
REQUEST_LABELS = {'request_id': 'Yêu cầu', 'source': 'File WAV gốc',
                  'arrival_offset_seconds': 'Đến (giây)', 'pending': 'Block chờ',
                  'running': 'Block chạy', 'completed': 'Block xong', 'block_count': 'Tổng block',
                  'progress_pct': 'Tiến độ (%)', 'status': 'Trạng thái',
                  'response_seconds': 'Phản hồi (giây)', 'duration_seconds': 'Thời lượng WAV (giây)',
                  'duration_group': 'Nhóm thời lượng'}

DEMO_CSS = """
.gradio-container {max-width: 1280px !important; margin: auto;}
#hero {padding: 26px; border-radius: 20px; background: linear-gradient(120deg,#123148,#115e59); color: white; margin-bottom:18px;}
#hero h1, #hero p {color:white;}
.guide {padding:16px 20px; background:#ecfdf5; border-left:4px solid #0d9488; border-radius:12px; color:#134e4a;}
"""


def dataset_overview():
    path = ROOT / 'data/musan/manifest.csv'
    if not path.exists():
        return 'Chưa chuẩn bị dữ liệu. Chạy `python dataset.py`.', pd.DataFrame(), []
    frame = pd.read_csv(path)
    from dataset import GROUPS
    table = frame.groupby(['duration_group', 'category']).size().unstack(fill_value=0).reindex(GROUPS, fill_value=0)
    table['Tổng'] = table.sum(axis=1)
    table['Mục tiêu'] = 50
    report = ROOT / 'data/musan/report.md'
    text = report.read_text(encoding='utf-8') if report.exists() else f'Đã xác minh {len(frame)} WAV gốc.'
    return text, table.reset_index().rename(columns={'duration_group': 'Nhóm thời lượng'}), [str(path), str(report)]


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
            axis.plot(t, original[::step, channel], alpha=.5, label=f'Gốc, kênh {channel + 1}')
            axis.plot(t, restored[::step, channel], alpha=.65, linewidth=.7, label=f'Khôi phục, kênh {channel + 1}')
        axis.set(xlabel='Thời gian (giây)', ylabel='Biên độ PCM')
        axis.legend(loc='upper right')
        figure.savefig(destination, dpi=150)
    return str(destination)


def timeline_plot(events, destination, origin=None, compact=False):
    from matplotlib import colormaps
    from matplotlib.figure import Figure
    with PLOT_LOCK:
        figure = Figure(figsize=(10, 3.5), layout='constrained')
        axis = figure.subplots()
        events = [e for e in events if 'start' in e and 'end' in e]
        if events:
            origin = min(e['start'] for e in events) if origin is None else origin
            names = list(dict.fromkeys(e['request_id'] for e in sorted(events, key=lambda e: e.get('request_order', 0))))
            labels = {e['request_id']: e.get('request_label', e['request_id'][:8]) for e in events}
            figure.set_size_inches(7 if compact else 11, max(3.5, len(names) * .16))
            colors = {key: colormaps['turbo'](i / max(1, len(names) - 1)) for i, key in enumerate(names)}
            colors.update({e['request_id']: e['user_color'] for e in events if 'user_color' in e})
            labeled = set()
            for event in events:
                key = event['request_id']
                axis.broken_barh([(event['start'] - origin, event['end'] - event['start'])],
                                (event['slot'] - .35, .7), facecolors=colors[key],
                                edgecolors='white', linewidth=0 if compact else .15,
                                label=labels[key] if key not in labeled else None)
                labeled.add(key)
            slots = sorted({e['slot'] for e in events})
            axis.set_yticks(slots, [f'Worker {slot + 1}' for slot in slots])
            if len(events) <= 30:
                for event in events:
                    axis.text((event['start'] + event['end']) / 2 - origin, event['slot'],
                              f"{event['channel']}:{event['block_id']}", ha='center', va='center', fontsize=6)
            axis.legend(loc='upper left', bbox_to_anchor=(1, 1), fontsize=9 if compact else 7)
        axis.set(xlabel='Thời gian (giây)', ylabel='CPU worker', title='Thời gian thực thi block thực tế')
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
        headline = (f'### Kết quả nén\n'
                    f'**{original_bytes / 1e6:.3f} MB → {compressed_bytes / 1e6:.3f} MB** · '
                    f'CR **{metrics["compression_ratio"]:.2f}×** · Tiết kiệm **{metrics["saving_pct"]:.1f}%**\n\n'
                    f'Mẫu PCM khớp **{metrics["accuracy_pct"]:.2f}%** · '
                    f'Nén **{encoded["response_seconds"]:.3f} giây** · Giải nén **{decoded["response_seconds"]:.3f} giây**\n\n'
                    'Nghe hai bản và xem dạng sóng để đánh giá chất lượng. Tiết kiệm âm nghĩa là SAC lớn hơn WAV.')
        return encoded['output'], decoded['output'], decoded['output'], json_safe(metrics), plot, headline

    def decompress(path):
        if not path:
            raise gr.Error('Upload a .sac file first.')
        status = scheduler().wait(scheduler().submit(path, 'decompress'))
        return status['output'], status['output'], json_safe(status)

    def system_demo(files, policy, workers, block_size, count, interval):
        if not files:
            raise gr.Error('Nạp workload MUSAN hoặc tải lên ít nhất một WAV.')
        pool = scheduler()
        pool.configure(int(workers), policy)
        selected = [files[i % len(files)] for i in range(int(count))]
        from dataset import wav_info, duration_group
        details = [wav_info(str(path)) for path in selected]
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
            columns = ['request_id', 'source', 'arrival', 'pending', 'running', 'completed', 'block_count', 'progress_pct', 'status', 'response_seconds']
            table = pd.DataFrame(rows)[columns]
            table['source'] = table['source'].map(lambda p: Path(p).name)
            table['duration_seconds'] = [details[ids.index(key)]['duration_seconds'] for key in table.request_id]
            table['duration_group'] = table.duration_seconds.map(duration_group)
            table['arrival'] = table['arrival'] - origin
            table = table.rename(columns={'arrival': 'arrival_offset_seconds'}).round(4)
            finished = len(ids) == len(selected) and all(row['status'] in ('completed', 'failed') for row in rows)
            elapsed = ((max(row['completion'] for row in rows) if finished else time.perf_counter()) - origin)
            complete = sum(row['status'] == 'completed' for row in rows)
            throughput = dict(submitted=len(ids), planned=len(selected), completed=complete,
                              elapsed_seconds=elapsed, requests_per_second=complete / elapsed if elapsed else 0)
            plot = None
            if finished:
                plot = timeline_plot([dict(e, request_order=ids.index(e['request_id']),
                                          request_label=f"R{ids.index(e['request_id']) + 1}: {Path(selected[ids.index(e['request_id'])]).name}")
                                      for e in state['events'] if e['request_id'] in ids],
                                     ROOT / 'outputs' / f'{uuid.uuid4().hex}.png')
            table['request_id'] = table.request_id.map(lambda key: f'R{ids.index(key) + 1}')
            yield table.rename(columns=REQUEST_LABELS), state['worker_status'], json_safe(throughput), plot
            if finished:
                return
            threading.Event().wait(.2)

    def experimental_results():
        summary = ROOT / 'results/musan/summary.md'
        csvs = sorted((ROOT / 'results/musan/csv').glob('*.csv'))
        figures = sorted((ROOT / 'results/musan/figures').glob('*.png'))
        text = summary.read_text(encoding='utf-8') if summary.exists() else 'Chưa có kết quả MUSAN. Chạy `python benchmark.py --experiment all`. Kết quả chế độ quick nằm riêng trong results/quick.'
        return text, [str(p) for p in csvs], [str(p) for p in figures]

    def load_workload():
        from benchmark import scheduling_workload
        path = ROOT / 'data/musan/manifest.csv'
        if not path.exists():
            raise gr.Error('Chạy python dataset.py trước khi nạp workload.')
        frame = pd.read_csv(path)
        workload = scheduling_workload(frame)
        longs = [p for p, group in workload if group == 'very_long']
        shorts = [p for p, group in workload if group == 'very_short']
        return [str(longs[0]), str(shorts[0]), str(longs[min(1, len(longs)-1)]), str(shorts[min(1, len(shorts)-1)])]

    def compare_demo(files, workers, block, count, interval):
        if not files:
            raise gr.Error('Nạp workload MUSAN hoặc tải WAV trước khi so sánh.')
        summaries = []
        plots = []
        for policy in ('FCFS', 'SRPT'):
            yield f'**Chuẩn bị {policy}** · Khởi động và warm-up CPU trước khi đo.', pd.DataFrame(), None, pd.DataFrame(summaries), plots.copy()
            from benchmark import warmup
            pool = scheduler()
            pool.configure(int(workers), policy)
            warmup(pool, ROOT / 'outputs')
            final = None
            for state in system_demo(files, policy, workers, block, count, interval):
                final = state
                yield f'**Đang chạy {policy}** · Cùng file, thứ tự yêu cầu, số worker và lịch đến.', state[0], state[3], pd.DataFrame(summaries), plots.copy()
            table, _, throughput, plot = final
            if not (table['Trạng thái'] == 'completed').all():
                raise gr.Error('Có yêu cầu thất bại; không so sánh kết quả chưa hoàn tất.')
            response = table['Phản hồi (giây)'].astype(float)
            summaries.append({'Chính sách': policy, 'Phản hồi TB (s)': response.mean(),
                              'P95 (s)': response.quantile(.95), 'Tổng thời gian (s)': throughput['elapsed_seconds'],
                              'Yêu cầu/giây': throughput['requests_per_second']})
            plots.append((plot, policy))
            yield f'**Đã hoàn tất {policy}** · Mỗi hàng trong bảng là một yêu cầu thực.', table, plot, pd.DataFrame(summaries).round(4), plots.copy()
        yield '**Đã so sánh xong.** Đối chiếu phản hồi trung bình và P95; SRPT có thể khiến yêu cầu dài chờ lâu hơn.', final[0], final[3], pd.DataFrame(summaries).round(4), plots.copy()

    with gr.Blocks(title='Phòng thí nghiệm nén âm thanh') as demo:
        gr.Markdown('# Phòng thí nghiệm nén âm thanh\nTừ WAV gốc → các block độc lập → hàng đợi → CPU → kết quả đo thực tế', elem_id='hero')
        gr.Markdown('**1. Khám phá dữ liệu** → **2. Nghe và nén một file** → **3. Quan sát FCFS / SRPT** → **4. Đọc kết quả**')
        with gr.Tab('1 · Dataset MUSAN'):
            gr.Markdown('### Dữ liệu thực, giữ nguyên bản ghi\nSpeech · Music · Noise. Không ghép clip, cắt ngắn hoặc thay đổi tần số lấy mẫu.', elem_classes=['guide'])
            dataset_refresh = gr.Button('Xem dữ liệu đã chuẩn bị', variant='primary')
            dataset_report = gr.Markdown('Chạy `python dataset.py` để tải từng WAV; sau đó bấm xem dữ liệu.')
            dataset_table = gr.Dataframe(label='Phân bố theo thời lượng và loại âm thanh', interactive=False)
            dataset_files = gr.File(label='Manifest và báo cáo thiếu dữ liệu', file_count='multiple')
            dataset_refresh.click(dataset_overview, outputs=[dataset_report, dataset_table, dataset_files])
        with gr.Tab('2 · Nén và nghe thử'):
            gr.Markdown('### WAV → Nén SAC → Giải nén WAV\nChọn **delta** để kiểm tra khôi phục chính xác. Chọn **quantized** và tăng Q để quan sát dung lượng đổi lấy chất lượng.', elem_classes=['guide'])
            with gr.Row():
                with gr.Column():
                    upload = gr.File(label='WAV gốc', file_types=['.wav'], type='filepath', height=140)
                    original_audio = gr.Audio(label='Nghe bản gốc', type='filepath')
                    metadata = gr.JSON(label='Thông số WAV đã xác minh')
                    method = gr.Dropdown(list(METHODS), value='delta', label='Phương pháp nén')
                    q = gr.Dropdown(list(QUANTIZATION_STEPS), value=64, label='Bước lượng tử Q · chỉ dùng với quantized')
                    block_size = gr.Dropdown(list(BLOCK_SIZES), value=16384, label='Số mẫu mỗi block')
                    encode_button = gr.Button('Nén và so sánh', variant='primary')
                with gr.Column():
                    packed = gr.File(label='Tải file SAC đã nén', height=100)
                    reconstructed = gr.File(label='Tải WAV khôi phục', height=100)
                    restored_audio = gr.Audio(label='Nghe bản khôi phục', type='filepath')
                    compression_summary = gr.Markdown('Kết quả dung lượng và độ chính xác sẽ xuất hiện sau khi nén.')
                    with gr.Accordion('Chi tiết chỉ số kỹ thuật', open=False):
                        metrics = gr.JSON(label='Dung lượng và độ chính xác khôi phục')
            waveform = gr.Image(label='Dạng sóng gốc và khôi phục', type='filepath')
            gr.Markdown('### Giải nén file SAC đã lưu')
            sac = gr.File(label='File SAC', file_types=['.sac'], type='filepath', height=140)
            decode_button = gr.Button('Giải nén')
            decoded_download = gr.File(label='WAV giải nén', height=100)
            decoded_audio = gr.Audio(label='Nghe bản giải nén', type='filepath')
            decoded_status = gr.JSON(label='Trạng thái giải nén')
            upload.change(preview, upload, [original_audio, metadata], concurrency_limit=None)
            encode_button.click(compress, [upload, method, q, block_size],
                                [packed, reconstructed, restored_audio, metrics, waveform, compression_summary], concurrency_limit=None)
            decode_button.click(decompress, sac, [decoded_download, decoded_audio, decoded_status], concurrency_limit=None)
        with gr.Tab('3 · Hàng đợi & CPU'):
            gr.Markdown('### Vì sao yêu cầu ngắn phải chờ?\n**FCFS** ưu tiên yêu cầu đến trước. **SRPT** ưu tiên yêu cầu còn ít mẫu chưa hoàn tất nhất tại ranh giới block. Dùng file 1–10 giây cùng file 5–15 phút để quan sát.', elem_classes=['guide'])
            load = gr.Button('Nạp workload MUSAN: file rất dài đến trước, file rất ngắn theo sau')
            files = gr.File(label='Workload WAV gốc · thứ tự ở đây cũng là thứ tự gửi', file_count='multiple', file_types=['.wav'])
            load.click(load_workload, outputs=files)
            with gr.Row():
                workers = gr.Dropdown([1, 2, 4, 8], value=2, label='Số CPU worker')
                system_block = gr.Dropdown(list(BLOCK_SIZES), value=16384, label='Số mẫu trong mỗi block')
                count = gr.Slider(2, 32, value=4, step=1, label='Số yêu cầu · lặp danh sách khi cần')
                interval = gr.Number(value=0, minimum=0, maximum=60, label='Khoảng cách yêu cầu (giây) · 0 = gửi đồng thời')
            compare = gr.Button('So sánh FCFS và SRPT trên cùng workload', variant='primary')
            comparison_status = gr.Markdown('Hai lượt dùng cùng file gốc, thứ tự và lịch đến dự kiến; thời gian xử lý được đo thực tế.')
            comparison = gr.Dataframe(value=pd.DataFrame(columns=['Chính sách', 'Phản hồi TB (s)', 'P95 (s)', 'Tổng thời gian (s)', 'Yêu cầu/giây']), label='So sánh · thời gian phản hồi thấp hơn thường tốt hơn', interactive=False)
            requests = gr.Dataframe(value=pd.DataFrame(columns=list(REQUEST_LABELS.values())), label='Hàng đợi trực tiếp · tên file, block chờ/chạy/xong và tiến độ', interactive=False)
            gantt = gr.Image(label='Dòng thời gian thực · mỗi màu là một yêu cầu, mỗi hàng là một worker', type='filepath')
            comparison_gallery = gr.Gallery(label='Đối chiếu timeline FCFS và SRPT · cùng màu cho cùng yêu cầu', columns=2)
            compare.click(compare_demo, [files, workers, system_block, count, interval],
                          [comparison_status, requests, gantt, comparison, comparison_gallery], concurrency_limit=1)
            with gr.Accordion('Chạy riêng một chính sách và xem trạng thái worker', open=False):
                policy = gr.Radio(['FCFS', 'SRPT'], value='FCFS', label='Chính sách hàng đợi')
                launch = gr.Button('Chạy workload')
                worker_status = gr.JSON(label='Trạng thái worker')
                throughput = gr.JSON(label='Thông lượng và số yêu cầu hoàn tất')
                launch.click(system_demo, [files, policy, workers, system_block, count, interval],
                             [requests, worker_status, throughput, gantt], concurrency_limit=1)
        from multiuser import build_multiuser_tab
        build_multiuser_tab(server)
        with gr.Tab('4 · Kết quả thí nghiệm'):
            refresh = gr.Button('Nạp kết quả đã đo')
            summary = gr.Markdown('Chạy `python benchmark.py --experiment all`, sau đó nạp kết quả.')
            csv_files = gr.File(label='Tải bảng số liệu CSV', file_count='multiple')
            gallery = gr.Gallery(label='Biểu đồ từ số liệu thực', columns=2)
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
                                    theme=gr.themes.Soft(primary_hue='teal'), css=DEMO_CSS,
                                    allowed_paths=[str(output_dir), str(ROOT / 'results'), str(ROOT / 'data/musan')])
    return server


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(create_app(), host='127.0.0.1', port=8000)
