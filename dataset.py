"""Download a reproducible subset of original MUSAN WAVs, never an archive."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
from pathlib import Path
import random
import shutil
import sys
import time
import urllib.parse
import urllib.request
import wave

import pandas as pd

ROOT = Path(__file__).resolve().parent
SEED = 232
GROUPS = {'very_short': (1, 10), 'short': (10, 30), 'medium': (30, 60),
          'long': (60, 300), 'very_long': (300, 900)}
# Order expresses source preference; duplicate original MUSAN names are removed.
REPOSITORIES = ['FluidInference/musan', 'burak-ozenc/dsp-game',
                'alexwengg/musan_mini100', 'alexwengg/musan_mini50', 'alexwengg/musan_mini']


def request(url, headers=None):
    for attempt in range(4):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers={
                'User-Agent': 'CS232-MUSAN/2.0', **(headers or {})}), timeout=90)
        except Exception:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)


def duration_group(seconds):
    for name, (low, high) in GROUPS.items():
        if low <= seconds < high or (name == 'very_long' and seconds == high):
            return name
    return 'outside_target'


def wav_info(stream):
    with wave.open(stream, 'rb') as audio:
        return dict(duration_seconds=audio.getnframes() / audio.getframerate(),
                    frames=audio.getnframes(), sample_rate_hz=audio.getframerate(),
                    bit_depth=audio.getsampwidth() * 8, channels=audio.getnchannels(),
                    encoding=audio.getcomptype())


def remote_info(url):
    # A bounded Range read fetches headers, not whole candidate recordings.
    with request(url, {'Range': 'bytes=0-65535'}) as response:
        header = response.read(65536)
    return wav_info(io.BytesIO(header))


def discover(data):
    catalog_path = data / 'catalog.json'
    if catalog_path.exists():
        return json.loads(catalog_path.read_text(encoding='utf-8'))
    unique, sources = {}, []
    for repo in REPOSITORIES:
        with request(f'https://huggingface.co/api/datasets/{repo}?blobs=true') as response:
            metadata = json.load(response)
        revision = metadata['sha']
        sources.append(dict(repository=repo, revision=revision))
        for entry in metadata['siblings']:
            path = entry['rfilename']
            name = Path(path).name
            if not name.endswith('.wav') or name in unique:
                continue
            category = next((c for c in ('speech', 'music', 'noise') if name.startswith(c + '-')), None)
            if category:
                unique[name] = dict(file_name=name, category=category, repository=repo,
                                    revision=revision, repository_path=path,
                                    source=f'https://huggingface.co/datasets/{repo}/resolve/{revision}/{urllib.parse.quote(path)}',
                                    expected_sha256=entry.get('lfs', {}).get('sha256', ''))
        # Capture small attribution files without downloading dataset archives.
        for entry in metadata['siblings']:
            path = entry['rfilename']
            if Path(path).name not in ('LICENSE', 'ANNOTATIONS', 'README', 'README.md'):
                continue
            target = data / 'licenses' / repo.replace('/', '__') / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with request(f'https://huggingface.co/datasets/{repo}/resolve/{revision}/{urllib.parse.quote(path)}') as response:
                target.write_bytes(response.read())
    def probe(row):
        try:
            info = remote_info(row['source'])
            row.update(info, duration_group=duration_group(info['duration_seconds']))
        except Exception as error:
            row['probe_error'] = str(error)
        return row
    catalog = []
    with ThreadPoolExecutor(max_workers=12) as executor:
        for index, row in enumerate(executor.map(probe, sorted(unique.values(), key=lambda r: r['file_name']))):
            catalog.append(row)
            if (index + 1) % 50 == 0:
                print(f'Inspected WAV headers: {index + 1}/{len(unique)}', flush=True)
    result = dict(sources=sources, files=catalog)
    catalog_path.write_text(json.dumps(result, indent=2), encoding='utf-8')
    return result


def select_files(records, seed=SEED, per_group=50):
    rng = random.Random(seed)
    selected = []
    for group in GROUPS:
        buckets = {}
        for category in ('speech', 'music', 'noise'):
            candidates = sorted([r for r in records if r.get('duration_group') == group
                                 and r['category'] == category and r.get('bit_depth') == 16
                                 and r.get('channels') in (1, 2) and r.get('encoding') == 'NONE'],
                                key=lambda r: r['file_name'])
            rng.shuffle(candidates)
            buckets[category] = candidates
        # Round-robin selection includes every available category per group.
        chosen = []
        while len(chosen) < per_group and any(buckets.values()):
            for bucket in buckets.values():
                if bucket and len(chosen) < per_group:
                    chosen.append(bucket.pop())
        selected.extend(chosen)
    return selected


def verify_file(path, record):
    info = wav_info(str(path))
    if any(info[key] != record[key] for key in info):
        raise ValueError(f'WAV header mismatch: {path}')
    # Read every frame, detect truncated PCM without loading long WAVs in RAM.
    with wave.open(str(path), 'rb') as audio:
        size = 0
        while chunk := audio.readframes(65536):
            size += len(chunk)
    if size != info['frames'] * info['channels'] * info['bit_depth'] // 8:
        raise ValueError(f'Truncated PCM: {path}')
    with path.open('rb') as stream:
        digest = hashlib.sha256()
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return info, digest.hexdigest()


def prepare_dataset(seed=SEED, per_group=50):
    data = ROOT / 'data' / 'musan'
    data.mkdir(parents=True, exist_ok=True)
    catalog = discover(data)
    # Older catalogs may lack source hashes; query pinned metadata, never main.
    for source in catalog['sources']:
        pending = [r for r in catalog['files'] if r['repository'] == source['repository']
                   and not r.get('expected_sha256')]
        if pending:
            with request(f'https://huggingface.co/api/datasets/{source["repository"]}/revision/{source["revision"]}?blobs=true') as response:
                metadata = json.load(response)
            hashes = {r['rfilename']: r.get('lfs', {}).get('sha256', '') for r in metadata['siblings']}
            for record in pending:
                record['expected_sha256'] = hashes.get(record['repository_path'], '')
    (data / 'catalog.json').write_text(json.dumps(catalog, indent=2), encoding='utf-8')
    selection = select_files(catalog['files'], seed, per_group)
    rows, errors = [], []
    def download(record):
        path = data / record['category'] / record['file_name']
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if not path.exists():
                partial = path.with_suffix('.wav.part')
                with request(record['source']) as response, partial.open('wb') as output:
                    shutil.copyfileobj(response, output, 1024 * 1024)
                partial.replace(path)
            info, digest = verify_file(path, record)
            if record.get('expected_sha256') and digest != record['expected_sha256']:
                raise ValueError(f'SHA256 không khớp nguồn: {path}')
            return dict(record, **dict(file_id=path.stem, file_path=path.relative_to(ROOT).as_posix(),
                        file_size_bytes=path.stat().st_size, sha256=digest, dataset_kind='musan',
                        seed=seed, preparation='Original WAV bytes; no audio transformations'))
        except Exception as error:
            return dict(file_name=record['file_name'], error=str(error))
    with ThreadPoolExecutor(max_workers=6) as executor:
        for index, row in enumerate(executor.map(download, selection)):
            (errors if 'error' in row else rows).append(row)
            print(f'Download/verify {index + 1}/{len(selection)}: {row["file_name"]}', flush=True)
    manifest = pd.DataFrame(rows)
    manifest.to_csv(data / 'manifest.csv', index=False)
    total = sum(r['file_size_bytes'] for r in rows)
    counts = Counter(r['duration_group'] for r in rows)
    missing = {group: per_group - counts[group] for group in GROUPS if counts[group] < per_group}
    report = dict(seed=seed, repositories=catalog['sources'], file_count=len(rows), total_bytes=total,
                  target_bytes=[1_000_000_000, 2_000_000_000], size_target_met=1e9 <= total <= 2e9,
                  group_counts=dict(counts), group_shortfalls=missing,
                  category_counts=dict(Counter(r['category'] for r in rows)), download_errors=errors,
                  header_probe_errors=[r for r in catalog['files'] if 'probe_error' in r],
                  boundaries='[1,10), [10,30), [30,60), [60,300), [300,900] seconds',
                  policy='Never concatenate, crop, resample, upsample, or pad to meet targets.')
    (data / 'report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    lines = ['# Báo cáo chuẩn bị dataset MUSAN', f'Seed: {seed}. Số WAV gốc: {len(rows)}. Dung lượng: {total / 1e9:.3f} GB.',
             '| Nhóm thời lượng | Mục tiêu | Đã xác minh | Còn thiếu |', '| --- | ---: | ---: | ---: |']
    lines += [f'| {g} | {per_group} | {counts[g]} | {max(0, per_group-counts[g])} |' for g in GROUPS]
    lines += [f'Phân loại: {dict(Counter(r["category"] for r in rows))}.',
              'Mục tiêu dung lượng 1–2 GB: ' + ('đã đạt.' if report['size_target_met'] else 'chưa đạt với nguồn file gốc và quota hiện có.'),
              'Xem report.json để biết lỗi và catalog.json để xem header ứng viên. Không biến đổi audio để bù nhóm thiếu.',
              'Các khoảng: [1,10), [10,30), [30,60), [60,300), [300,900] giây. Một số nhóm ngắn chỉ có Noise; phân bố theo nguồn sẵn có.',
              'Mẫu PCM, thời lượng, sample rate và số kênh được giữ nguyên. SHA256 đối chiếu metadata LFS của nguồn khi có.']
    (data / 'report.md').write_text('\n\n'.join(lines) + '\n', encoding='utf-8')
    print('\n'.join(lines), flush=True)
    if errors:
        raise RuntimeError('Some selected downloads failed; rerun to resume. See report.json.')
    return manifest


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=int, default=SEED)
    parser.add_argument('--per-group', type=int, default=50)
    args = parser.parse_args()
    if args.per_group < 1:
        parser.error('--per-group must be positive')
    prepare_dataset(args.seed, args.per_group)
