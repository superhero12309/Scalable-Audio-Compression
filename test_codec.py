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
        from benchmark import warmup
        warmup(scheduler, tmp_path / 'outputs')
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
    import threading
    from fastapi.testclient import TestClient
    from app import create_app
    before = sum(t.name == 'audio-scheduler' for t in threading.enumerate())
    app = create_app()
    assert any(getattr(route, 'path', None) == '/ui' for route in app.routes)
    with TestClient(app):
        assert sum(t.name == 'audio-scheduler' for t in threading.enumerate()) == before + 1
        assert app.state.scheduler is not None


@pytest.mark.parametrize('method', ['huffman', 'delta', 'quantized'])
def test_compression_demo_roundtrip_and_downloads(tmp_path, method):
    from app import compress_audio, restore_audio
    source = tmp_path / 'demo.wav'
    values = np.arange(-1000, 1000, dtype=np.int16).reshape(-1, 2)
    write_wav(source, values, 16000)
    with Scheduler(2, output_dir=tmp_path / 'outputs') as pool:
        packed, cards = compress_audio(pool, source, method)
        requests = pool.snapshot()['requests']
        assert len(requests) == 1 and requests[0]['operation'] == 'compress'
        source.unlink()  # Restore must depend only on SAC, not the uploaded WAV.
        audio, download, restore_time, quality = restore_audio(pool, packed)
        assert audio == download and Path(packed).read_bytes()[:4] == b'SAC1'
        assert 'Restore Time:' in restore_time
        assert 'Chưa tính sai số' in quality
        recovered, rate = read_wav(download)
        expected = (values.astype(np.int32) // 64 * 64 + 32) if method == 'quantized' else values
        np.testing.assert_array_equal(recovered, expected)
        assert rate == 16000
        assert all(label in cards for label in ['Original Size', 'Compressed Size', 'Compression Ratio', 'Processing Time'])
        with pytest.raises(ValueError, match='upload'):
            compress_audio(pool, None, method)
        with pytest.raises(ValueError, match='upload'):
            restore_audio(pool, None)


def test_huffman_optimal_example():
    values = [1000, 1002, 1004, 1006, 1004, 1002]
    assert huffman_encode(values)[1] == 12


def test_benchmark_preparation(tmp_path):
    from benchmark import synthetic_audio, entropy
    samples = synthetic_audio('speech', .2, 8000, 232)
    assert samples.shape == (1600, 1)
    assert entropy([0, 0, 1, 1]) == (2, 1)


def test_busy_configuration_and_worker_error(tmp_path):
    source = tmp_path / 'input.wav'
    write_wav(source, np.arange(10000, dtype=np.int16)[:, None], 8000)
    with Scheduler(1, output_dir=tmp_path / 'out') as scheduler:
        key = scheduler.submit(source, block_size=1024)
        with pytest.raises(ValueError, match='busy'):
            scheduler.configure(2, 'SRPT')
        scheduler.wait(key)
        corrupted = tmp_path / 'corrupted.sac'
        raw = bytearray(Path(scheduler.status(key)['output']).read_bytes())
        raw[-1] ^= 128  # Keep shared-table framing valid; exercise worker CRC failure.
        corrupted.write_bytes(raw)
        bad = scheduler.submit(corrupted, 'decompress')
        with pytest.raises(ValueError, match='checksum'):
            scheduler.wait(bad)
        good = scheduler.submit(source)
        assert scheduler.wait(good)['status'] == 'completed'


@pytest.mark.parametrize('policy', ['FCFS', 'SRPT'])
def test_arrival_at_block_boundary(tmp_path, monkeypatch, policy):
    """Gate real dispatcher futures deterministically; no artificial timings."""
    from concurrent.futures import Future
    import threading

    class ControlledPool:
        def __init__(self):
            self.calls = []
            self.condition = threading.Condition()

        def submit(self, fn, *args):
            future = Future()
            with self.condition:
                self.calls.append((future, fn, args))
                self.condition.notify_all()
            return future

        def complete(self, index):
            with self.condition:
                assert self.condition.wait_for(lambda: len(self.calls) > index, timeout=10)
                future, fn, args = self.calls[index]
            future.set_result(fn(*args))

        def shutdown(self, **kwargs):
            pass

    controlled = ControlledPool()
    monkeypatch.setattr(Scheduler, '_new_pool', lambda _: controlled)
    sources = []
    for name, blocks in [('A', 8), ('B', 2)]:
        path = tmp_path / f'{name}.wav'
        write_wav(path, np.zeros((blocks * 1024, 1), dtype=np.int16), 8000)
        sources.append(path)
    with Scheduler(1, policy, tmp_path / 'out') as scheduler:
        a = scheduler.submit(sources[0], block_size=1024)
        with controlled.condition:
            assert controlled.condition.wait_for(lambda: len(controlled.calls) == 1, timeout=10)
        b = scheduler.submit(sources[1], block_size=1024)
        for index in range(10):
            controlled.complete(index)
        scheduler.wait(a)
        scheduler.wait(b)
        order = [e['request_id'] for e in scheduler.snapshot()['events']]
    assert order == ([a] * 8 + [b] * 2 if policy == 'FCFS' else [a] + [b] * 2 + [a] * 7)


def test_pool_submission_failure(tmp_path, monkeypatch):
    class BrokenPool:
        def submit(self, *args):
            raise RuntimeError('worker pool unavailable')

        def shutdown(self, **kwargs):
            pass

    monkeypatch.setattr(Scheduler, '_new_pool', lambda _: BrokenPool())
    source = tmp_path / 'audio.wav'
    write_wav(source, np.zeros((10, 1), dtype=np.int16), 8000)
    with Scheduler(1, output_dir=tmp_path / 'out') as scheduler:
        key = scheduler.submit(source)
        with pytest.raises(ValueError, match='pool unavailable'):
            scheduler.wait(key, timeout=5)
        assert scheduler.status(key)['running'] == 0


def test_decode_in_fresh_program(tmp_path):
    import subprocess
    import sys
    values = np.random.default_rng(44).integers(-32768, 32768, (3001, 2), dtype=np.int16)
    source, packed, restored = [tmp_path / name for name in ('original.wav', 'saved.sac', 'restored.wav')]
    write_wav(source, values, 48000)
    compress_file(source, packed, block_size=1024)
    source.unlink()
    subprocess.run([sys.executable, '-c',
                    'import sys; from codec import decompress_file; decompress_file(sys.argv[1], sys.argv[2])',
                    str(packed), str(restored)], cwd=Path(__file__).resolve().parent, check=True, timeout=30)
    recovered, rate = read_wav(restored)
    assert rate == 48000
    np.testing.assert_array_equal(recovered, values)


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
    decoded = [decode_block(b, method, q, metadata['tree']) for b in reversed(blocks)]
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


@pytest.mark.parametrize('channels,width', [(1, 1), (1, 3), (3, 2)])
def test_unsupported_wav_format(tmp_path, channels, width):
    import wave
    path = tmp_path / 'unsupported.wav'
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((channels, width, 8000, 0, 'NONE', 'not compressed'))
        audio.writeframes(bytes(10 * channels * width))
    with pytest.raises(ValueError, match='16-bit'):
        read_wav(path)


@pytest.mark.parametrize('method', ['huffman', 'delta', 'quantized'])
def test_one_file_model_built_once_and_reused_by_all_blocks(tmp_path, monkeypatch, method):
    import codec
    source, packed, restored = [tmp_path / name for name in ('input.wav', 'output.sac', 'restored.wav')]
    values = np.tile(np.array([-32768, 32767, 0, -1, 1], dtype=np.int16), 1100).reshape(-1, 2)
    write_wav(source, values, 44100)
    builds = []
    original_tree = codec.huffman_tree
    def counted_tree(frequencies):
        builds.append(dict(frequencies))
        return original_tree(frequencies)
    monkeypatch.setattr(codec, 'huffman_tree', counted_tree)
    q = 64 if method == 'quantized' else 1
    compress_file(source, packed, method, q, 1024)
    assert len(builds) == 1  # Parent preprocesses/builds once, not once per block.
    builds.clear()
    decompress_file(packed, restored)
    assert len(builds) == 1  # Parent rebuilds once; block decoders only traverse it.
    expected = values if q == 1 else values.astype(np.int32) // q * q + q // 2
    np.testing.assert_array_equal(read_wav(restored)[0], expected)
    metadata, blocks = read_compressed(packed)
    assert metadata['version'] == 2 and len(blocks) > 1
    assert all(codec.BLOCK_HEADER.unpack_from(block)[4] == codec.SHARED_CODEBOOK for block in blocks)
    assert sum(metadata['frequencies'].values()) == values.size - (len(blocks) if method == 'delta' else 0)
    if method == 'quantized':
        from collections import Counter
        assert metadata['frequencies'] == dict(Counter((values.astype(np.int32) // q).ravel()))
        assert np.max(np.abs(read_wav(restored)[0].astype(np.int32) - values.astype(np.int32))) <= q // 2
    sizes = codec.compressed_layout(packed)
    assert sizes['codebook_bytes'] == len(metadata['frequencies']) * codec.FREQUENCY.size
    assert sizes['codec_metadata_bytes'] == codec.CODEBOOK_HEADER.size


def test_equal_frequencies_are_deterministic(tmp_path):
    from codec import huffman_codes, huffman_tree
    frequencies = {-2: 10, -1: 10, 0: 10, 1: 10, 2: 10}
    assert huffman_codes(huffman_tree(frequencies)) == huffman_codes(huffman_tree(dict(reversed(list(frequencies.items())))))
    source = tmp_path / 'source.wav'
    write_wav(source, np.tile(np.arange(-2, 3, dtype=np.int16), 1000)[:, None], 8000)
    paths = [tmp_path / name for name in ('first.sac', 'second.sac')]
    for packed in paths:
        compress_file(source, packed, block_size=1024)
    assert paths[0].read_bytes() == paths[1].read_bytes()


@pytest.mark.parametrize('method', METHODS)
def test_v1_sac_backward_compatibility(tmp_path, method):
    from codec import assemble_compressed, encode_block
    values = np.array([-32768, 32767, 0, -1, 1], dtype=np.int16)
    q = 64 if method.startswith('quantized') else 1
    # Omitting the shared model writes the original, self-contained v1 block.
    block = encode_block(values, 0, 0, method, q)
    metadata = dict(rate=8000, channels=1, frames=len(values), method=method, q=q, block_size=1024, blocks=1)
    packed, restored = tmp_path / 'legacy.sac', tmp_path / 'restored.wav'
    assemble_compressed(metadata, [block], packed)
    assert read_compressed(packed)[0]['version'] == 1
    decompress_file(packed, restored)
    expected = values if q == 1 else values.astype(np.int32) // q * q + q // 2
    np.testing.assert_array_equal(read_wav(restored)[0][:, 0], expected)


def test_shared_codebook_checksum_and_single_storage(tmp_path):
    from codec import HEADER, CODEBOOK_HEADER, compressed_layout
    source, packed = tmp_path / 'source.wav', tmp_path / 'packed.sac'
    write_wav(source, np.arange(5000, dtype=np.int16)[:, None], 8000)
    compress_file(source, packed, block_size=1024)
    sizes = compressed_layout(packed)
    assert sizes['codebook_bytes'] == 8  # One global entry for delta=1, not five tables.
    raw = bytearray(packed.read_bytes())
    raw[HEADER.size + CODEBOOK_HEADER.size] ^= 1
    packed.write_bytes(raw)
    with pytest.raises(ValueError, match='checksum'):
        read_compressed(packed)


@pytest.mark.parametrize('method', ['huffman', 'delta', 'quantized'])
def test_restore_reports_measured_errors_against_reference(tmp_path, method):
    import re
    from app import compress_audio, restore_audio
    values = np.array([-65, -64, -1, 0, 63, 64], dtype=np.int16)[:, None]
    source = tmp_path / 'reference.wav'
    write_wav(source, values, 8000)
    with Scheduler(2, output_dir=tmp_path / 'out') as pool:
        packed, _ = compress_audio(pool, source, method)
        _, _, _, html = restore_audio(pool, packed, source)
        displayed = re.findall(r'<strong>(.*?)</strong>', html)
        assert displayed == [f'{31.5 / 65536 * 100:.8g}%' if method == 'quantized' else '0%']
        assert 'MSE' not in html


def test_restore_quality_handles_silence_and_incompatible_reference(tmp_path):
    from app import restoration_quality
    silent, different_rate = tmp_path / 'silent.wav', tmp_path / 'different.wav'
    write_wav(silent, np.zeros((10, 1), dtype=np.int16), 8000)
    write_wav(different_rate, np.zeros((10, 1), dtype=np.int16), 16000)
    assert '<strong>0%</strong>' in restoration_quality(silent, silent)
    assert 'Không thể đối chiếu' in restoration_quality(different_rate, silent)
    invalid = tmp_path / 'invalid.wav'
    invalid.write_bytes(b'not a wav')
    assert 'Không thể đối chiếu' in restoration_quality(invalid, silent)


def test_restore_mae_counts_all_stereo_samples_without_signed_overflow(tmp_path):
    from app import restoration_quality
    original, restored = tmp_path / 'original.wav', tmp_path / 'restored.wav'
    write_wav(original, np.array([[-32768, 10], [0, 20]], dtype=np.int16), 8000)
    write_wav(restored, np.array([[32767, 12], [3, 24]], dtype=np.int16), 8000)
    # (65535 + 2 + 3 + 4) / 4; denominator is samples across both channels.
    html = restoration_quality(original, restored)
    assert f'<strong>{16386 / 65536 * 100:.8g}%</strong>' in html and '65,544 / 4' in html and '= 16386 PCM' in html
    assert '(2 × 32,768)' in html and '65,536' in html
    empty = tmp_path / 'empty.wav'
    write_wav(empty, np.empty((0, 1), dtype=np.int16), 8000)
    assert 'Không xác định MAE' in restoration_quality(empty, empty)
