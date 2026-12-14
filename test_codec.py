"""Fixed and randomized correctness tests; timing results belong in benchmarks."""
import numpy as np
import pytest
from pathlib import Path

from codec import read_wav, write_wav, huffman_encode, huffman_decode
from codec import transform, inverse_transform, quality_metrics, METHODS, QUANTIZATION_STEPS
from codec import compress_file, decompress_file, read_compressed, decode_block, assemble_wav
from scheduler import Scheduler, priority_key


@pytest.mark.parametrize('policy,expected', [('FCFS', 8.5), ('SRPT', 6.0)])
def test_deterministic_scheduler(policy, expected):
    # Virtual one-unit blocks test policy only; never used as measured performance.
    arrival, costs, completion = [0, 1], [8, 2], {}
    dispatches = []
    for now in range(10):
        candidates = [i for i in range(2) if arrival[i] <= now and costs[i]]
        selected = min(candidates, key=lambda i: priority_key(policy, arrival[i], costs[i], i))
        dispatches.append(selected)
        costs[selected] -= 1
        if not costs[selected]:
            completion[selected] = now + 1
    assert np.mean([completion[i] - arrival[i] for i in range(2)]) == expected
    assert dispatches[1] == (0 if policy == 'FCFS' else 1)


@pytest.mark.parametrize('policy', ['FCFS', 'SRPT'])
def test_shared_pool(tmp_path, policy):
    from concurrent.futures import ThreadPoolExecutor
    paths = []
    for i, length in enumerate([14001, 1025, 8000, 3]):
        path = tmp_path / f'{i}.wav'
        write_wav(path, np.random.default_rng(i).integers(-2000, 2000, (length, 2), dtype=np.int16), 8000)
        paths.append(path)
    with Scheduler(2, policy, tmp_path / 'outputs') as scheduler:
        ids = scheduler.submit_batch([dict(source=p, block_size=1024) for p in paths])
        statuses = [scheduler.wait(key) for key in ids]
        with ThreadPoolExecutor(4) as clients:
            decodes = list(clients.map(lambda s: scheduler.submit(s['output'], 'decompress'), statuses))
        for source, key in zip(paths, decodes):
            restored = scheduler.wait(key)['output']
            np.testing.assert_array_equal(read_wav(source)[0], read_wav(restored)[0])
        events = scheduler.snapshot()['events']
        assert len({(e['request_id'], e['block']) for e in events}) == len(events)
        assert all(e['end'] >= e['start'] >= e['dispatch'] for e in events)
        for slot in range(2):
            sequence = [e for e in events if e['slot'] == slot]
            assert all(a['end'] <= b['start'] for a, b in zip(sequence, sequence[1:]))
        first = [e for e in events if e['request_id'] in ids][0]
        assert first['request_id'] == (ids[0] if policy == 'FCFS' else ids[3])
        scheduler.configure(1, 'FCFS')


def test_close_drains(tmp_path):
    source = tmp_path / 'in.wav'
    write_wav(source, np.zeros((2049, 1), dtype=np.int16), 8000)
    scheduler = Scheduler(1, output_dir=tmp_path / 'out')
    key = scheduler.submit(source, block_size=1024)
    scheduler.close()
    assert scheduler.status(key)['status'] == 'completed'
    with pytest.raises(RuntimeError):
        scheduler.submit(source)


def test_api_roundtrip(tmp_path):
    from fastapi.testclient import TestClient
    from app import create_app
    source = tmp_path / 'audio.wav'
    values = np.arange(-1200, 1200, dtype=np.int16).reshape(-1, 2)
    write_wav(source, values, 44100)
    with TestClient(create_app(with_ui=False, workers=2, output_dir=tmp_path / 'server')) as client:
        assert client.get('/api/requests/missing').status_code == 404
        assert client.post('/api/compress', files={'file': ('bad.wav', b'bad')}).status_code == 400
        response = client.post('/api/compress', files={'file': ('audio.wav', source.read_bytes())},
                               data={'method': 'delta', 'block_size': 1024})
        assert response.status_code == 202
        key = response.json()['request_id']
        client.app.state.scheduler.wait(key)
        assert client.get(f'/api/requests/{key}').json()['status'] == 'completed'
        packed = client.get(f'/api/requests/{key}/result')
        assert packed.status_code == 200
        response = client.post('/api/decompress', files={'file': ('saved.sac', packed.content)})
        decoded_key = response.json()['request_id']
        client.app.state.scheduler.wait(decoded_key)
        restored = tmp_path / 'restored.wav'
        restored.write_bytes(client.get(f'/api/requests/{decoded_key}/result').content)
        np.testing.assert_array_equal(read_wav(restored)[0], values)
        assert client.get('/api/system').json()['workers'] == 2


def test_ui_build():
    from app import create_app
    app = create_app()
    assert any(getattr(route, 'path', None) == '/ui' for route in app.routes)


def test_huffman_optimal_example():
    values = [1000, 1002, 1004, 1006, 1004, 1002]
    assert huffman_encode(values)[1] == 12


def test_benchmark_preparation(tmp_path):
    from benchmark import synthetic_audio, resample_offline, entropy
    samples = synthetic_audio('speech', .2, 8000, 232)
    assert samples.shape == (1600, 1)
    assert resample_offline(samples, 8000).shape == (8820, 1)
    assert entropy([0, 0, 1, 1]) == (2, 1)


