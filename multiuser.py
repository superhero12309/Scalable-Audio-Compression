"""Một tab minh họa nhiều user; dùng chung Scheduler của FastAPI."""
from colorsys import hsv_to_rgb
from html import escape
from pathlib import Path
import re
import threading
import time
import uuid

import gradio as gr
import numpy as np
import pandas as pd

from dataset import wav_info

ROOT = Path(__file__).resolve().parent
PLOT_LOCK = threading.Lock()
METRICS = ['Scheduler', 'Total Execution Time (s)', 'Average Request Latency (s)',
           'P95 Request Latency (s)', 'Throughput (requests/s)']
ARRIVAL_MODES = ['All at once', 'Random in time window', 'Manual']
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


def file_operation(path):
    extension = Path(path).suffix.lower()
    if extension not in ('.wav', '.sac'):
        raise ValueError(f'{Path(path).name}: chỉ nhận WAV để nén hoặc SAC để giải nén.')
    return 'compress' if extension == '.wav' else 'decompress'


def make_workload(dataset_files, users, uploads=None, operation='auto'):
    if not 1 <= int(users) <= 32:
        raise ValueError('Chọn từ 1 đến 32 user.')
    if operation not in ('auto', 'compress', 'decompress'):
        raise ValueError('Loại thao tác không hợp lệ.')
    if uploads:
        paths = [Path(path) for path in uploads]
    elif operation in ('auto', 'compress'):
        available = {value for _, value in dataset_choices()[0]}
        if any(path not in available for path in (dataset_files or [])):
            raise ValueError('File dataset không có sẵn trên máy. Chạy python dataset.py.')
        paths = [ROOT / p for p in (dataset_files or [])]
    else:
        paths = []
    if not paths:
        raise ValueError('Hãy upload SAC để giải nén.' if operation == 'decompress' else
                         'Hãy upload WAV hoặc chọn file MUSAN trước khi chạy.')
    for path in paths:
        actual_operation = file_operation(path)
        if not path.is_file() or (operation != 'auto' and actual_operation != operation):
            raise ValueError(f'{path.name}: file không có sẵn hoặc không đúng loại thao tác.')
        if actual_operation == 'compress':
            info = wav_info(str(path))
            if info['bit_depth'] != 16 or info['channels'] not in (1, 2):
                raise ValueError(f'{path.name}: cần WAV PCM16 mono/stereo.')
    return [paths[i % len(paths)] for i in range(int(users))]


def make_arrivals(users, mode='All at once', window=3, seed=232, manual=''):
    count = int(users)
    if not 1 <= count <= 32:
        raise ValueError('Chọn từ 1 đến 32 user.')
    if mode == 'All at once':
        return [0.0] * count
    if mode == 'Random in time window':
        if window is None or not np.isfinite(window) or window < 0:
            raise ValueError('Time Window phải là số không âm, hữu hạn.')
        if seed is None or not np.isfinite(seed) or seed < 0 or int(seed) != seed:
            raise ValueError('Random Seed phải là số nguyên không âm.')
        return sorted(np.random.default_rng(int(seed)).uniform(0, float(window), count).tolist())
    if mode != 'Manual':
        raise ValueError('Arrival Mode không hợp lệ.')
    try:
        values = [float(value) for value in re.split(r'[,;\s]+', (manual or '').strip()) if value]
    except ValueError as error:
        raise ValueError('Nhập thời điểm bằng giây, ví dụ: 0, 0.5, 1, 2.') from error
    if len(values) != count or any(not np.isfinite(value) or value < 0 for value in values):
        raise ValueError(f'Nhập đúng {count} thời điểm không âm, hữu hạn; theo thứ tự User 1, User 2, ...')
    return values


