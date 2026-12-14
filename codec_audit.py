"""Reproduce the codec regression on unchanged MUSAN WAVs, before and after."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import types

import numpy as np
import pandas as pd

import codec
from benchmark import machine_info, markdown_table

ROOT = Path(__file__).resolve().parent
BASELINE = '1b2140e'
METHODS = ('huffman', 'delta', 'quantized')


def load_baseline():
    source = subprocess.check_output(['git', 'show', f'{BASELINE}:codec.py'], cwd=ROOT)
    module = types.ModuleType('codec_before')
    exec(compile(source, f'{BASELINE}:codec.py', 'exec'), module.__dict__)
    return module


def layout(module, packed):
    if hasattr(module, 'compressed_layout'):
        return module.compressed_layout(packed)
    _, blocks = module.read_compressed(packed)
    fields = [module.BLOCK_HEADER.unpack_from(block) for block in blocks]
    return dict(file_header_bytes=module.HEADER.size,
                block_header_bytes=len(blocks) * module.BLOCK_HEADER.size,
                codec_metadata_bytes=0, codebook_bytes=sum(f[4] * module.FREQUENCY.size for f in fields),
                payload_bits=sum(f[5] for f in fields), padding_bits=sum(f[6] * 8 - f[5] for f in fields))


def select_manifest():
    frame = pd.read_csv(ROOT / 'data/musan/manifest.csv')
    selected = pd.concat([
        frame[frame.file_name == 'speech-us-gov-0023.wav'],
        frame[frame.category == 'speech'].nsmallest(1, 'file_size_bytes'),
        frame[frame.category == 'music'].nsmallest(2, 'file_size_bytes'),
        frame[frame.category == 'noise'].nsmallest(1, 'file_size_bytes'),
        frame[(frame.category == 'noise') & (frame.duration_group == 'very_long')].nsmallest(1, 'file_size_bytes'),
    ]).drop_duplicates('file_id').sort_values('file_name')
    if len(selected) != 6:
        raise ValueError('Prepare the original MUSAN dataset before running the audit.')
    return selected


def run(phase, out, repeats):
    out.mkdir(parents=True, exist_ok=True)
    work = out / 'work'
    work.mkdir(exist_ok=True)
    manifest_path = out / 'manifest.csv'
    if not manifest_path.exists():
        select_manifest().to_csv(manifest_path, index=False)
    manifest = pd.read_csv(manifest_path)
    for record in manifest.to_dict('records'):
        digest = hashlib.sha256((ROOT / record['file_path']).read_bytes()).hexdigest()
        if digest != record['sha256']:
            raise ValueError(f'Changed source WAV: {record["file_name"]}')
    module = load_baseline() if phase == 'before' else codec
    config = dict(baseline=BASELINE, phase=phase, repeats=repeats, workers=1,
                  execution='Sequential codec reference, including read/serialization/write; excludes warm-up and metrics',
                  block_size=16384, lossy_q=64, machine=machine_info(),
                  manifest_sha256=hashlib.sha256(manifest_path.read_bytes()).hexdigest())
    (out / f'{phase}_config.json').write_text(json.dumps(config, indent=2), encoding='utf-8')
    rows = []
    for method in METHODS:
        q = 64 if method == 'quantized' else 1
        source = ROOT / manifest.nsmallest(1, 'file_size_bytes').iloc[0].file_path
        packed, restored = work / 'trial.sac', work / 'trial.wav'
        module.compress_file(source, packed, method, q, 16384)
        module.decompress_file(packed, restored)
        for record in manifest.to_dict('records'):
            source = ROOT / record['file_path']
            original, rate = module.read_wav(source)
            for repeat in range(repeats):
                started = time.perf_counter()
                stats = module.compress_file(source, packed, method, q, 16384)
                encoding = time.perf_counter() - started
                started = time.perf_counter()
                module.decompress_file(packed, restored)
                decoding = time.perf_counter() - started
                recovered, recovered_rate = module.read_wav(restored)
                expected = original if q == 1 else (original.astype(np.int32) // q * q + q // 2)
                np.testing.assert_array_equal(recovered, expected)
                assert recovered_rate == rate
                sizes = layout(module, packed)
                actual_size = packed.stat().st_size
                assert stats['compressed_bytes'] == actual_size
                assert ((sizes['file_header_bytes'] + sizes['block_header_bytes'] +
                         sizes['codec_metadata_bytes'] + sizes['codebook_bytes']) * 8 +
                        sizes['payload_bits'] + sizes['padding_bits']) == actual_size * 8
                rows.append(dict(phase=phase, method=method, q=q, file_id=record['file_id'],
                                 repeat=repeat, original_bytes=source.stat().st_size, compressed_bytes=actual_size,
                                 compression_ratio=source.stat().st_size / actual_size,
                                 encoding_seconds=encoding, decoding_seconds=decoding,
                                 **module.quality_metrics(original, recovered), **sizes))
                pd.DataFrame(rows).to_csv(out / f'{phase}.csv', index=False)
                print(f'{phase} {method} {record["file_name"]} {repeat + 1}/{repeats}: '
                      f'{actual_size / 1e6:.3f} MB, CR={source.stat().st_size / actual_size:.3f}', flush=True)
        packed.unlink(missing_ok=True)
        restored.unlink(missing_ok=True)


def report(out):
    samples = pd.read_csv(out / 'manifest.csv').set_index('file_id')
    frames, configs = [], []
    for phase in ('before', 'after'):
        config = json.loads((out / f'{phase}_config.json').read_text(encoding='utf-8'))
        part = pd.read_csv(out / f'{phase}.csv')
        expected = {(method, file_id, repeat) for method in METHODS for file_id in samples.index
                    for repeat in range(config['repeats'])}
        actual = set(zip(part.method, part.file_id, part.repeat))
        if actual != expected or len(part) != len(expected):
            raise ValueError(f'Incomplete or duplicated measurements: {phase}')
        frames.append(part)
        configs.append(config)
    for key in ('repeats', 'block_size', 'lossy_q', 'workers', 'manifest_sha256'):
        if configs[0][key] != configs[1][key]:
            raise ValueError(f'Before/after configurations differ: {key}')
    frame = pd.concat(frames)
    means = frame.groupby(['phase', 'method', 'file_id']).mean(numeric_only=True).reset_index()
    mse_by_phase = means.pivot(index=['method', 'file_id'], columns='phase', values='mse')
    np.testing.assert_allclose(mse_by_phase.before, mse_by_phase.after, rtol=0, atol=0)
    rows = []
    for (phase, method), group in means.groupby(['phase', 'method']):
        original, compressed = group.original_bytes.sum(), group.compressed_bytes.sum()
        weights = np.array([samples.loc[key, 'frames'] * samples.loc[key, 'channels'] for key in group.file_id])
        mse = float(np.average(group.mse, weights=weights))
        # Pool signal energy/sample counts, rather than average per-file SNR in dB.
        power = sum(float(np.square(codec.read_wav(ROOT / samples.loc[key, 'file_path'])[0].astype(np.float64)).sum())
                    for key in group.file_id) / weights.sum()
        snr = (float(10 * np.log10(power / mse)) if mse and power else
               float('inf') if power else float('-inf') if mse else float('nan'))
        rows.append({'Phase': phase, 'Algorithm': method, 'Original MB': original / 1e6,
                     'Compressed MB': compressed / 1e6, 'CR': original / compressed,
                     'Encoding s': group.encoding_seconds.sum(), 'Decoding s': group.decoding_seconds.sum(),
                     'MSE': mse, 'SNR dB': snr})
    summary = pd.DataFrame(rows)
    summary['Algorithm'] = pd.Categorical(summary['Algorithm'], categories=METHODS, ordered=True)
    summary['Phase'] = pd.Categorical(summary['Phase'], categories=['before', 'after'], ordered=True)
    summary = summary.sort_values(['Algorithm', 'Phase'])
    summary.to_csv(out / 'comparison.csv', index=False)
    regression = means[means.file_id == 'speech-us-gov-0023'].copy()
    signal, _ = codec.read_wav(ROOT / samples.loc['speech-us-gov-0023', 'file_path'])
    power = float(np.mean(signal.astype(np.float64) ** 2))
    regression['snr_db'] = regression.mse.map(lambda mse: float('inf') if mse == 0 else 10 * np.log10(power / mse))
    quality_columns = ['phase', 'method', 'original_bytes', 'compressed_bytes', 'compression_ratio',
                       'encoding_seconds', 'decoding_seconds', 'mse', 'snr_db']
    columns = ['phase', 'method', 'original_bytes', 'compressed_bytes', 'compression_ratio',
               'file_header_bytes', 'block_header_bytes', 'codec_metadata_bytes', 'codebook_bytes',
               'payload_bits', 'padding_bits']
    (out / 'measurements.md').write_text(
        f'# Measured codec audit\n\n{len(samples)} unchanged MUSAN WAVs; {configs[0]["repeats"]} repetitions per method and phase. '
        'Times are sums of per-file mean wall times, one sequential worker. MB = 1,000,000 bytes. '
        'CR uses aggregate actual file sizes; MSE/SNR pool all PCM samples.\n\n' + markdown_table(summary) +
        '\n\n## Exact 19.200 MB regression\n\n' + markdown_table(regression[quality_columns]) +
        '\n\n## Component accounting for the regression WAV\n\n' + markdown_table(regression[columns]) +
        '\n\nPayload and padding are reported in bits: headers/codebooks × 8 + payload_bits + padding_bits = SAC bytes × 8. '
        'Codec settings and DPCM first samples are included in file/block headers; v2 adds an 8-byte global-codebook header.\n\n' +
        '## Cases still below CR = 1 after the change\n\n' + markdown_table(
            means[(means.phase == 'after') & (means.compression_ratio < 1)][
                ['method', 'file_id', 'original_bytes', 'compressed_bytes', 'compression_ratio', 'codebook_bytes', 'payload_bits']]) +
        '\n\nThese files save fewer payload bytes than the one remaining frequency table costs. No fallback or alternative codec is used.\n',
        encoding='utf-8')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--phase', choices=['before', 'after', 'report'], required=True)
    parser.add_argument('--output', type=Path, default=ROOT / 'results/codec_audit')
    parser.add_argument('--repeats', type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 3:
        parser.error('Use at least three measured repetitions.')
    if args.phase == 'report':
        report(args.output)
    else:
        run(args.phase, args.output, args.repeats)