def test_busy_configuration_and_worker_error(tmp_path):
    from codec import HEADER, BLOCK_HEADER
    source = tmp_path / 'input.wav'
    write_wav(source, np.arange(10000, dtype=np.int16)[:, None], 8000)
    with Scheduler(1, output_dir=tmp_path / 'out') as scheduler:
        key = scheduler.submit(source, block_size=1024)
        with pytest.raises(ValueError, match='busy'):
            scheduler.configure(2, 'SRPT')
        scheduler.wait(key)
        corrupted = tmp_path / 'corrupted.sac'
        raw = bytearray(Path(scheduler.status(key)['output']).read_bytes())
        raw[HEADER.size + BLOCK_HEADER.size] ^= 128
        corrupted.write_bytes(raw)
        bad = scheduler.submit(corrupted, 'decompress')
        with pytest.raises(ValueError, match='checksum'):
            scheduler.wait(bad)
        good = scheduler.submit(source)
        assert scheduler.wait(good)['status'] == 'completed'


@pytest.mark.parametrize('method', METHODS)
@pytest.mark.parametrize('channels', [1, 2])
@pytest.mark.parametrize('frames', [0, 1, 2051])
def test_container(tmp_path, method, channels, frames):
    values = np.random.default_rng(232).integers(-32768, 32768, (frames, channels), dtype=np.int16)
    source, packed, result = [tmp_path / name for name in ('in.wav', 'packed.sac', 'out.wav')]
    write_wav(source, values, 22050)
    q = 64 if method.startswith('quantized') else 1
    stats = compress_file(source, packed, method, q, 1024)
    assert stats['compressed_bytes'] == packed.stat().st_size
    assert stats['metadata_bytes'] + stats['payload_bytes'] == packed.stat().st_size
    source.unlink()
    metadata, blocks = read_compressed(packed)
    decoded = [decode_block(b, method, q) for b in reversed(blocks)]
    assemble_wav(metadata, decoded, result)
    recovered, rate = read_wav(result)
    expected = values if q == 1 else (values.astype(np.int32) // q * q + q//2).astype(np.int16)
    assert rate == 22050
    np.testing.assert_array_equal(recovered, expected)
    decompress_file(packed, result)


def test_corruption(tmp_path):
    source, packed = tmp_path / 'in.wav', tmp_path / 'file.sac'
    write_wav(source, np.arange(100, dtype=np.int16)[:, None], 8000)
    compress_file(source, packed)
    raw = packed.read_bytes()
    for damaged in [b'', b'bad' + raw[3:], raw[:-1], raw + b'x', raw[:-1] + bytes([raw[-1] ^ 128])]:
        packed.write_bytes(damaged)
        with pytest.raises(ValueError):
            decompress_file(packed, tmp_path / 'out.wav')


@pytest.mark.parametrize('method', METHODS)
@pytest.mark.parametrize('q', QUANTIZATION_STEPS)
def test_transforms(method, q):
    if method in METHODS[:2] and q != 1:
        with pytest.raises(ValueError):
            transform(np.array([1]), method, q)
        return
    values = np.r_[-32768, 32767, -32768, -1, 0, 1,
                   np.random.default_rng(232).integers(-32768, 32768, 1300)].astype(np.int16)
    initial, symbols = transform(values, method, q)
    f, b, p = huffman_encode(symbols)
    recovered = inverse_transform(initial, huffman_decode(f, b, p, len(symbols)), method, q, len(values))
    expected = values if q == 1 else (values.astype(np.int32) // q * q + q // 2).astype(np.int16)
    np.testing.assert_array_equal(recovered, expected)


def test_metrics():
    x = np.array([-32768, 32767], dtype=np.int16)
    assert quality_metrics(x, x)['snr_db'] == float('inf')
    assert quality_metrics(x, -x.astype(np.int32))['mse'] > 1e9
    assert np.isnan(quality_metrics(np.zeros(2), np.zeros(2))['snr_db'])
    assert quality_metrics(np.zeros(2), np.ones(2))['snr_db'] == float('-inf')
    assert quality_metrics(np.array([]), np.array([]))['accuracy_pct'] == 100


@pytest.mark.parametrize('values', [[], [7], [0]*50, [-32768, 32767, -1, 0],
                                  [1000, 1002, 1004, 1006, 1004, 1002]])
def test_huffman(values):
    frequencies, bits, payload = huffman_encode(values)
    assert huffman_decode(frequencies, bits, payload, len(values)).tolist() == values
    assert huffman_encode(values) == (frequencies, bits, payload)


def test_random_huffman():
    values = np.random.default_rng(232).integers(-100, 101, 20000)
    f, b, p = huffman_encode(values)
    np.testing.assert_array_equal(huffman_decode(f, b, p, len(values)), values)


@pytest.mark.parametrize('channels', [1, 2])
def test_wav(tmp_path, channels):
    samples = np.random.default_rng(1).integers(-32768, 32768, (1031, channels), dtype=np.int16)
    path = tmp_path / 'audio.wav'
    write_wav(path, samples, 44100)
    recovered, rate = read_wav(path)
    assert rate == 44100
    np.testing.assert_array_equal(samples, recovered)


def test_padding_and_invalid_wav(tmp_path):
    f, bits, payload = huffman_encode([1, 1, 1])
    with pytest.raises(ValueError):
        huffman_decode(f, bits, bytes([payload[0] | 1]), 3)
    path = tmp_path / 'invalid.wav'
    path.write_bytes(b'not a wav')
    with pytest.raises(ValueError):
        read_wav(path)
