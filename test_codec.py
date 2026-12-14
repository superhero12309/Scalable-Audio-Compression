"""Fixed and randomized correctness tests; timing results belong in benchmarks."""
import numpy as np
import pytest

from codec import read_wav, write_wav, huffman_encode, huffman_decode
from codec import transform, inverse_transform, quality_metrics, METHODS, QUANTIZATION_STEPS
from codec import compress_file, decompress_file, read_compressed, decode_block, assemble_wav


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
