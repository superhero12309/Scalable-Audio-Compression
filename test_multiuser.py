"""Kiểm tra demo bằng engine thật; dữ liệu nhỏ chỉ phục vụ kiểm thử."""
from pathlib import Path

import numpy as np
import pytest

from codec import write_wav, read_wav, decompress_file
from multiuser import make_workload, run_multiuser, request_metrics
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


def test_multiuser_compare_real_pool_same_workload_and_valid_outputs(tmp_path):
    paths = []
    for index, size in enumerate((16001, 2049)):
        path = tmp_path / f'file_{index}.wav'
        write_wav(path, np.random.default_rng(index).integers(-1000, 1000, (size, 2), dtype=np.int16), 8000)
        paths.append(str(path))
    with Scheduler(2, output_dir=tmp_path / 'out') as pool:
        updates = list(run_multiuser(pool, paths + paths[:1], 2))
        _, dashboard, metrics, fcfs, srpt, chart = updates[-1]
        assert metrics.Scheduler.tolist() == ['FCFS', 'SRPT']
        assert all(Path(p).is_file() for p in (fcfs, srpt))
        lines = chart.axes[0].lines
        assert [line.get_label() for line in lines] == ['FCFS', 'SRPT']
        assert all(list(line.get_ydata()) == [0, 1, 2, 3] for line in lines)
        requests = [r for r in pool.snapshot()['requests'] if r['source'].startswith('file_')]
        assert len(requests) == 6
        assert [r['source'] for r in requests[:3]] == [r['source'] for r in requests[3:]]
        assert all(r['completed'] == r['block_count'] and r['status'] == 'completed' for r in requests)
        for index, (line, batch) in enumerate(zip(lines, (requests[:3], requests[3:]))):
            # Plot and metrics must agree with actual completion timestamps.
            assert line.get_xdata()[-1] == pytest.approx(
                metrics.loc[index, 'Total Execution Time (s)'], abs=.0001)
            completions = sorted(row['completion'] for row in batch)
            np.testing.assert_allclose(np.diff(line.get_xdata()[1:]), np.diff(completions))
        assert 'User 3' in dashboard and '/api/requests/' in dashboard
        assert any('block chờ' in update[1] for update in updates if update[1])
        for request, source in zip(requests, (paths + paths[:1]) * 2):
            restored = tmp_path / f'{request["request_id"]}.wav'
            decompress_file(request['output'], restored)
            original, rate = read_wav(source)
            decoded, decoded_rate = read_wav(restored)
            assert decoded_rate == rate and decoded.shape == original.shape
            np.testing.assert_array_equal(decoded, original)
        assert {e['pid'] for e in pool.snapshot()['events']}  # Real worker processes.
