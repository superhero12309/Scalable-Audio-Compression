"""PCM16 WAV, Delta and quantization with one ordinary Huffman model per file."""
from __future__ import annotations

from collections import Counter
import heapq
import struct
import zlib
from pathlib import Path
import wave

import numpy as np

METHODS = ('huffman', 'delta', 'quantized', 'quantized_delta')
QUANTIZATION_STEPS = (1, 4, 16, 64, 256, 1024, 4096, 8192)
BLOCK_SIZES = (1024, 4096, 16384, 65536)
HEADER = struct.Struct('<4sBIBBQBIII')
BLOCK_HEADER = struct.Struct('<BIIiIIII')
FREQUENCY = struct.Struct('<iI')
CODEBOOK_HEADER = struct.Struct('<II')  # Unique symbol count and frequency-table CRC32.
SHARED_CODEBOOK = 1 << 31


def validate_parameters(method: str, q: int, block_size: int) -> None:
    if method not in METHODS:
        raise ValueError(f'Method must be one of {METHODS}.')
    if q not in QUANTIZATION_STEPS or (method in METHODS[:2] and q != 1):
        raise ValueError('Invalid Q; lossless methods require Q=1.')
    if block_size not in BLOCK_SIZES:
        raise ValueError(f'Block size must be one of {BLOCK_SIZES}.')


def transform(samples: np.ndarray, method: str, q: int) -> tuple[int, np.ndarray]:
    """Quantize before differencing, using int32 to avoid PCM16 overflow."""
    validate_parameters(method, q, 1024)
    values = np.asarray(samples, dtype=np.int32)
    if method.startswith('quantized'):
        values = values // q
    if method in ('delta', 'quantized_delta'):
        return (int(values[0]), np.diff(values)) if len(values) else (0, values)
    return 0, values


