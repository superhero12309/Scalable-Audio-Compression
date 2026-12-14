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
