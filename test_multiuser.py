"""Kiểm tra demo bằng engine thật; dữ liệu nhỏ chỉ phục vụ kiểm thử."""
from pathlib import Path

import numpy as np
import pytest

from codec import write_wav, read_wav, compress_file, decompress_file
from multiuser import make_workload, make_arrivals, arrival_table, run_multiuser, request_metrics
from scheduler import Scheduler


def test_workload_maps_one_request_per_user_and_rejects_missing_input(tmp_path, monkeypatch):
    import multiuser
    path = tmp_path / 'sample.wav'
    write_wav(path, np.arange(100, dtype=np.int16)[:, None], 8000)
    monkeypatch.setattr(multiuser, 'dataset_choices', lambda: ([('Sample', str(path))], []))
    assert make_workload([str(path)], 3) == [path] * 3
    with pytest.raises(ValueError):
        make_workload([], 2)
    with pytest.raises(ValueError):
        make_workload(['../../outside.wav'], 2)
    assert make_workload(['../../unused.wav'], 2, uploads=[path]) == [path] * 2
    packed = tmp_path / 'sample.sac'
    compress_file(path, packed)
    assert make_workload(['../../unused.wav'], 3, uploads=[packed], operation='decompress') == [packed] * 3
    assert make_workload([], 5, uploads=[path, packed]) == [path, packed, path, packed, path]
    with pytest.raises(ValueError, match='SAC'):
        make_workload([str(path)], 2, operation='decompress')
    with pytest.raises(ValueError):
        make_workload([], 2, uploads=[path], operation='decompress')


@pytest.mark.parametrize('policy,expected', [('FCFS', 0), ('SRPT', 1)])
def test_queue_snapshot_matches_real_dispatch_priority(tmp_path, monkeypatch, policy, expected):
    class HeldPool:
        def submit(self, *args):
            raise AssertionError('Dispatcher held by test lock')
        def shutdown(self, **kwargs):
            pass
    monkeypatch.setattr(Scheduler, '_new_pool', lambda _: HeldPool())
    sources = []
    for name, blocks in [('long', 8), ('short', 2)]:
        path = tmp_path / f'{name}.wav'
        write_wav(path, np.zeros((blocks * 1024, 1), dtype=np.int16), 8000)
        sources.append(path)
    with Scheduler(1, policy, tmp_path / 'out') as pool:
        with pool._condition:
            ids = pool.submit_batch([dict(source=p, block_size=1024) for p in sources])
            state = pool.snapshot(ids, include_queue=True, queue_limit=3)
            assert state['pending_blocks'] == 10
            assert len(state['task_queue']) == 3
            assert state['task_queue'][0]['request_id'] == ids[expected]
            assert pool.snapshot([ids[1]], include_queue=True)['pending_blocks'] == 2
            # Cancel fixtures while locked: this test only inspects priority, not timings.
            for key in ids:
                pool.requests[key].jobs.clear()
                pool.requests[key].status = 'failed'


def test_metrics_use_unrounded_real_timestamps():
    rows = [dict(status='completed', completion=14., response_seconds=2.),
            dict(status='completed', completion=12., response_seconds=4.)]
    metrics = request_metrics(rows, 10.)
    assert metrics['Total Execution Time (s)'] == 4
    assert metrics['Throughput (requests/s)'] == .5
    assert metrics['Average Request Latency (s)'] == 3
    assert metrics['P95 Request Latency (s)'] == pytest.approx(3.9)


