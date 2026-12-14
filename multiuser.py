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

from dataset import wav_info

ROOT = Path(__file__).resolve().parent
PLOT_LOCK = threading.Lock()
METRICS = ['Scheduler', 'Throughput (requests/s)', 'Average Request Latency (s)', 'Total Execution Time (s)']
MULTIUSER_CSS = '''
.mu-grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}
.mu-panel{padding:16px;background:white;border:1px solid #dfe7ee;border-radius:14px;min-width:0;max-height:440px;overflow:auto;color:#172b42}
.mu-panel h3{font-size:16px;margin:0 0 12px}.mu-item{padding:8px;margin:6px 0;border-radius:8px;background:#64748b0d;overflow-wrap:anywhere}
.mu-badge{display:inline-block;color:white!important;border-radius:6px;padding:2px 7px;font-weight:600;font-size:12px}
.comparison-wrap{overflow-x:auto;background:white;border:1px solid #dfe7ee;border-radius:14px}
.comparison-table{width:100%;border-collapse:collapse;font-size:14px;color:#172b42}
.comparison-table th,.comparison-table td{padding:16px;text-align:left;white-space:nowrap;border:0;border-bottom:1px solid #eef2f6}
.comparison-table th{background:#edf6f3;font-size:12px;color:#42635d}
.mu-file{font-size:12px;opacity:.8;margin-top:5px}.mu-bar{height:7px;background:#94a3b833;border-radius:5px;margin:7px 0;overflow:hidden}
@media(max-width:900px){.mu-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media(max-width:500px){.mu-grid{grid-template-columns:1fr}}
'''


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
    elif not frame.empty:
        preset = list(dict.fromkeys([frame.iloc[0].file_path] + frame.tail(3).file_path.tolist()))
    return choices, preset


def make_workload(dataset_files, users):
    if not 1 <= int(users) <= 32:
        raise ValueError('Chọn từ 1 đến 32 user.')
    available = {value for _, value in dataset_choices()[0]}
    if any(path not in available for path in (dataset_files or [])):
        raise ValueError('File dataset không có sẵn trên máy. Chạy python dataset.py.')
    paths = [ROOT / p for p in (dataset_files or [])]
    if not paths:
        raise ValueError('Hãy chọn file MUSAN trước khi chạy.')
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
        name = escape(Path(paths[owners[key]]).name)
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
    return '<div class="mu-grid">' + ''.join(
        f'<section class="mu-panel"><h3>{title}</h3>{body}</section>' for title, body in panels) + '</div>'


def request_metrics(rows, started):
    if any(row['status'] != 'completed' for row in rows):
        raise ValueError('Có request thất bại; không đưa lượt này vào bảng so sánh.')
    elapsed = max(row['completion'] for row in rows) - started
    latencies = [row['response_seconds'] for row in rows]
    return dict(zip(METRICS[1:], [len(rows) / elapsed, float(np.mean(latencies)), elapsed]))


def timeline_plot(events, destination, origin, workers, duration):
    """One rectangle per measured block; both policies use the same time scale."""
    from matplotlib.figure import Figure
    from matplotlib.patches import Patch
    with PLOT_LOCK:
        figure = Figure(figsize=(7, 3.2), layout='constrained', facecolor='white')
        axis = figure.subplots()
        for event in events:
            axis.broken_barh([(event['start'] - origin, event['end'] - event['start'])],
                             (event['slot'] - .32, .64), facecolors=event['user_color'])
        owners = {e['request_order']: e['user_color'] for e in events}
        axis.legend(handles=[Patch(color=color, label=f'User {i + 1}') for i, color in sorted(owners.items())],
                    loc='upper center', bbox_to_anchor=(.5, 1.25), ncol=min(4, len(owners)), fontsize=8)
        axis.set(yticks=list(range(workers)), yticklabels=[f'Worker {i + 1}' for i in range(workers)],
                 xlabel='Time (s)', xlim=(0, max(duration, .001)), ylim=(-.7, workers - .3))
        axis.spines[['top', 'right']].set_visible(False)
        axis.grid(axis='x', alpha=.12)
        figure.savefig(destination, dpi=150)
    return str(destination)


def completion_plot(runs):
    """Step only at actual request completion times, including final assembly."""
    from matplotlib.figure import Figure
    with PLOT_LOCK:
        figure = Figure(figsize=(10, 2.8), layout='constrained', facecolor='white')
        axis = figure.subplots()
        for policy, run in runs.items():
            times = sorted(row['completion'] - run['started'] for row in run['rows'])
            axis.step([0, *times], list(range(len(times) + 1)), where='post', label=policy,
                      color='#11796c' if policy == 'SRPT' else '#637ca8', linewidth=2)
        axis.set(xlabel='Time (s)', ylabel='Completed requests', xlim=(0, None))
        from matplotlib.ticker import MaxNLocator
        axis.yaxis.set_major_locator(MaxNLocator(integer=True))
        axis.spines[['top', 'right']].set_visible(False)
        axis.grid(alpha=.12)
        if runs:
            axis.legend(loc='lower right')
    return figure


