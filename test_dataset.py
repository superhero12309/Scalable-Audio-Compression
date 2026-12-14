"""Kiểm tra lựa chọn dữ liệu và bảo toàn WAV, không tải mạng khi chạy test."""
import hashlib
import io

import numpy as np
import pandas as pd
import pytest

from codec import write_wav
from dataset import duration_group, select_files, verify_file, wav_info
from benchmark import scheduling_workload


@pytest.mark.parametrize('seconds,group', [(0.9, 'outside_target'), (1, 'very_short'),
    (9.999, 'very_short'), (10, 'short'), (30, 'medium'), (60, 'long'),
    (300, 'very_long'), (900, 'very_long'), (900.01, 'outside_target')])
def test_duration_boundaries(seconds, group):
    assert duration_group(seconds) == group


def test_selection_reproducible_and_balanced():
    rows = [dict(file_name=f'{category}-{i}.wav', category=category,
                 duration_group='long', bit_depth=16, channels=1, encoding='NONE')
            for category in ('speech', 'music', 'noise') for i in range(80)]
    chosen = select_files(rows)
    assert chosen == select_files(list(reversed(rows)))
    assert chosen != select_files(rows, seed=233)
    assert len(chosen) == len({r['file_name'] for r in chosen}) == 50
    assert {r['category'] for r in chosen} == {'speech', 'music', 'noise'}


def test_missing_group_is_not_synthesized():
    assert select_files([]) == []


def test_verify_preserves_original_bytes_and_detects_truncation(tmp_path):
    path = tmp_path / 'original.wav'
    write_wav(path, np.arange(8000, dtype=np.int16).reshape(-1, 2), 8000)
    before = path.read_bytes()
    record = wav_info(io.BytesIO(before))
    info, digest = verify_file(path, record)
    assert info['channels'] == 2
    assert digest == hashlib.sha256(before).hexdigest()
    assert path.read_bytes() == before
    path.write_bytes(before[:-10])
    with pytest.raises(ValueError, match='Truncated'):
        verify_file(path, record)


def test_scheduling_uses_original_paths_and_both_extremes():
    manifest = pd.DataFrame([
        dict(file_id='short', file_path='data/musan/noise/short.wav', duration_group='very_short'),
        dict(file_id='long', file_path='data/musan/speech/long.wav', duration_group='very_long')])
    workload = scheduling_workload(manifest)
    assert [group for _, group in workload] == ['very_long', 'very_short']
    assert workload[0][0].name == 'long.wav'
    with pytest.raises(ValueError):
        scheduling_workload(manifest.iloc[:1])
