"""Fixed and randomized correctness tests; timing results belong in benchmarks."""
import numpy as np
import pytest

from codec import read_wav, write_wav, huffman_encode, huffman_decode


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