def arrival_table(paths, arrivals):
    rows = ''.join(f'<tr><td><span class="mu-badge" style="background:{user_color(i)}">User {i + 1}</span></td>'
                   f'<td>{escape(Path(paths[i]).name)}</td>'
                   f'<td>{"Nén" if file_operation(paths[i]) == "compress" else "Giải nén"}</td><td>{arrivals[i]:.6g}</td></tr>'
                   for i in sorted(range(len(paths)), key=lambda index: (arrivals[index], index)))
    return ('<div class="comparison-wrap" style="max-height:300px;overflow:auto"><table class="comparison-table">'
            '<thead><tr><th>User ID</th><th>File name</th><th>Thao tác</th><th>Arrival time (s)</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>')


def arrival_plot(arrivals, actual=None):
    """Planned offsets plus actual Scheduler arrival timestamps, never worker simulations."""
    from matplotlib.figure import Figure
    from matplotlib.lines import Line2D
    with PLOT_LOCK:
        figure = Figure(figsize=(7, max(2.5, min(7, len(arrivals) * .22 + 1.1))), layout='constrained')
        axis = figure.subplots()
        colors = [user_color(i) for i in range(len(arrivals))]
        axis.scatter(arrivals, range(len(arrivals)), facecolors='none', edgecolors=colors, s=65, zorder=3)
        handles = [Line2D([], [], marker='o', markerfacecolor='none', color='#64748b', linestyle='', label='Planned')]
        latest = max(arrivals, default=0)
        for policy, offsets in (actual or {}).items():
            selected = [(i, value) for i, value in enumerate(offsets) if value is not None]
            marker, shift = ('>', -.14) if policy == 'FCFS' else ('s', .14)
            if selected:
                axis.scatter([value for _, value in selected], [i + shift for i, _ in selected],
                             c=[colors[i] for i, _ in selected], marker=marker, s=30, zorder=4)
                latest = max(latest, max(value for _, value in selected))
                handles.append(Line2D([], [], marker=marker, color='#64748b', linestyle='', label=f'{policy} actual'))
        axis.set(yticks=list(range(len(arrivals))), yticklabels=[f'User {i + 1}' for i in range(len(arrivals))],
                 xlabel='Arrival time (s)', xlim=(-.03, max(.3, latest * 1.06)), ylim=(len(arrivals) - .5, -.5))
        for i, label in enumerate(axis.get_yticklabels()):
            label.set_color(colors[i])
        axis.spines[['top', 'right']].set_visible(False)
        axis.grid(axis='x', alpha=.15)
        axis.legend(handles=handles, loc='upper right', fontsize=8)
    return figure