@pytest.mark.parametrize('operation', ['compress', 'decompress'])
def test_multiuser_compare_real_pool_same_workload_and_valid_outputs(tmp_path, operation):
    paths = []
    originals = []
    for index, size in enumerate((16001, 2049)):
        path = tmp_path / f'file_{index}.wav'
        write_wav(path, np.random.default_rng(index).integers(-1000, 1000, (size, 2), dtype=np.int16), 8000)
        originals.append(path)
        if operation == 'decompress':
            packed = tmp_path / f'file_{index}.sac'
            compress_file(path, packed, method='quantized' if index else 'delta', q=64 if index else 1, block_size=1024)
            paths.append(str(packed))
        else:
            paths.append(str(path))
    with Scheduler(2, output_dir=tmp_path / 'out') as pool:
        updates = list(run_multiuser(pool, paths + paths[:1], 2, operation))
        _, dashboard, metrics, fcfs, srpt, chart, arrivals_chart = updates[-1]
        assert metrics.Scheduler.tolist() == ['FCFS', 'SRPT']
        assert all(Path(p).is_file() for p in (fcfs, srpt))
        lines = chart.axes[0].lines
        assert [line.get_label() for line in lines] == ['FCFS', 'SRPT']
        assert all(list(line.get_ydata()) == [0, 1, 2, 3] for line in lines)
        requests = [r for r in pool.snapshot()['requests'] if r['source'].startswith('file_')]
        assert len(requests) == 6
        assert [r['source'] for r in requests[:3]] == [r['source'] for r in requests[3:]]
        assert all(r['completed'] == r['block_count'] and r['status'] == 'completed' for r in requests)
        assert all(r['operation'] == operation for r in requests)
        assert requests[0]['arrival'] == requests[1]['arrival'] == requests[2]['arrival']
        assert arrivals_chart.axes[0].get_xlabel() == 'Arrival time (s)'
        for index, (line, batch) in enumerate(zip(lines, (requests[:3], requests[3:]))):
            # Plot and metrics must agree with actual completion timestamps.
            assert line.get_xdata()[-1] == pytest.approx(
                metrics.loc[index, 'Total Execution Time (s)'], abs=.0001)
            completions = sorted(row['completion'] for row in batch)
            np.testing.assert_allclose(np.diff(line.get_xdata()[1:]), np.diff(completions))
        assert 'User 3' in dashboard and '/api/requests/' in dashboard
        assert any('block chờ' in update[1] for update in updates if update[1])
        assert ('Tải WAV' if operation == 'decompress' else 'Tải SAC') in dashboard
        for request, source in zip(requests, (originals + originals[:1]) * 2):
            if operation == 'compress':
                restored = tmp_path / f'{request["request_id"]}.wav'
                decompress_file(request['output'], restored)
            else:
                restored = request['output']
            original, rate = read_wav(source)
            decoded, decoded_rate = read_wav(restored)
            assert decoded_rate == rate and decoded.shape == original.shape
            expected = original.astype(np.int32) // 64 * 64 + 32 if operation == 'decompress' and source == originals[1] else original
            np.testing.assert_array_equal(decoded, expected)
        assert {e['pid'] for e in pool.snapshot()['events']}  # Real worker processes.


def test_arrival_generation_is_reproducible_and_preserves_manual_user_ids():
    random = make_arrivals(12, 'Random in time window', 5, 232)
    assert random == make_arrivals(12, 'Random in time window', 5, 232)
    assert random != make_arrivals(12, 'Random in time window', 5, 233)
    assert random == sorted(random) and all(0 <= value <= 5 for value in random)
    assert make_arrivals(3, 'All at once') == [0, 0, 0]
    assert make_arrivals(3, 'Manual', manual='2, 0; 1') == [2, 0, 1]


@pytest.mark.parametrize('manual', ['0, 1', '-1, 0, 1', 'nan, 0, 1', 'inf, 0, 1', 'a, 0, 1'])
def test_invalid_manual_arrivals_are_rejected(manual):
    with pytest.raises(ValueError):
        make_arrivals(3, 'Manual', manual=manual)


