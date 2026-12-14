"""PCM16 WAV handling and a deterministic, bit-packed Huffman codec."""
from __future__ import annotations

from collections import Counter
import heapq
from pathlib import Path
import wave

import numpy as np


def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    """Read PCM16 WAV as (frames, channels), preserving the sampling rate."""
    try:
        with wave.open(str(path), 'rb') as audio:
            if audio.getsampwidth() != 2 or audio.getnchannels() not in (1, 2) or audio.getcomptype() != 'NONE':
                raise ValueError('Expected uncompressed PCM signed 16-bit WAV, mono or stereo.')
            frames, channels, rate = audio.getnframes(), audio.getnchannels(), audio.getframerate()
            raw = audio.readframes(frames)
            if len(raw) != frames * channels * 2:
                raise ValueError('Truncated WAV sample data.')
            return np.frombuffer(raw, dtype='<i2').reshape(frames, channels).copy(), rate
    except (wave.Error, EOFError) as error:
        raise ValueError(f'Invalid PCM16 WAV: {error}') from error


def write_wav(path: str | Path, samples: np.ndarray, rate: int) -> None:
    """Write an interleaved PCM16 WAV without changing channels or rate."""
    samples = np.asarray(samples)
    if samples.ndim != 2 or samples.shape[1] not in (1, 2) or rate <= 0:
        raise ValueError('Expected (frames, 1 or 2 channels) and positive sample rate.')
    if np.any(samples < -32768) or np.any(samples > 32767):
        raise ValueError('PCM samples must fit signed int16.')
    with wave.open(str(path), 'wb') as audio:
        audio.setparams((samples.shape[1], 2, int(rate), 0, 'NONE', 'not compressed'))
        audio.writeframes(samples.astype('<i2').tobytes())


def huffman_tree(frequencies: dict[int, int]):
    """Merge the two lightest nodes; sorted symbols and serials break ties."""
    heap = []
    serial = 0
    for symbol, frequency in sorted(frequencies.items()):
        if frequency <= 0:
            raise ValueError('Huffman frequencies must be positive.')
        heapq.heappush(heap, (frequency, serial, int(symbol)))
        serial += 1
    while len(heap) > 1:
        left_weight, _, left = heapq.heappop(heap)
        right_weight, _, right = heapq.heappop(heap)
        heapq.heappush(heap, (left_weight + right_weight, serial, (left, right)))
        serial += 1
    return heap[0][2] if heap else None


def huffman_codes(tree) -> dict[int, tuple[int, int]]:
    """Return symbol -> (integer code, bit length), without text bitstrings."""
    codes = {}
    if tree is None:
        return codes
    stack = [(tree, 0, 0)]
    while stack:
        node, code, length = stack.pop()
        if isinstance(node, int):
            codes[node] = (code, max(1, length))
        else:
            stack.append((node[1], (code << 1) | 1, length + 1))
            stack.append((node[0], code << 1, length + 1))
    return codes


def huffman_encode(symbols) -> tuple[dict[int, int], int, bytes]:
    """Count, heap-merge, encode and pack symbols MSB first."""
    values = [int(value) for value in symbols]
    frequencies = dict(Counter(values))
    codes = huffman_codes(huffman_tree(frequencies))
    payload = bytearray()
    buffer = buffered = valid_bits = 0
    for symbol in values:
        code, length = codes[symbol]
        buffer = (buffer << length) | code
        buffered += length
        valid_bits += length
        while buffered >= 8:
            buffered -= 8
            payload.append((buffer >> buffered) & 255)
        buffer &= (1 << buffered) - 1
    if buffered:
        payload.append(buffer << (8 - buffered))
    return frequencies, valid_bits, bytes(payload)


def huffman_decode(frequencies: dict[int, int], valid_bits: int,
                   payload: bytes, count: int) -> np.ndarray:
    """Reconstruct the tree using frequencies and reject malformed bitstreams."""
    if count < 0 or sum(frequencies.values()) != count or valid_bits < 0:
        raise ValueError('Invalid Huffman symbol count.')
    if len(payload) != (valid_bits + 7) // 8:
        raise ValueError('Invalid Huffman payload length.')
    if valid_bits % 8 and payload[-1] & ((1 << (8 - valid_bits % 8)) - 1):
        raise ValueError('Nonzero padding bits.')
    tree = huffman_tree(frequencies)
    codes = huffman_codes(tree)
    if valid_bits != sum(frequencies[s] * codes[s][1] for s in frequencies):
        raise ValueError('Invalid Huffman bit length.')
    if tree is None:
        return np.empty(0, dtype=np.int32)
    if isinstance(tree, int):
        if any(payload):
            raise ValueError('Invalid single-symbol code.')
        return np.full(count, tree, dtype=np.int32)
    values = []
    node = tree
    for index in range(valid_bits):
        bit = (payload[index // 8] >> (7 - index % 8)) & 1
        node = node[bit]
        if isinstance(node, int):
            values.append(node)
            if len(values) > count:
                raise ValueError('Too many decoded symbols.')
            node = tree
    if node is not tree or len(values) != count or dict(Counter(values)) != frequencies:
        raise ValueError('Truncated or inconsistent Huffman stream.')
    return np.asarray(values, dtype=np.int32)
