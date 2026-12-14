"""Một tab minh họa nhiều user; dùng chung Scheduler của FastAPI."""
from colorsys import hsv_to_rgb
from html import escape
from pathlib import Path
import threading
import time
import uuid

import gradio as gr
import numpy as np
import pandas as pd

from codec import METHODS, BLOCK_SIZES, QUANTIZATION_STEPS
from dataset import wav_info

ROOT = Path(__file__).resolve().parent
METRICS = ['Scheduler', 'Tổng thời gian (s)', 'Thông lượng (MB/s)', 'Latency TB (s)', 'P95 latency (s)']
STYLE = '''<style>
.mu-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.mu-panel{padding:16px;border:1px solid #94a3b844;border-radius:12px;min-width:0;max-height:440px;overflow:auto}
.mu-panel h3{font-size:16px;margin:0 0 12px}.mu-item{padding:8px;margin:6px 0;border-radius:8px;background:#64748b0d;overflow-wrap:anywhere}
.mu-badge{display:inline-block;color:white!important;border-radius:6px;padding:2px 7px;font-weight:600;font-size:12px}
.mu-file{font-size:12px;opacity:.8;margin-top:5px}.mu-bar{height:7px;background:#94a3b833;border-radius:5px;margin:7px 0;overflow:hidden}
@media(max-width:900px){.mu-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:500px){.mu-grid{grid-template-columns:1fr}}
</style>'''


def user_color(index):
    rgb = hsv_to_rgb((index * .61803398875) % 1, .7, .66)
    return '#' + ''.join(f'{round(c * 255):02x}' for c in rgb)


def dataset_choices():
    manifest = ROOT / 'data/musan/manifest.csv'
    if not manifest.exists():
        return [], []
    frame = pd.read_csv(manifest).sort_values('duration_seconds', ascending=False)
    frame = frame[frame.file_path.map(lambda p: (ROOT / p).is_file())]
    choices = [(f'{r.duration_seconds:.1f}s · {r.category} · {r.file_name}', r.file_path)
               for r in frame.itertuples()]
    long = frame[frame.duration_group == 'very_long']
    short = frame[frame.duration_group == 'very_short']
    preset = []
    if not long.empty and not short.empty:
        # One naturally long recording, then three naturally short recordings.
        preset = [long.iloc[-1].file_path] + short.tail(3).file_path.tolist()
    return choices, preset


def make_workload(uploads, dataset_files, users):
    if not 1 <= int(users) <= 32:
        raise ValueError('Chọn từ 1 đến 32 user.')
    available = {value for _, value in dataset_choices()[0]}
    if any(path not in available for path in (dataset_files or [])):
        raise ValueError('File dataset không có sẵn trên máy. Chạy python dataset.py.')
    paths = [Path(p) for p in (uploads or [])] + [ROOT / p for p in (dataset_files or [])]
    if not paths:
        raise ValueError('Upload WAV hoặc chọn file MUSAN trước khi chạy.')
    for path in paths:
        info = wav_info(str(path))
        if info['bit_depth'] != 16 or info['channels'] not in (1, 2):
            raise ValueError(f'{path.name}: cần WAV PCM16 mono/stereo.')
    return [paths[i % len(paths)] for i in range(int(users))]