@pytest.mark.parametrize('operation', ['compress', 'decompress'])
def test_real_arrivals_never_enqueue_future_users_early(tmp_path, operation):
    paths = []
    for name, count in [('late', 8001), ('early', 513)]:
        source = tmp_path / f'arrival_{name}.wav'
        write_wav(source, np.arange(count, dtype=np.int16)[:, None], 8000)
        if operation == 'decompress':
            packed = source.with_suffix('.sac')
            compress_file(source, packed)
            source = packed
        paths.append(source)
    with Scheduler(2, output_dir=tmp_path / 'out') as pool:
        observed_before_late = False
        for update in run_multiuser(pool, paths, 2, operation, arrivals=[.6, 0]):
            requests = [r for r in pool.snapshot()['requests'] if r['source'].startswith('arrival_')]
            if requests and all('early' in r['source'] for r in requests):
                observed_before_late = True
        assert observed_before_late  # Late user was genuinely absent from the scheduler.
        requests = [r for r in pool.snapshot()['requests'] if r['source'].startswith('arrival_')]
        assert len(requests) == 4 and all(r['status'] == 'completed' for r in requests)
        for early, late in (requests[:2], requests[2:]):
            assert 'early' in early['source'] and 'late' in late['source']
            assert late['arrival'] - early['arrival'] >= .5
            assert early['completion'] < late['arrival']
        assert update[2]['P95 Request Latency (s)'].notna().all()


def test_arrival_sender_propagates_bad_file_errors_and_exits(tmp_path):
    import threading
    source = tmp_path / 'bad.sac'
    source.write_bytes(b'bad')
    with Scheduler(1, output_dir=tmp_path / 'out') as pool:
        with pytest.raises(ValueError):
            list(run_multiuser(pool, [source], 1, 'decompress', arrivals=[0]))
    assert not any(thread.name == 'demo-arrivals' for thread in threading.enumerate())


@pytest.mark.parametrize('arrivals', [[0, 0, 0, 0], [0, .05, .1, .15]])
def test_mixed_users_compress_and_decompress_in_one_shared_pool(tmp_path, arrivals):
    original = np.random.default_rng(10).integers(-2000, 2000, (20001, 2), dtype=np.int16)
    reference = np.random.default_rng(11).integers(-2000, 2000, (3001, 2), dtype=np.int16)
    wav, reference_wav, sac = [tmp_path / name for name in ('encode.wav', 'reference.wav', 'decode.sac')]
    write_wav(wav, original, 16000)
    write_wav(reference_wav, reference, 16000)
    compress_file(reference_wav, sac, method='quantized', q=64, block_size=1024)
    paths = make_workload([], 4, uploads=[wav, sac])
    plan = arrival_table(paths, arrivals)
    assert '<th>Thao tác</th>' in plan and 'Nén' in plan and 'Giải nén' in plan
    with Scheduler(2, output_dir=tmp_path / 'out') as pool:
        shared_pool = pool._pool
        updates = list(run_multiuser(pool, paths, 2, arrivals=arrivals))
        assert pool._pool is shared_pool
        rows = [r for r in pool.snapshot()['requests'] if r['source'] in (wav.name, sac.name)]
        assert len(rows) == 8 and all(r['status'] == 'completed' for r in rows)
        expected_operations = ['compress', 'decompress', 'compress', 'decompress']
        assert [r['operation'] for r in rows] == expected_operations * 2
        assert [r['source'] for r in rows[:4]] == [r['source'] for r in rows[4:]]
        for row in rows:
            if row['operation'] == 'compress':
                assert Path(row['output']).suffix == '.sac'
                restored = tmp_path / f'{row["request_id"]}.wav'
                decompress_file(row['output'], restored)
                expected = original
            else:
                assert Path(row['output']).suffix == '.wav'
                restored = row['output']
                expected = reference.astype(np.int32) // 64 * 64 + 32
            np.testing.assert_array_equal(read_wav(restored)[0], expected)
        ids = {r['request_id'] for r in rows}
        pids = {e['pid'] for e in pool.snapshot()['events'] if e['request_id'] in ids}
        assert 1 <= len(pids) <= 2
        assert 'Tải SAC' in updates[-1][1] and 'Tải WAV' in updates[-1][1]
        assert updates[-1][2].Scheduler.tolist() == ['FCFS', 'SRPT']