def run_multiuser(pool, paths, workers):
    """Stream real snapshots; one atomic burst and one request per user per policy."""
    from benchmark import warmup
    specifications = [dict(source=path, method='delta', q=1, block_size=16384) for path in paths]
    metrics, timelines, runs = [], {}, {}
    for current in ('FCFS', 'SRPT'):
        yield f'**{current}: chuẩn bị CPU** · Mỗi user gửi một file.', '', pd.DataFrame(metrics, columns=METRICS), timelines.get('FCFS'), timelines.get('SRPT'), completion_plot(runs)
        pool.configure(int(workers), current)
        # Warm up the actual shared pool; process startup is outside measurements.
        warmup(pool, pool.output_dir)
        started = time.perf_counter()
        ids = pool.submit_batch(specifications)
        while True:
            state = pool.snapshot(ids, include_queue=True)
            rows = state['requests']
            finished = all(row['status'] in ('completed', 'failed') for row in rows)
            dashboard = live_dashboard(state, ids, paths)
            yield f'**Đang chạy {current}** · {sum(r["status"] == "completed" for r in rows)}/{len(ids)} file hoàn tất.', dashboard, pd.DataFrame(metrics, columns=METRICS), timelines.get('FCFS'), timelines.get('SRPT'), gr.skip()
            if finished:
                break
            threading.Event().wait(.2)  # Refresh UI; never delay worker processing.
        measured = request_metrics(rows, started)
        metrics.append({'Scheduler': current, **measured})
        for event in state['events']:
            index = ids.index(event['request_id'])
            event.update(request_order=index, user_color=user_color(index))
        runs[current] = dict(events=state['events'], rows=rows, started=started)
        duration = max(max(r['completion'] for r in run['rows']) - run['started'] for run in runs.values())
        for name, run in runs.items():
            plot = pool.output_dir / f'multiuser_{name}_{uuid.uuid4().hex}.png'
            timelines[name] = timeline_plot(run['events'], plot, run['started'], int(workers), duration)
        yield f'**Đã hoàn tất {current}.**', dashboard, pd.DataFrame(metrics, columns=METRICS).round(4), timelines.get('FCFS'), timelines.get('SRPT'), completion_plot(runs)


def build_multiuser_tab(server):
    choices, preset = dataset_choices()
    with gr.Tab('Multi-user Demo'):
        gr.Markdown('### Một workload · Hai cách xếp lịch\nMỗi user một file, một màu. Tất cả cùng chia sẻ một Worker Pool.')
        with gr.Row():
            users = gr.Slider(1, 32, value=4, step=1, label='Số user')
            workers = gr.Dropdown([1, 2, 4, 8], value=2, label='Số worker')
        dataset = gr.Dropdown(choices, value=preset, multiselect=True,
                              label='File từ dataset · mặc định một file dài, ba file ngắn')
        gr.Markdown('File được gán theo thứ tự chọn, lặp danh sách nếu cần. Mỗi file được chia thành các block độc lập.')
        compare = gr.Button('Compare FCFS vs SRPT', variant='primary')
        status = gr.Markdown('Sẵn sàng. FCFS chạy trước, SRPT chạy sau với cùng workload và cấu hình.' if choices
                             else 'Chưa có dataset. Chạy `python dataset.py`, sau đó khởi động lại ứng dụng.')
        dashboard = gr.HTML()
        with gr.Row():
            with gr.Column():
                gr.Markdown('**Worker Timeline · FCFS**')
                fcfs = gr.Image(show_label=False, type='filepath', interactive=False, buttons=[])
            with gr.Column():
                gr.Markdown('**Worker Timeline · SRPT**')
                srpt = gr.Image(show_label=False, type='filepath', interactive=False, buttons=[])
        gr.Markdown('**Completed requests over time**')
        completed = gr.Plot(show_label=False)
        comparison = gr.HTML('<p>Số liệu so sánh sẽ xuất hiện sau khi chạy.</p>')
        gr.Markdown('Mỗi đoạn màu là một block xử lý thực tế. SRPT ưu tiên file còn ít mẫu nhất tại ranh giới block. '
                    'Throughput tính bằng request/s; latency thấp hơn là tốt hơn. Kết quả phụ thuộc workload và tải máy.')

        def compare_run(dataset_files, users, workers):
            try:
                paths = make_workload(dataset_files, users)
                for status, html, frame, fcfs, srpt, chart in run_multiuser(server.state.scheduler, paths, workers):
                    table = frame.to_html(index=False, border=0, classes='comparison-table',
                                          float_format=lambda value: f'{value:.4f}')
                    yield status, html, '<div class="comparison-wrap">' + table + '</div>', fcfs, srpt, chart
            except (ValueError, OSError, RuntimeError) as error:
                raise gr.Error(str(error)) from error

        compare.click(compare_run, [dataset, users, workers],
                      [status, dashboard, comparison, fcfs, srpt, completed],
                      concurrency_limit=1, concurrency_id='demo_processing')