def live_dashboard(state, ids, paths, arrivals=None, elapsed=0):
    owners = {key: i for i, key in enumerate(ids) if key}
    def user_badge(i):
        return f'<span class="mu-badge" style="background:{user_color(i)}">User {i + 1}</span>'
    def badge(key):
        if key not in owners:
            return '<span class="mu-badge" style="background:#64748b">Yêu cầu khác</span>'
        i = owners[key]
        return user_badge(i)
    def item(content):
        return f'<div class="mu-item">{content}</div>'
    queue = ''.join(item(f'{badge(b["request_id"])} · Kênh {b["channel"] + 1} / Block {b["block_id"] + 1}')
                    for b in state['task_queue']) or 'Không có block chờ.'
    queue += f'<p class="mu-file">Hiển thị {len(state["task_queue"])}/{state["pending_blocks"]} block chờ, theo ưu tiên hiện tại.</p>'
    workers = ''.join(item(f'<b>Worker {w["slot"] + 1}</b><br>' +
                          (f'{badge(w["request_id"])} · Block #{w["block"] + 1}' if w['request_id'] else 'Đang rảnh'))
                      for w in state['worker_status'])
    progress, completed = '', ''
    for i, key in enumerate(ids):
        if key is None:
            offset = (arrivals or [0] * len(ids))[i]
            status = 'Chưa đến' if elapsed < offset else 'Chờ tiếp nhận'
            progress += item(f'{user_badge(i)} · {status} · {offset:.3f}s'
                             f'<div class="mu-file">{"Nén" if file_operation(paths[i]) == "compress" else "Giải nén"} · {escape(Path(paths[i]).name)}</div>')
    for row in state['requests']:
        key = row['request_id']
        name = escape(Path(paths[owners[key]]).name)
        status = {'queued': 'Đang chờ', 'running': 'Đang xử lý', 'completed': 'Hoàn tất', 'failed': 'Lỗi'}[row['status']]
        operation = 'Giải nén' if row['operation'] == 'decompress' else 'Nén'
        progress += item(f'{badge(key)} <span class="mu-file">{operation} · {status}</span>'
                         f'<div class="mu-file">{name}</div>'
                         f'<div class="mu-bar"><div style="width:{row["progress_pct"]:.2f}%;height:100%;background:{user_color(owners[key])}"></div></div>'
                         f'{row["completed"]}/{row["block_count"]} block · {row["progress_pct"]:.0f}%')
        if row['status'] == 'completed':
            extension = 'wav' if row['operation'] == 'decompress' else 'sac'
            completed += item(f'{badge(key)} · {row["response_seconds"]:.3f}s<div class="mu-file">{name}</div>'
                              f'<a href="/api/requests/{key}/result" download="User_{owners[key] + 1}.{extension}">Tải {extension.upper()} của user này</a>')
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
    return dict(zip(METRICS[1:], [elapsed, float(np.mean(latencies)),
                                float(np.percentile(latencies, 95)), len(rows) / elapsed]))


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
        operations = {e['request_order']: e.get('operation') for e in events}
        axis.legend(handles=[Patch(color=color, label=f'User {i + 1}' +
                                       (' · Nén' if operations[i] == 'compress' else ' · Giải nén' if operations[i] == 'decompress' else ''))
                                 for i, color in sorted(owners.items())],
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


def run_multiuser(pool, paths, workers, operation='auto', arrivals=None):
    """Replay one arrival trace twice; a sender thread keeps the live UI responsive."""
    from benchmark import warmup
    if operation not in ('auto', 'compress', 'decompress') or not paths:
        raise ValueError('Chọn loại thao tác và ít nhất một file hợp lệ.')
    arrivals = list(arrivals) if arrivals is not None else [0.0] * len(paths)
    if len(arrivals) != len(paths) or any(not np.isfinite(value) or value < 0 for value in arrivals):
        raise ValueError('Mỗi user cần một arrival time không âm, hữu hạn.')
    specifications = [dict(source=path, operation=file_operation(path) if operation == 'auto' else operation) for path in paths]
    for specification in specifications:
        if specification['operation'] == 'compress':
            specification.update(method='delta', q=1, block_size=16384)
    operations = {specification['operation'] for specification in specifications}
    verb = 'nén và giải nén' if len(operations) > 1 else 'nén' if 'compress' in operations else 'giải nén'
    metrics, timelines, runs, observed = [], {}, {}, {}
    for current in ('FCFS', 'SRPT'):
        yield f'**{current}: chuẩn bị CPU** · Cùng workload và arrival time cho cả hai lượt.', '', pd.DataFrame(metrics, columns=METRICS), timelines.get('FCFS'), timelines.get('SRPT'), completion_plot(runs), arrival_plot(arrivals, observed)
        pool.configure(int(workers), current)
        # Warm up the actual shared pool; process startup is outside measurements.
        warmup(pool, pool.output_dir)
        ids, actual = [None] * len(paths), [None] * len(paths)
        lock, stop, sender_done = threading.Lock(), threading.Event(), threading.Event()
        errors = []
        started = time.perf_counter()

        def send_arrivals():
            try:
                order = sorted(range(len(paths)), key=lambda i: (arrivals[i], i))
                cursor = 0
                while cursor < len(order):
                    offset = arrivals[order[cursor]]
                    if stop.wait(max(0, started + offset - time.perf_counter())):
                        return
                    group = []
                    while cursor < len(order) and arrivals[order[cursor]] == offset:
                        group.append(order[cursor])
                        cursor += 1
                    keys = pool.submit_batch([specifications[i] for i in group])
                    with lock:
                        for i, key in zip(group, keys):
                            ids[i] = key
                            actual[i] = pool.status(key)['arrival'] - started
            except Exception as error:
                with lock:
                    errors.append(error)
            finally:
                sender_done.set()

        sender = threading.Thread(target=send_arrivals, name='demo-arrivals', daemon=True)
        sender.start()
        last_arrivals = None
        try:
            while True:
                with lock:
                    current_ids, current_actual, failures = ids.copy(), actual.copy(), errors.copy()
                if failures:
                    raise ValueError(str(failures[0])) from failures[0]
                state = pool.snapshot([key for key in current_ids if key], include_queue=True)
                rows = state['requests']
                finished = sender_done.is_set() and all(current_ids) and all(row['status'] in ('completed', 'failed') for row in rows)
                dashboard = live_dashboard(state, current_ids, paths, arrivals, time.perf_counter() - started)
                observed[current] = current_actual
                arrival_view = arrival_plot(arrivals, observed) if current_actual != last_arrivals else gr.skip()
                last_arrivals = current_actual
                yield f'**Đang {verb} · {current}** · {sum(key is not None for key in current_ids)}/{len(paths)} user đã gửi · {sum(r["status"] == "completed" for r in rows)}/{len(paths)} file hoàn tất.', dashboard, pd.DataFrame(metrics, columns=METRICS), timelines.get('FCFS'), timelines.get('SRPT'), gr.skip(), arrival_view
                if finished:
                    break
                threading.Event().wait(.1)  # Only the UI refresh; workers execute without artificial delay.
        finally:
            stop.set()
            sender.join()
        measured = request_metrics(rows, started)
        metrics.append({'Scheduler': current, **measured})
        for event in state['events']:
            index = ids.index(event['request_id'])
            event.update(request_order=index, user_color=user_color(index), operation=specifications[index]['operation'])
        runs[current] = dict(events=state['events'], rows=rows, started=started)
        duration = max(max(r['completion'] for r in run['rows']) - run['started'] for run in runs.values())
        for name, run in runs.items():
            plot = pool.output_dir / f'multiuser_{name}_{uuid.uuid4().hex}.png'
            timelines[name] = timeline_plot(run['events'], plot, run['started'], int(workers), duration)
        yield f'**Đã hoàn tất {current}.**', dashboard, pd.DataFrame(metrics, columns=METRICS).round(4), timelines.get('FCFS'), timelines.get('SRPT'), completion_plot(runs), arrival_plot(arrivals, observed)


def build_multiuser_tab(server):
    choices, preset = dataset_choices()

    def preview_arrivals(files, dataset_files, users, mode, window, seed, manual):
        try:
            paths = make_workload(dataset_files, users, files)
            arrivals = make_arrivals(users, mode, window, seed, manual)
            return arrival_table(paths, arrivals), arrival_plot(arrivals)
        except (ValueError, OSError) as error:
            return f'<p>{escape(str(error))}</p>', None

    plan, initial_plot = preview_arrivals([], preset, 4, 'Random in time window', 3, 232, '')
    with gr.Tab('Multi-user Demo'):
        gr.Markdown('### Một workload · Hai cách xếp lịch\nMỗi user một file, một màu. Tất cả cùng chia sẻ một Worker Pool.')
        with gr.Row():
            with gr.Column(scale=1, min_width=280):
                with gr.Row():
                    users = gr.Slider(1, 32, value=4, step=1, label='Số user', elem_id='mu-users')
                    workers = gr.Dropdown([1, 2, 4, 8], value=2, label='Số worker')
                uploads = gr.File(label='Upload WAV và SAC · có thể chọn chung', file_types=['.wav', '.sac'],
                                  file_count='multiple', type='filepath', height=120, elem_id='mu-files')
                gr.Markdown('Mỗi user một thao tác: **WAV → nén**, **SAC → giải nén**. Có thể trộn cả hai trong cùng lượt.')
                dataset = gr.Dropdown(choices, value=preset, multiselect=True,
                                      label='Hoặc chọn dataset · dài và ngắn')
                gr.Markdown('Ưu tiên file upload; nếu không, dùng dataset.')
                arrival_mode = gr.Dropdown(ARRIVAL_MODES, value='Random in time window', label='Arrival Mode', elem_id='arrival-mode')
                with gr.Row() as random_controls:
                    window = gr.Number(value=3, minimum=0, label='Time Window (seconds)', elem_id='arrival-window')
                    seed = gr.Number(value=232, minimum=0, precision=0, label='Random Seed', elem_id='arrival-seed')
                manual = gr.Textbox(value='0, 0.5, 1, 1.5', label='Arrival times · giây, theo thứ tự từng user', visible=False, elem_id='manual-arrivals')
            with gr.Column(scale=2, min_width=280):
                gr.Markdown('**Lịch đến dự kiến** · Cùng lịch cho FCFS và SRPT. File lặp theo thứ tự nếu cần.')
                plan_table = gr.HTML(plan, elem_id='arrival-plan')
                gr.Markdown('**Arrival Timeline** · Vòng tròn: dự kiến. Mũi tên/ô vuông: thực tế.')
                arrival_view = gr.Plot(value=initial_plot, show_label=False, elem_id='arrival-timeline')
        compare = gr.Button('Compare FCFS vs SRPT', variant='primary')
        status = gr.Markdown('Sẵn sàng. FCFS và SRPT dùng cùng danh sách user, file, thao tác và lịch đến.')
        with gr.Accordion('Tiến độ từng user · hàng đợi và Worker Pool', open=False):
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
        comparison = gr.HTML('<p>Số liệu so sánh sẽ xuất hiện sau khi chạy.</p>', elem_id='scheduler-comparison')
        gr.Markdown('Mỗi đoạn màu là một block xử lý thực tế. SRPT ưu tiên file còn ít mẫu nhất tại ranh giới block. '
                    'Throughput tính bằng request/s; latency thấp hơn là tốt hơn. Kết quả phụ thuộc workload và tải máy.')

        arrival_mode.change(lambda value: (gr.update(visible=value == 'Random in time window'),
                                            gr.update(visible=value == 'Manual')),
                            arrival_mode, [random_controls, manual], queue=False)
        preview_inputs = [uploads, dataset, users, arrival_mode, window, seed, manual]
        gr.on(triggers=[component.change for component in preview_inputs], fn=preview_arrivals,
              inputs=preview_inputs, outputs=[plan_table, arrival_view], queue=False, show_progress='hidden')

        def compare_run(files, dataset_files, users, workers, mode, window, seed, manual):
            try:
                paths = make_workload(dataset_files, users, files)
                arrivals = make_arrivals(users, mode, window, seed, manual)
                plan = arrival_table(paths, arrivals)
                for status, html, frame, fcfs, srpt, chart, arrivals_chart in run_multiuser(
                        server.state.scheduler, paths, workers, arrivals=arrivals):
                    table = frame.to_html(index=False, border=0, classes='comparison-table',
                                          float_format=lambda value: f'{value:.4f}')
                    yield status, html, '<div class="comparison-wrap">' + table + '</div>', fcfs, srpt, chart, arrivals_chart, plan
            except (ValueError, OSError, RuntimeError) as error:
                raise gr.Error(str(error)) from error

        compare.click(compare_run, [uploads, dataset, users, workers, arrival_mode, window, seed, manual],
                      [status, dashboard, comparison, fcfs, srpt, completed, arrival_view, plan_table],
                      concurrency_limit=1, concurrency_id='demo_processing')