def live_dashboard(state, ids, paths):
    owners = {key: i for i, key in enumerate(ids)}
    def badge(key):
        if key not in owners:
            return '<span class="mu-badge" style="background:#64748b">Yêu cầu khác</span>'
        i = owners[key]
        return f'<span class="mu-badge" style="background:{user_color(i)}">User {i + 1}</span>'
    def item(content):
        return f'<div class="mu-item">{content}</div>'
    queue = ''.join(item(f'{badge(b["request_id"])} · Kênh {b["channel"] + 1} / Block {b["block_id"] + 1}')
                    for b in state['task_queue']) or 'Không có block chờ.'
    queue += f'<p class="mu-file">Hiển thị {len(state["task_queue"])}/{state["pending_blocks"]} block chờ, theo ưu tiên hiện tại.</p>'
    workers = ''.join(item(f'<b>Worker {w["slot"] + 1}</b><br>' +
                          (f'{badge(w["request_id"])} · Block #{w["block"] + 1}' if w['request_id'] else 'Đang rảnh'))
                      for w in state['worker_status'])
    progress, completed = '', ''
    for row in state['requests']:
        key = row['request_id']
        name = escape(paths[owners[key]].name)
        status = {'queued': 'Đang chờ', 'running': 'Đang xử lý', 'completed': 'Hoàn tất', 'failed': 'Lỗi'}[row['status']]
        progress += item(f'{badge(key)} <span class="mu-file">{status}</span>'
                         f'<div class="mu-file">{name}</div>'
                         f'<div class="mu-bar"><div style="width:{row["progress_pct"]:.2f}%;height:100%;background:{user_color(owners[key])}"></div></div>'
                         f'{row["completed"]}/{row["block_count"]} block · {row["progress_pct"]:.0f}%')
        if row['status'] == 'completed':
            completed += item(f'{badge(key)} · {row["response_seconds"]:.3f}s<div class="mu-file">{name}</div>'
                              f'<a href="/api/requests/{key}/result" download="User_{owners[key] + 1}.sac">Tải SAC của user này</a>')
        elif row['status'] == 'failed':
            completed += item(f'{badge(key)} · Lỗi: {escape(row["error"] or "Không rõ lỗi")}')
    panels = [('1 · Hàng đợi', queue), ('2 · Worker đang xử lý', workers),
              ('3 · Tiến độ từng user', progress), ('4 · Hoàn tất', completed or 'Chưa có file hoàn tất.')]
    return STYLE + '<div class="mu-grid">' + ''.join(
        f'<section class="mu-panel"><h3>{title}</h3>{body}</section>' for title, body in panels) + '</div>'


def request_metrics(rows, started, paths):
    if any(row['status'] != 'completed' for row in rows):
        raise ValueError('Có request thất bại; không đưa lượt này vào bảng so sánh.')
    elapsed = max(row['completion'] for row in rows) - started
    latencies = [row['response_seconds'] for row in rows]
    return dict(zip(METRICS[1:], [elapsed, sum(p.stat().st_size for p in paths) / 1e6 / elapsed,
                                         float(np.mean(latencies)), float(np.percentile(latencies, 95))]))


def run_multiuser(pool, uploads, dataset_files, users, workers, block_size, method, q, policy, compare=False):
    """Stream real snapshots; one atomic burst and one request per user per policy."""
    from app import timeline_plot
    from benchmark import warmup
    paths = make_workload(uploads, dataset_files, users)
    q = int(q) if method.startswith('quantized') else 1
    specifications = [dict(source=path, method=method, q=q, block_size=int(block_size)) for path in paths]
    metrics, timelines, downloads = [], {}, []
    for current in ('FCFS', 'SRPT') if compare else (policy,):
        yield f'**{current}: chuẩn bị CPU** · Mỗi user gửi một file; file được lặp theo thứ tự nếu số user lớn hơn số file.', '', pd.DataFrame(metrics, columns=METRICS), timelines.get('FCFS'), timelines.get('SRPT'), downloads.copy()
        pool.configure(int(workers), current)
        # Warm up the actual shared pool; process startup is outside measurements.
        warmup(pool, pool.output_dir)
        started = time.perf_counter()
        ids = pool.submit_batch(specifications)
        while True:
            state = pool.snapshot(ids, include_queue=True)
            rows = state['requests']
            finished = all(row['status'] in ('completed', 'failed') for row in rows)
            downloads = list(dict.fromkeys(downloads + [r['output'] for r in rows if r['status'] == 'completed']))
            dashboard = live_dashboard(state, ids, paths)
            yield f'**{current}** · {sum(r["status"] == "completed" for r in rows)}/{len(ids)} user đã có file SAC.', dashboard, pd.DataFrame(metrics, columns=METRICS), timelines.get('FCFS'), timelines.get('SRPT'), downloads.copy()
            if finished:
                break
            threading.Event().wait(.2)  # Refresh UI; never delay worker processing.
        measured = request_metrics(rows, started, paths)
        metrics.append({'Scheduler': current, **measured})
        for event in state['events']:
            index = ids.index(event['request_id'])
            event.update(request_order=index, request_label=f'User {index + 1}', user_color=user_color(index))
        plot = pool.output_dir / f'multiuser_{current}_{uuid.uuid4().hex}.png'
        timelines[current] = timeline_plot(state['events'], plot, origin=started, compact=True)
        yield f'**Đã hoàn tất {current}.** Thời gian và tiến độ lấy từ worker thật.', dashboard, pd.DataFrame(metrics, columns=METRICS).round(4), timelines.get('FCFS'), timelines.get('SRPT'), downloads.copy()


