"""Two-tab Gradio demo backed by the application's shared scheduler."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import math
from pathlib import Path
import time
import uuid

import gradio as gr
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from scheduler import Scheduler
from multiuser import build_multiuser_tab, MULTIUSER_CSS
from codec import read_wav

ROOT = Path(__file__).resolve().parent
DEMO_METHODS = [('Huffman · lossless', 'huffman'),
                ('Delta + Huffman · lossless', 'delta'),
                ('Uniform Quantization + Huffman · lossy', 'quantized')]
DEMO_CSS = '''
:root {color-scheme: light;}
body, .gradio-container {background:#f6f8fc!important;color:#172b42!important;}
.gradio-container {width:100%!important;max-width:1280px!important;min-width:0!important;margin:auto;font-family:Inter,system-ui,sans-serif!important;}
.gradio-container .main {min-width:0!important;}
#hero {padding:28px 32px;margin:12px 0 22px;border:1px solid #dce9e8;border-radius:20px;
background:linear-gradient(115deg,#e6f5f1,#edf3ff);}
#hero h1 {color:#123d40;font-size:32px;font-weight:750;letter-spacing:-1px;margin:6px 0 10px;}
#hero p {color:#526b78;margin:0;font-size:15px;}
.eyebrow {color:#11796c;font-size:11px;font-weight:750;letter-spacing:2px;}
.gradio-container .primary {background:#11796c!important;border-color:#11796c!important;}
.gradio-container [role="tablist"] {border-bottom:1px solid #dce5ef!important;margin-bottom:18px;}
.gradio-container [role="tab"] {font-weight:650!important;}
.gradio-container [role="tab"][aria-selected="true"] {color:#11796c!important;border-color:#11796c!important;}
.metric-grid {display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:10px 0 18px;}
.metric-card {background:white;border:1px solid #dfe7ee;border-radius:14px;padding:18px 20px;}
.metric-card small {display:block;color:#64748b;font-size:12px;margin-bottom:9px;}
.metric-card strong {color:#123d40;font-size:25px;letter-spacing:-.5px;}
@media(max-width:650px){.metric-grid {grid-template-columns:repeat(2,minmax(0,1fr));} #hero {padding:22px;} #hero h1 {font-size:26px;}}
'''


def json_safe(value):
    """Represent nonfinite metrics explicitly; JSON does not support NaN/inf."""
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [json_safe(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return 'undefined' if math.isnan(value) else '+infinity' if value > 0 else '-infinity'
    return value


def metric_cards(values=None):
    values = values or ['—'] * 4
    labels = ['Original Size', 'Compressed Size', 'Compression Ratio', 'Processing Time']
    return '<div class="metric-grid">' + ''.join(
        f'<div class="metric-card"><small>{label}</small><strong>{value}</strong></div>'
        for label, value in zip(labels, values)) + '</div>'


def compress_audio(pool, path, method):
    """Compress only; restoring is a separate action on the shared pool."""
    if not path:
        raise ValueError('Hãy upload file WAV PCM16 trước khi nén.')
    if method not in {value for _, value in DEMO_METHODS}:
        raise ValueError('Thuật toán không hợp lệ.')
    started = time.perf_counter()
    encoded = pool.wait(pool.submit(path, method=method,
                                    q=64 if method == 'quantized' else 1))
    elapsed = time.perf_counter() - started
    original_size = Path(path).stat().st_size
    compressed_size = Path(encoded['output']).stat().st_size
    cards = metric_cards([f'{original_size / 1e6:.3f} MB', f'{compressed_size / 1e6:.3f} MB',
                          f'{original_size / compressed_size:.2f}×', f'{elapsed:.3f} s'])
    return encoded['output'], cards


def restoration_quality(reference, restored):
    """Errors require an actual reference WAV; SAC alone cannot supply the truth."""
    if not reference:
        return '<p>Chưa tính sai số: thêm WAV gốc đối chiếu trước khi nhấn Giải nén.</p>'
    try:
        original, rate = read_wav(reference)
    except (ValueError, OSError):
        return '<p>Không thể đối chiếu: WAV gốc không hợp lệ. Kết quả giải nén vẫn tải được.</p>'
    recovered, recovered_rate = read_wav(restored)
    if rate != recovered_rate or original.shape != recovered.shape:
        return '<p>Không thể đối chiếu: WAV gốc phải cùng sample rate, số kênh và số mẫu với WAV giải nén.</p>'
    if not original.size:
        return '<p>Không xác định MAE: WAV không có mẫu PCM để đối chiếu.</p>'
    difference = np.abs(original.astype(np.int32) - recovered.astype(np.int32))
    total_difference = int(np.sum(difference, dtype=np.int64))
    mae = total_difference / original.size
    pcm16 = np.iinfo(np.int16)
    maximum = max(abs(int(pcm16.min)), abs(int(pcm16.max)))
    full_range = 2 * maximum
    percentage = mae / full_range * 100
    return ('<div class="metric-card"><small>NMAE (%) · Sai số tuyệt đối trung bình chuẩn hóa</small>'
            f'<strong>{percentage:.8g}%</strong>'
            f'<p>MAE = {total_difference:,} / {original.size:,} = {mae:.6g} PCM<br>'
            f'Sai số (%) = MAE / (2 × {maximum:,}) × 100 = MAE / {full_range:,} × 100</p></div>')


def restore_audio(pool, path, reference=None):
    """Restore a SAC container without needing the original WAV or method."""
    if not path:
        raise ValueError('Hãy upload file SAC hoặc nén một WAV trước khi restore.')
    started = time.perf_counter()
    decoded = pool.wait(pool.submit(path, 'decompress'))
    elapsed = time.perf_counter() - started
    quality = restoration_quality(reference, decoded['output'])
    return decoded['output'], decoded['output'], f'Restore Time: **{elapsed:.3f} s**', quality


def build_demo(server: FastAPI) -> gr.Blocks:
    with gr.Blocks(title='Scalable Audio Compression') as demo:
        gr.HTML('<div id="hero"><span class="eyebrow">CS232 · INTERACTIVE DEMO</span>'
                '<h1>Scalable Audio Compression</h1>'
                '<p>Nén âm thanh theo block. Khám phá cách nhiều user chia sẻ một Worker Pool.</p></div>')
        with gr.Tab('Audio Compression'):
            operation = gr.Radio(['Nén', 'Giải nén'], value='Nén', label='Loại thao tác')
            with gr.Group() as compression_panel:
                gr.Markdown('### Nén âm thanh · WAV → SAC')
                with gr.Row():
                    with gr.Column(min_width=280):
                        upload = gr.File(label='Upload audio · WAV PCM16', file_types=['.wav'], type='filepath', height=130)
                        method = gr.Dropdown(DEMO_METHODS, value='delta', label='Thuật toán')
                        gr.Markdown('Hai chế độ lossless giữ nguyên mẫu âm thanh. Chế độ lossy dùng Q = 64.')
                        run = gr.Button('Nén', variant='primary')
                    with gr.Column(min_width=280):
                        original = gr.Audio(label='Original Audio', type='filepath', interactive=False, buttons=[])
                        packed = gr.File(label='Download compressed · SAC', interactive=False, height=90)
                cards = gr.HTML(metric_cards())
                gr.Markdown('Chọn loại **Giải nén** để khôi phục file vừa nén. Processing Time đo riêng bước nén; CR = WAV / SAC.')
            with gr.Group(visible=False) as restore_panel:
                gr.Markdown('### Giải nén âm thanh · SAC → WAV')
                with gr.Row():
                    with gr.Column(min_width=280):
                        sac = gr.File(label='Upload SAC · hoặc dùng file vừa nén', file_types=['.sac'],
                                      type='filepath', height=130, elem_id='restore-sac')
                        reference = gr.File(label='WAV gốc đối chiếu · tùy chọn để tính sai số',
                                            file_types=['.wav'], type='filepath', height=100, elem_id='reference-audio')
                        gr.Markdown('WAV gốc được điền sẵn khi vừa nén. SAC tải lên riêng vẫn giải nén được khi không có WAV gốc.')
                        restore_button = gr.Button('Giải nén', variant='primary')
                    with gr.Column(min_width=280):
                        restored = gr.Audio(label='Restored Audio', type='filepath', interactive=False, buttons=[])
                        decoded = gr.File(label='Download restored · WAV', interactive=False, height=90)
                        restore_time = gr.Markdown()
                quality = gr.HTML('<p>Sai số được tính so với WAV gốc đối chiếu.</p>', elem_id='restore-quality')

            def preview(path):
                return path, None, metric_cards()

            def compress(path, method):
                try:
                    packed, cards = compress_audio(server.state.scheduler, path, method)
                    return packed, cards, packed, path
                except (ValueError, OSError, TimeoutError) as error:
                    raise gr.Error(str(error)) from error

            def restore(path, reference):
                try:
                    return restore_audio(server.state.scheduler, path, reference)
                except (ValueError, OSError, TimeoutError) as error:
                    raise gr.Error(str(error)) from error

            operation.change(lambda value: (gr.update(visible=value == 'Nén'),
                                             gr.update(visible=value == 'Giải nén')),
                             operation, [compression_panel, restore_panel], queue=False)
            upload.change(preview, upload, [original, packed, cards], queue=False)
            sac.change(lambda: (None, None, '', ''), outputs=[restored, decoded, restore_time, quality], queue=False)
            sac.upload(lambda: None, outputs=reference, queue=False)
            reference.change(lambda path: '<p>Nhấn Giải nén để tính sai số với WAV gốc đã chọn.</p>' if path else
                             '<p>Chưa tính sai số: cần WAV gốc đối chiếu.</p>', reference, quality, queue=False)
            run.click(compress, [upload, method], [packed, cards, sac, reference],
                      concurrency_limit=1, concurrency_id='demo_processing')
            restore_button.click(restore, [sac, reference], [restored, decoded, restore_time, quality],
                      concurrency_limit=1, concurrency_id='demo_processing')
        build_multiuser_tab(server)
        demo.load(fn=None, js='''() => {
            const url = new URL(window.location.href);
            if (url.searchParams.get('__theme') !== 'light') {
                url.searchParams.set('__theme', 'light');
                window.location.replace(url.href);
            }
        }''')
    return demo.queue()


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
        return RedirectResponse('/ui/?__theme=light' if with_ui else '/docs')

    if with_ui:
        server = gr.mount_gradio_app(server, build_demo(server), path='/ui',
                                    root_path='/ui', footer_links=[],
                                    theme=gr.themes.Soft(primary_hue='teal'), css=DEMO_CSS + MULTIUSER_CSS,
                                    allowed_paths=[str(output_dir)])
    return server


if __name__ == '__main__':
    import uvicorn
    uvicorn.run(create_app(), host='127.0.0.1', port=8000)
