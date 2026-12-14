# Scalable Audio Compression System

CS232 project: four transparent Huffman-based PCM codecs, a shared CPU process
pool, FCFS/SRPT scheduling, FastAPI, Gradio, and reproducible experiments.

Requires Python 3.10+ on Windows or Linux. No GPU or external services.

```sh
pip install -r requirements.txt
pytest -v
```

## Development phases

1. Initialized repository and pinned the dependencies available in this environment.
2. WAV and deterministic Huffman coding: pending.
3. Delta and quantization: pending.
4. Independent binary container: pending.
5. Shared worker pool and scheduling: pending.
6. API and demo: pending.
7. Dataset and experiments: pending.
8. End-to-end validation and measured results: pending.

Dataset WAVs, generated downloads, virtual environments and secrets are excluded
from Git. There is currently no configured GitHub remote.

## WAV and Huffman (phase 2)

`codec.py` reads/writes interleaved mono/stereo PCM16 with `wave` and NumPy.
Unsupported or truncated WAVs fail clearly. Huffman uses a sorted frequency
heap with serial tie breakers, iterative tree traversal, integer codes and
MSB-first packed bytes. A single symbol uses code 0 of length 1. The decoder
checks symbol counts, frequencies, valid bits and zero padding. Nine tests pass.

## Compression methods and metrics (phase 3)

All four methods share one Huffman implementation. `delta` stores the first
sample then int32 differences. `quantized` uses floor division (including
negative PCM); reconstruction is `Q*q + Q//2`. `quantized_delta` differences
quantized symbols, preventing accumulated error. Q=1 is exact for every method.
Supported Q: 1, 4, 16, 64, 256, 1024, 4096, 8192. Lossless modes require Q=1.
Quality metrics use float64; exact nonzero signals have infinite SNR, silent
exact reconstruction has undefined/NaN SNR, and erroneous silence has -inf SNR.
Empty PCM has MSE 0 and accuracy 100%. 42 tests pass.

## SAC binary format (phase 4)

All integers are little endian, no pickle. Container header `<4sBIBBQBIII>`:
magic SAC1, version u8=1, rate u32, depth u8=16, channels u8, frames u64,
method u8 (index in METHODS), block samples u32, total blocks u32, Q u32.
Each block header `<BIIiIIII>`: channel u8, block ID u32, original sample
count u32, initial symbol i32, unique symbols u32, valid bits u32, payload
bytes u32, CRC32 u32. Followed by sorted (symbol i32, frequency u32) entries
and MSB-first payload with zero padding. CRC32 covers frequency table and
payload; structural validation covers headers. CRC is error detection, not
cryptographic authentication. For delta, symbol count is sample count minus
one; otherwise it equals sample count. IDs are zero based. Empty audio has no
blocks. The container preserves rate, channels and frames. Size metrics include
headers, frequency tables and padding. 67 tests pass, including independent
reopening, shuffled block assembly, stereo, empty WAV and damaged files.

## Shared scheduling (phase 5)

One condition-locked scheduler serves all requests through one spawn-based
ProcessPoolExecutor. At most `workers` futures exist at once. FCFS selects
earliest arrivals with pending blocks. SRPT minimizes incomplete samples
(pending plus running), with arrival/sequence tie breakers. This is a
block-boundary SRPT approximation on multiple workers, not optimal preemptive
single-CPU SRPT. Estimates use 100,000 samples/s initially; this fixed scale
does not affect ordering and does not use future completion times. Running
blocks are never interrupted. Worker slots are logical dispatch lanes;
events additionally record actual process PIDs and execution timestamps.
Pool startup and IPC are excluded from block execution spans but included
in end-to-end response. Arrival is captured before input preparation; burst
registration is atomic. Settings change only while idle. Close drains work.
72 tests pass, including actual concurrent requests and deterministic virtual
policy tests (8.5 FCFS / 6.0 SRPT), which are not benchmark measurements.

## API and Gradio (phase 6)

```sh
python app.py
```