def inverse_transform(initial: int, symbols: np.ndarray, method: str,
                      q: int, count: int) -> np.ndarray:
    """Restore one channel block; clip only the dequantized reconstruction."""
    validate_parameters(method, q, 1024)
    values = np.asarray(symbols, dtype=np.int64)
    if method in ('delta', 'quantized_delta') and count:
        values = np.r_[initial, initial + np.cumsum(values)]
    if len(values) != count:
        raise ValueError('Invalid reconstructed sample count.')
    lower, upper = (-32768 // q, 32767 // q) if method.startswith('quantized') else (-32768, 32767)
    if np.any(values < lower) or np.any(values > upper):
        raise ValueError('Decoded samples outside the valid PCM/quantized range.')
    if method.startswith('quantized'):
        values = values * q + q // 2
    return np.clip(values, -32768, 32767).astype(np.int16)


def quality_metrics(original: np.ndarray, recovered: np.ndarray) -> dict:
    """PCM quality in float64; silence with zero error has undefined (NaN) SNR."""
    if original.shape != recovered.shape:
        raise ValueError('Audio shapes must match.')
    if not original.size:
        return dict(mse=0.0, snr_db=float('nan'), accuracy_pct=100.0, exact_match=True)
    signal = original.astype(np.float64)
    error = signal - recovered.astype(np.float64)
    mse = float(np.mean(error ** 2))
    power = float(np.mean(signal ** 2))
    snr = (10 * np.log10(power / mse) if mse and power else
           float('inf') if power else float('-inf') if mse else float('nan'))
    return dict(mse=mse, snr_db=float(snr),
                accuracy_pct=float(np.mean(original == recovered) * 100),
                exact_match=bool(np.array_equal(original, recovered)))


def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    """Read PCM16 WAV as (frames, channels), preserving the sampling rate."""
    try:
        with wave.open(str(path), 'rb') as audio:
            if audio.getsampwidth() != 2 or audio.getnchannels() not in (1, 2) or audio.getcomptype() != 'NONE':
                raise ValueError('Expected uncompressed PCM signed 16-bit WAV, mono or stereo.')
            frames, channels, rate = audio.getnframes(), audio.getnchannels(), audio.getframerate()
            if not 1 <= rate <= 768000:
                raise ValueError('Supported WAV sample rates are 1-768000 Hz.')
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
    bits, payload = pack_codes(values, codes)
    return frequencies, bits, payload


def pack_codes(values, codes):
    """Pack ordinary heap/DFS Huffman codes MSB first, not bytes per bit."""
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
    return valid_bits, bytes(payload)


def huffman_decode(frequencies: dict[int, int], valid_bits: int,
                   payload: bytes, count: int) -> np.ndarray:
    """Reconstruct the tree using frequencies and reject malformed bitstreams."""
    if count < 0 or sum(frequencies.values()) != count or valid_bits < 0:
        raise ValueError('Invalid Huffman symbol count.')
    tree = huffman_tree(frequencies)
    codes = huffman_codes(tree)
    if valid_bits != sum(frequencies[s] * codes[s][1] for s in frequencies):
        raise ValueError('Invalid Huffman bit length.')
    values = decode_with_tree(tree, valid_bits, payload, count)
    if dict(Counter(map(int, values))) != frequencies:
        raise ValueError('Inconsistent Huffman frequencies.')
    return values


def decode_with_tree(tree, valid_bits, payload, count):
    """Decode a block using the file tree already built in the parent process."""
    if count < 0 or valid_bits < 0 or len(payload) != (valid_bits + 7) // 8:
        raise ValueError('Invalid Huffman payload length.')
    if valid_bits % 8 and payload[-1] & ((1 << (8 - valid_bits % 8)) - 1):
        raise ValueError('Nonzero padding bits.')
    if tree is None:
        if count or valid_bits:
            raise ValueError('Missing Huffman tree.')
        return np.empty(0, dtype=np.int32)
    if isinstance(tree, int):
        if valid_bits != count or any(payload):
            raise ValueError('Invalid single-symbol code.')
        return np.full(count, tree, dtype=np.int32)
    values = []
    node = tree
    remaining = valid_bits
    for byte in payload:
        width = min(8, remaining)
        for shift in range(7, 7 - width, -1):
            node = node[(byte >> shift) & 1]
            if isinstance(node, int):
                values.append(node)
                if len(values) > count:
                    raise ValueError('Too many decoded symbols.')
                node = tree
        remaining -= width
    if node is not tree or len(values) != count:
        raise ValueError('Truncated or inconsistent Huffman stream.')
    return np.asarray(values, dtype=np.int32)


def encode_block(samples: np.ndarray, channel: int, block_id: int,
                 method: str, q: int, codes: dict | None = None) -> bytes:
    """Serialize a channel block; file jobs supply the shared Huffman codebook."""
    initial, symbols = transform(samples, method, q)
    if codes is None:
        # Retained for SAC v1 reference/compatibility; file jobs always supply codes.
        frequencies, bits, payload = huffman_encode(symbols)
        table = b''.join(FREQUENCY.pack(s, f) for s, f in sorted(frequencies.items()))
        field = len(frequencies)
    else:
        bits, payload = pack_codes(symbols, codes)
        table, field = b'', SHARED_CODEBOOK
    body = table + payload
    return BLOCK_HEADER.pack(channel, block_id, len(samples), initial,
                             field, bits, len(payload), zlib.crc32(body)) + body


def decode_block(block: bytes, method: str, q: int, tree=None) -> tuple[int, int, np.ndarray]:
    """Validate and decode a serialized block; no original audio is needed."""
    if len(block) < BLOCK_HEADER.size:
        raise ValueError('Truncated block header.')
    channel, block_id, count, initial, unique, bits, size, checksum = BLOCK_HEADER.unpack_from(block)
    body = block[BLOCK_HEADER.size:]
    symbol_count = count - 1 if method in ('delta', 'quantized_delta') and count else count
    if unique == SHARED_CODEBOOK:
        if len(body) != size or zlib.crc32(body) != checksum:
            raise ValueError('Invalid block length or checksum.')
        symbols = decode_with_tree(tree, bits, body, symbol_count)
        return channel, block_id, inverse_transform(initial, symbols, method, q, count)
    if len(body) != unique * FREQUENCY.size + size or zlib.crc32(body) != checksum:
        raise ValueError('Invalid block length or checksum.')
    frequencies = {}
    for index in range(unique):
        symbol, frequency = FREQUENCY.unpack_from(body, index * FREQUENCY.size)
        if symbol in frequencies:
            raise ValueError('Duplicate Huffman symbol.')
        frequencies[symbol] = frequency
    symbols = huffman_decode(frequencies, bits, body[unique * FREQUENCY.size:], symbol_count)
    return channel, block_id, inverse_transform(initial, symbols, method, q, count)


def compression_jobs(path: str | Path, method: str = 'delta', q: int = 1,
                     block_size: int = 16384) -> tuple[dict, list[tuple]]:
    validate_parameters(method, q, block_size)
    samples, rate = read_wav(path)
    frames, channels = samples.shape
    jobs = [(samples[start:start + block_size, channel].copy(), channel, start // block_size, method, q)
            for channel in range(channels) for start in range(0, frames, block_size)]
    metadata = dict(rate=rate, channels=channels, frames=frames, method=method,
                    q=q, block_size=block_size, blocks=len(jobs))
    frequencies = Counter()
    for samples, _, _, _, _ in jobs:
        _, symbols = transform(samples, method, q)
        frequencies.update(map(int, symbols))
    # One model per file, with the same sorted-symbol/heap tie rule as SAC v1.
    metadata['frequencies'] = dict(frequencies)
    codes = huffman_codes(huffman_tree(metadata['frequencies']))
    jobs = [(*job, codes) for job in jobs]
    return metadata, jobs


def assemble_compressed(metadata: dict, blocks: list[bytes], output: str | Path) -> dict:
    """Assemble in channel/block order, including every byte in size metrics."""
    if len(blocks) != metadata['blocks']:
        raise ValueError('Missing compressed blocks.')
    blocks = sorted(blocks, key=lambda b: BLOCK_HEADER.unpack_from(b)[:2])
    version = 2 if 'frequencies' in metadata else 1
    header = HEADER.pack(b'SAC1', version, metadata['rate'], 16, metadata['channels'],
                         metadata['frames'], METHODS.index(metadata['method']),
                         metadata['block_size'], metadata['blocks'], metadata['q'])
    table = b''
    if version == 2:
        frequencies = metadata['frequencies']
        table = b''.join(FREQUENCY.pack(s, f) for s, f in sorted(frequencies.items()))
        table = CODEBOOK_HEADER.pack(len(frequencies), zlib.crc32(table)) + table
    Path(output).write_bytes(header + table + b''.join(blocks))
    payload_bytes = sum(BLOCK_HEADER.unpack_from(block)[6] for block in blocks)
    size = Path(output).stat().st_size
    return dict(compressed_bytes=size, payload_bytes=payload_bytes, metadata_bytes=size - payload_bytes)


def read_compressed(path: str | Path) -> tuple[dict, list[bytes]]:
    """Parse bounded block lengths and validate IDs, counts and container layout."""
    raw = Path(path).read_bytes()
    if len(raw) < HEADER.size:
        raise ValueError('Truncated SAC header.')
    magic, version, rate, depth, channels, frames, method_id, block_size, count, q = HEADER.unpack_from(raw)
    if magic != b'SAC1' or version not in (1, 2) or depth != 16 or channels not in (1, 2) or not 1 <= rate <= 768000 or method_id >= len(METHODS):
        raise ValueError('Unsupported SAC header.')
    method = METHODS[method_id]
    validate_parameters(method, q, block_size)
    blocks_per_channel = (frames + block_size - 1) // block_size
    if count != channels * blocks_per_channel or count > (len(raw) - HEADER.size) // BLOCK_HEADER.size:
        raise ValueError('Invalid block count.')
    offset = HEADER.size
    frequencies, tree, expected_bits = {}, None, None
    if version == 2:
        if offset + CODEBOOK_HEADER.size > len(raw):
            raise ValueError('Truncated shared codebook header.')
        unique, checksum = CODEBOOK_HEADER.unpack_from(raw, offset)
        offset += CODEBOOK_HEADER.size
        expected_symbols = frames * channels - (count if method in ('delta', 'quantized_delta') else 0)
        if unique > min(expected_symbols, 131071):
            raise ValueError('Invalid shared symbol count.')
        end = offset + unique * FREQUENCY.size
        if end > len(raw) or zlib.crc32(raw[offset:end]) != checksum:
            raise ValueError('Invalid shared codebook length or checksum.')
        for index in range(unique):
            symbol, frequency = FREQUENCY.unpack_from(raw, offset + index * FREQUENCY.size)
            if symbol in frequencies or frequency <= 0 or not -65535 <= symbol <= 65535:
                raise ValueError('Invalid shared Huffman frequencies.')
            frequencies[symbol] = frequency
        if sum(frequencies.values()) != expected_symbols:
            raise ValueError('Invalid shared Huffman symbol total.')
        offset = end
        tree = huffman_tree(frequencies)
        codes = huffman_codes(tree)
        expected_bits = sum(frequency * codes[symbol][1] for symbol, frequency in frequencies.items())
    blocks, seen = [], set()
    actual_bits = 0
    for _ in range(count):
        if offset + BLOCK_HEADER.size > len(raw):
            raise ValueError('Truncated SAC block.')
        channel, block_id, samples, _, unique, bits, size, _ = BLOCK_HEADER.unpack_from(raw, offset)
        if channel >= channels or block_id >= blocks_per_channel or (channel, block_id) in seen:
            raise ValueError('Invalid or duplicate block ID.')
        expected = min(block_size, frames - block_id * block_size)
        shared = version == 2 and unique == SHARED_CODEBOOK
        if (samples != expected or size != (bits + 7) // 8 or
                (version == 2 and not shared) or
                (not shared and (unique > samples or bits > samples * max(1, unique)))):
            raise ValueError('Invalid block dimensions.')
        end = offset + BLOCK_HEADER.size + (0 if shared else unique * FREQUENCY.size) + size
        if end > len(raw):
            raise ValueError('Truncated SAC payload.')
        blocks.append(raw[offset:end])
        seen.add((channel, block_id))
        offset = end
        actual_bits += bits
    if offset != len(raw):
        raise ValueError('Unexpected trailing SAC data.')
    if expected_bits is not None and actual_bits != expected_bits:
        raise ValueError('Invalid total Huffman payload bits.')
    metadata = dict(rate=rate, channels=channels, frames=frames, method=method,
                    q=q, block_size=block_size, blocks=count, version=version, tree=tree)
    if version == 2:
        metadata['frequencies'] = frequencies
    return metadata, blocks


def compressed_layout(path: str | Path) -> dict:
    """Account for all bytes and padding without rounding mixed final bytes twice."""
    metadata, blocks = read_compressed(path)
    fields = [BLOCK_HEADER.unpack_from(block) for block in blocks]
    shared = metadata['version'] == 2
    result = dict(file_header_bytes=HEADER.size, block_header_bytes=len(blocks) * BLOCK_HEADER.size,
                  codec_metadata_bytes=CODEBOOK_HEADER.size if shared else 0,
                  codebook_bytes=(len(metadata['frequencies']) * FREQUENCY.size if shared
                                  else sum(f[4] * FREQUENCY.size for f in fields)),
                  payload_bits=sum(f[5] for f in fields), padding_bits=sum(f[6] * 8 - f[5] for f in fields))
    assert ((result['file_header_bytes'] + result['block_header_bytes'] + result['codec_metadata_bytes'] +
             result['codebook_bytes']) * 8 + result['payload_bits'] + result['padding_bits']) == Path(path).stat().st_size * 8
    return result


def assemble_wav(metadata: dict, blocks: list[tuple], output: str | Path) -> None:
    """Place blocks by IDs, independent of worker completion order."""
    samples = np.empty((metadata['frames'], metadata['channels']), dtype=np.int16)
    seen = set()
    for channel, block_id, values in blocks:
        start = block_id * metadata['block_size']
        expected = min(metadata['block_size'], metadata['frames'] - start)
        if (channel, block_id) in seen or not 0 <= channel < metadata['channels'] or start < 0 or expected <= 0 or len(values) != expected:
            raise ValueError('Invalid reconstructed block.')
        samples[start:start + len(values), channel] = values
        seen.add((channel, block_id))
    if len(seen) != metadata['blocks']:
        raise ValueError('Missing reconstructed blocks.')
    write_wav(output, samples, metadata['rate'])


def compress_file(source: str | Path, output: str | Path, method: str = 'delta',
                  q: int = 1, block_size: int = 16384) -> dict:
    """Sequential reference path; the server uses the shared scheduler instead."""
    metadata, jobs = compression_jobs(source, method, q, block_size)
    return assemble_compressed(metadata, [encode_block(*job) for job in jobs], output)


def decompress_file(source: str | Path, output: str | Path) -> None:
    metadata, blocks = read_compressed(source)
    assemble_wav(metadata, [decode_block(block, metadata['method'], metadata['q'], metadata.get('tree'))
                            for block in blocks], output)