def build_multiuser_tab(server):
    choices, preset = dataset_choices()
    with gr.Tab('Multi-user Demo'):
        gr.Markdown('### Nhiều user → Một hàng đợi → Một pool CPU\nMỗi user một màu, gửi một file độc lập. Chọn file dài cùng file ngắn để thấy rõ FCFS và SRPT.', elem_classes=['guide'])
        with gr.Row():
            uploads = gr.File(label='Upload WAV · có thể chọn nhiều file', file_count='multiple', file_types=['.wav'], type='filepath')
            dataset = gr.Dropdown(choices, value=preset, multiselect=True, label='Hoặc chọn MUSAN có sẵn · mặc định dài trước, ngắn sau')
        with gr.Row():
            users = gr.Slider(1, 32, value=4, step=1, label='Số user đồng thời')
            workers = gr.Dropdown([1, 2, 4, 8], value=2, label='CPU worker')
            block = gr.Dropdown(list(BLOCK_SIZES), value=16384, label='Block size · mẫu/kênh')
            method = gr.Dropdown(list(METHODS), value='delta', label='Thuật toán nén')
            policy = gr.Radio(['FCFS', 'SRPT'], value='FCFS', label='Scheduler')
        with gr.Accordion('Lượng tử hóa · chỉ áp dụng cho quantized', open=False):
            q = gr.Dropdown(list(QUANTIZATION_STEPS), value=64, label='Bước lượng tử Q')
        with gr.Row():
            start = gr.Button('Start · Chạy demo', variant='primary')
            compare = gr.Button('Compare FCFS vs SRPT')
        status = gr.Markdown('Chọn đầu vào rồi nhấn Start hoặc Compare. Nếu chọn cả upload và dataset, dùng upload trước. Mỗi user nhận một file theo thứ tự; lặp danh sách khi cần.')
        dashboard = gr.HTML()
        comparison = gr.Markdown('### Số liệu đo thực tế\nChưa có lượt đo. MB = 1.000.000 byte.')
        with gr.Row():
            fcfs = gr.Image(label='Worker Timeline · FCFS', type='filepath')
            srpt = gr.Image(label='Worker Timeline · SRPT', type='filepath')
        files = gr.File(label='Tất cả file SAC đã hoàn tất · tải riêng theo user ở ô Hoàn tất', file_count='multiple')
        gr.Markdown('**Cách đọc:** ô màu là user; block chờ được hiển thị tối đa 24 ô. SRPT đổi ưu tiên tại ranh giới block, không ngắt block đang chạy. Compare chạy hai lượt riêng trên cùng workload và cấu hình; không mặc định SRPT luôn nhanh hơn.')
        def display_run(compare, *args):
            from benchmark import markdown_table
            try:
                for status, html, frame, fcfs, srpt, files in run_multiuser(server.state.scheduler, *args, compare=compare):
                    table = '### Số liệu đo thực tế · MB = 1.000.000 byte\n\n' + markdown_table(frame)
                    yield status, html, table, fcfs, srpt, files
            except (ValueError, OSError) as error:
                raise gr.Error(str(error)) from error
        def start_run(*args):
            yield from display_run(False, *args)
        def compare_run(*args):
            yield from display_run(True, *args)
        inputs = [uploads, dataset, users, workers, block, method, q, policy]
        outputs = [status, dashboard, comparison, fcfs, srpt, files]
        for button, callback in ((start, start_run), (compare, compare_run)):
            button.click(callback, inputs, outputs, concurrency_limit=1, concurrency_id='multiuser_demo')