Open http://127.0.0.1:8000/ui/ (demo) or /docs (interactive API).
POST `/api/compress`: multipart file, method, q, block_size; returns request ID
with HTTP 202. POST `/api/decompress`: multipart SAC file. GET
`/api/requests/{id}`: progress; GET `/api/requests/{id}/result`: download;
GET `/api/system`: requests, worker slots and measured execution events.
Invalid uploads return 400, unknown IDs 404, unfinished downloads 409.

Both UI tabs submit to the same scheduler as the API. Gradio listeners allow
concurrent callers explicitly; global queue default concurrency is 32. The
system demo atomically registers bursts, or paces actual arrivals at the
chosen interval. Waiting for arrivals is not simulated processing time.
A generator streams actual progress; the timeline uses worker timestamps.
Audio metrics use full WAV and full SAC sizes; times shown here are end-to-end
encoding/decoding request responses, including queueing. Files are UUID-named.
The demo is intended for trusted local use; history/uploads persist in outputs
until manually cleaned while the server is stopped. 74 tests pass.

## Dataset and experiments (phase 7)

```sh
python benchmark.py --experiment all --quick --output results/quick
python benchmark.py --dataset public --prepare-only
python benchmark.py --experiment all --dataset public
python benchmark.py --experiment lossless
python benchmark.py --experiment lossy
python benchmark.py --experiment parallel
python benchmark.py --experiment scheduling
python benchmark.py --experiment all
```

The default dataset is explicitly synthetic, with a fixed seed. Full mode
creates 30 files (10/category), 10-19 seconds at 44.1 kHz, including three
stereo fixtures. Quick mode uses three 0.3-second synthetic files and fewer
configurations to verify the whole pipeline. Use separate output directories
for quick, full, public and synthetic results. A conflicting existing output
mode is rejected. `--manifest path.csv` accepts prepared user data. All
configurations run at least three times and warm the process pool separately.

Public preparation downloads only 10 digit utterances, 10 ESC-10 clips and
10 isolated piano notes, not entire datasets. Sources and usage rights:

- [FSDD](https://github.com/Jakobovski/free-spoken-digit-dataset):
  CC BY-SA 4.0, Zohar Jackson and contributors; pinned Git revision in code.
- [ESC-50 / ESC-10](https://github.com/karolpiczak/ESC-50): only rows marked
  esc10 are selected (CC BY 3.0); retain the repository LICENSE for original
  Freesound attribution. Pinned Git revision in code.
- [University of Iowa MIS](https://theremin.music.uiowa.edu/mis.html):
  Lawrence Fritts, permission to use recordings in any project without
  restrictions; no standardized CC/SPDX license is asserted. Piano AIFF PCM
  is converted to WAV offline without an audio codec dependency.

Preparation averages channels to mono, linearly interpolates to 44.1 kHz,
then repeats/crops source clips to the target duration. The last item in each
category becomes a stereo validation fixture with a shifted right channel.
These are **prepared derivatives**, not natural continuous 10-19-second
recordings; piano notes are not complete songs. These transformations happen
only in dataset preparation, never during compression. Manifest CSVs contain
source URLs, rights, transformations and SHA256 checksums. Download errors
are reported, with no silent replacement by synthetic data.

Full lossless/lossy experiments measure all files. Parallel mode evaluates
1/2/4/8 workers and 1024/4096/16384/65536-sample blocks. Scheduling evaluates
1/2/4/8/16/32 requests, burst and dynamic traces, FCFS and SRPT, at two workers
and 4096-sample blocks. Its derived short/medium/long fixtures are 5/20/120 s
at 8 kHz (prepared offline to keep CPU/RAM costs manageable). Both policies
receive the same fixed trace. Actual arrivals and per-block execution events
are exported; no simulated processing delays enter measurements.

CSV rows retain individual repetitions. Results include quality, metadata
cost, symbol entropy/unique counts, wall times, worker times, speedup,
efficiency, per-request response and P95. Figures use PNG (220 dpi) and SVG;
waveform and Gantt previews use PNG. Hardware, OS, versions and seed are in
config.json. The summary is generated from measured CSVs. Quick results are
available in results/quick and are smoke tests, not scalability claims.
77 tests pass; the full benchmark will be recorded in phase 8.
