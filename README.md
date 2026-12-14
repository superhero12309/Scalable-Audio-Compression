# Scalable Audio Compression System

A CS232 project: four audio codecs built from scratch, independently decodable
blocks, shared CPU processes, FCFS/SRPT scheduling, FastAPI, Gradio and measured
experiments. Python 3.10/3.11; Windows and Linux; CPU only.

## 1. Overview and problem

Study how prediction, quantization, block size, CPU parallelism and request
ordering affect compression and response time. The implementation favors
readable algorithms for a course presentation. No existing audio codec or
Huffman library performs project compression. No database, GPU or external
queue is required. Per-block frequency tables can make SAC larger than WAV.

## 2. Installation

```sh
python -m venv .venv
```

Activate `.venv\Scripts\activate` on Windows or `source .venv/bin/activate`
on Linux, then:

```sh
pip install -r requirements.txt
pytest -v
python app.py
```

Open **http://127.0.0.1:8000/ui/**; API docs: http://127.0.0.1:8000/docs.
Stop with Ctrl+C. Dependency pins match the validated Python 3.10 environment.
Newer Python versions may require compatible dependency updates.

## 3. Input and output

Input: uncompressed **WAV PCM signed 16-bit**, mono or stereo. Unsupported
encodings, bit depths and channels produce clear errors. Output: `.sac`;
reconstructed output: PCM16 WAV. SAC decoding needs no original WAV.

## 4. Audio representation

`wave` reads/writes headers; NumPy stores `(frames, channels)` arrays.
The codec preserves rate, depth, channels, channel order and frame count.
Stereo channels compress independently and are reassembled interleaved.
No resampling or channel conversion occurs inside the codec. Ancillary WAV
chunks are not retained: lossless means exact PCM and audio parameters,
not necessarily byte-identical WAV containers. Empty WAV is supported.

## 5. Four compression methods

| ID / value | Pipeline | Reconstruction |
| --- | --- | --- |
| 0 / `huffman` | PCM → Huffman | Exact |
| 1 / `delta` | PCM → delta → Huffman | Exact |
| 2 / `quantized` | PCM → quantize → Huffman | Lossy for Q > 1 |
| 3 / `quantized_delta` | PCM → quantize → delta → Huffman | Same PCM as `quantized` at the same Q |

All share one Huffman implementation. Lossless modes require Q=1. Allowed Q:
**1, 4, 16, 64, 256, 1024, 4096, 8192**. All methods are exact at Q=1.
Neither delta variant is assumed to outperform its baseline.

## 6. Compression pipeline

```mermaid
flowchart LR
    A[PCM16 WAV] --> B[Split channels and blocks]
    B --> C[Optional floor quantization]
    C --> D[Optional delta and initial symbol]
    D --> E[Huffman tree and bit packing]
    E --> F[SAC header and blocks]
```

## 7. Huffman coding

Count integer symbols, insert leaves sorted by symbol into `heapq`, and use
serial numbers to break equal-frequency ties. Repeatedly merge the two lightest
nodes. Iterative traversal assigns left=0 and right=1. Integer codes and code
lengths drive real MSB-first bit packing; no text bitstrings or pickle.
A single symbol uses one-bit code 0; empty input has no payload.

Decoding rebuilds the same tree from sorted frequencies and validates counts,
frequencies, valid bit length and zero padding. The example
`[1000, 1002, 1004, 1006, 1004, 1002]` uses 12 payload bits and round-trips
exactly. Tree construction costs O(k log k), for k distinct symbols;
encoding/decoding costs O(n+B), where B is encoded bit length.

## 8. Delta encoding

Store `initial=x[0]` per block and encode `d[i]=x[i]-x[i-1]`. Use int32 for
differences: `32767-(-32768)=65535`. Reconstruction uses an int64 prefix sum
and validates sample range. The example stores initial 1000 and residual
`[2,2,2,-2,-2]`. Prediction restarts independently in every channel block.

## 9. Uniform quantization

`q[i]=floor(x[i]/Q)`; `x_hat[i]=Q*q[i]+floor(Q/2)`.
NumPy floor division handles negatives: at Q=4, -1 maps to -1 then reconstructs
to -2; -5 maps to -2 then reconstructs to -6. Restore safely to int16.
Quantize **before** delta so quantized symbols recover exactly without
accumulated error. Every lossy experiment compares the two methods sample by
sample at the same Q.

## 10. SAC binary format

Little endian, version 1. Container header **`<4sBIBBQBIII`**, 32 bytes:

| Field | Type |
| --- | --- |
| Magic SAC1 | 4 bytes |
| Version = 1 | u8 |
| Sample rate in Hz | u32 |
| Bit depth = 16 | u8 |
| Channels = 1 or 2 | u8 |
| Frame count per channel | u64 |
| Method ID | u8 |
| Samples per block | u32 |
| Total channel-block count | u32 |
| Q | u32 |

Block header **`<BIIiIIII`**, 29 bytes:

| Field | Type |
| --- | --- |
| Channel ID | u8 |
| Block ID within channel | u32 |
| Original sample count | u32 |
| Initial PCM/quantized symbol, 0 if unused | i32 |
| Unique symbol count | u32 |
| Valid bit length | u32 |
| Payload byte length | u32 |
| CRC32 of frequency table plus payload | u32 |

Then sorted `(symbol i32, frequency u32)` entries (`<iI`, 8 bytes each), then
packed bytes. Padding occupies low bits of the last byte. Delta symbol count
is sample count minus one, otherwise it equals sample count. IDs start at zero.
Writer order is channel then block. Empty audio has no blocks. Each block is
independently decodable using container method/Q plus its own data.

Reader validates dimensions, duplicate IDs, truncation, trailing data,
checksums, bit counts, symbol frequencies and reconstructed range. Rate must
be 1–768000 Hz. CRC is body error detection, not authentication; it does not
cover container headers. Compressed size includes every header, table and
padding byte. Metadata bytes = complete SAC bytes minus payload bytes.

## 11. Decompression pipeline

```mermaid
flowchart LR
    A[SAC alone] --> B[Validate and parse blocks]
    B --> C[Rebuild Huffman trees and decode bits]
    C --> D[Optional prefix sum with initial symbol]
    D --> E[Optional dequantization]
    E --> F[Place by block and channel IDs]
    F --> G[Interleaved PCM16 WAV]
```

## 12. Shared system architecture

```mermaid
flowchart LR
    U[Multiple users] --> API[FastAPI and Gradio]
    API --> P[Validate and partition input]
    P --> Q[Shared request queue]
    Q --> S[FCFS or SRPT scheduler]
    S --> W[One ProcessPoolExecutor]
    W --> A[Ordered file assembly]
    A --> R[Status and download]
```

FastAPI lifespan creates one scheduler. API endpoints and both processing
tabs share it. A condition lock protects registration, priorities, future
completion, slots, request state and snapshots. UUID output names isolate
callers. Arrival is captured before input preparation; preparation precedes
queue registration, and burst registration is atomic. Close drains work.

## 13. Block-based parallel processing

Block sizes: **1024,4096,16384,65536 samples per channel**. Workers: **1,2,4,8**.
Each block owns a codebook and optional initial value. At most `workers`
futures exist, avoiding an executor backlog that bypasses scheduling.
Logical slots and actual PIDs are tracked separately. IDs preserve output
ordering. One spawn-based pool serves all requests; no nested pools.
Top-level worker functions and main guards support Windows.

```mermaid
flowchart TD
    A[Stereo WAV] --> L[Left blocks L0 L1 L2]
    A --> R[Right blocks R0 R1 R2]
    L --> S[Request-selected dispatch]
    R --> S
    S --> W1[CPU worker]
    S --> W2[CPU worker]
    W1 --> O[Collect independently completed blocks]
    W2 --> O
    O --> F[Sort SAC blocks or interleave PCM]
```

## 14. FCFS and SRPT scheduling

FCFS selects the earliest arrival with pending blocks. Once all its blocks
are dispatched, later requests may use free slots while running work finishes.
SRPT selects the request with the fewest **incomplete samples**, including
pending and running blocks; ties use arrival and registration sequence.
Priorities update at arrivals/completions. Displayed estimated seconds =
remaining samples / 100000. This constant scale leaves ordering unchanged;
no future completion times are used.

This is a **block-boundary SRPT approximation on multiple workers**, not
optimal preemptive single-CPU SRPT. Running blocks are never interrupted.
Long requests can be delayed by short arrivals. Settings change only while
idle; unchanged settings do not recreate the pool.

```mermaid
flowchart TD
    A[Arrival or completed block] --> B[Update remaining samples]
    B --> C{Free slot?}
    C -->|No| D[Wait for event]
    D --> B
    C -->|Yes| E{Policy}
    E -->|FCFS| F[Earliest arrival with pending blocks]
    E -->|SRPT| G[Fewest incomplete samples with pending blocks]
    F --> H[Dispatch one independent block]
    G --> H
    H --> C
```

## 15. Gradio demo

- **Audio Compression & Decompression**: upload PCM16 WAV, listen, inspect
  metadata, choose method/Q/block size, download SAC and reconstructed WAV,
  inspect exact PCM/quality/size metrics and waveforms. Independently upload
  SAC to decode. Displayed encoding/decoding times are request response times.
- **Scalable System Demo**: upload varied-duration files, choose policy,
  workers, block size, request count and arrival interval. Zero interval means
  atomic burst registration. Real pending/running/completed counts stream
  into the table. Worker status, throughput and measured execution Gantt
  accompany the run. Intervals pace arrivals, never simulate processing.
- **Experimental Results**: load measured summary, CSV downloads and figures
  from `results/`; show benchmark instructions if no results exist.

Listeners explicitly allow concurrent calls; default queue concurrency is 32.
UI and API requests can coexist in the shared scheduler.

## 16. FastAPI usage

| Endpoint | Purpose |
| --- | --- |
| POST `/api/compress` | Multipart file, method, q, block_size; returns 202 and request_id |
| POST `/api/decompress` | Multipart SAC file; returns 202 and request_id |
| GET `/api/requests/{id}` | State, timestamps, counts, progress and output |
| GET `/api/requests/{id}/result` | Download completed file |
| GET `/api/system` | Policy, requests, worker slots and execution events |

Example with the installed HTTP client:

```python
import httpx
import time

base = 'http://127.0.0.1:8000'
with open('data/speech/public_speech_00.wav', 'rb') as audio:
    response = httpx.post(base + '/api/compress', files={'file': audio},
                          data={'method': 'delta', 'block_size': 16384})
response.raise_for_status()
key = response.json()['request_id']
while True:
    status = httpx.get(f'{base}/api/requests/{key}').json()
    if status['status'] in ('completed', 'failed'):
        break
    time.sleep(0.1)  # Client polling, not simulated processing.
if status['status'] != 'completed':
    raise RuntimeError(status['error'])
result = httpx.get(f'{base}/api/requests/{key}/result')
result.raise_for_status()
with open('saved.sac', 'wb') as output:
    output.write(result.content)
```

Invalid input: 400; unknown ID: 404; unfinished/failed download: 409.
Nonfinite JSON uses +infinity/-infinity/undefined strings. This is a trusted
local demo without authentication, quotas or durable request history. Uploads
persist in outputs; clean them manually with the server stopped. Requests do
not survive restart, but saved SAC files remain independently decodable.

## 17. Dataset preparation

```sh
python benchmark.py --dataset public --prepare-only
python benchmark.py --dataset synthetic --prepare-only
```

Full datasets have 30 files, 10/category, 10–19 seconds at 44.1 kHz, including
three stereo fixtures. Quick mode uses three 0.3-second files. Synthetic
signals are analytic speech-like tones, chords and noise, explicitly labeled
**synthetic**, not real-world recordings.

| Category | Source and attribution | Permission |
| --- | --- | --- |
| Speech | [FSDD](https://github.com/Jakobovski/free-spoken-digit-dataset), Zohar Jackson and contributors; 10 Jackson digit utterances | CC BY-SA 4.0 |
| Environment | [ESC-50](https://github.com/karolpiczak/ESC-50), Karol J. Piczak; only 10 rows marked esc10; original Freesound attribution in its LICENSE | ESC-10 CC BY 3.0 |
| Music | [Iowa MIS](https://theremin.music.uiowa.edu/mis.html), Lawrence Fritts / University of Iowa Electronic Music Studios; 10 isolated piano notes | Source permits any project without restrictions; no standard CC/SPDX license asserted |

FSDD/ESC use pinned revisions in benchmark.py. Iowa URLs have source hashes.
Only selected files are downloaded. Errors are reported; synthetic signals
are never silently substituted for public recordings. Audio is excluded from
Git. Preserve source attribution/license notices when sharing derivatives.

Offline preparation averages channels, linearly interpolates to 44.1 kHz,
and repeats/crops to target duration. The last item/category becomes a stereo
fixture with a right-channel shift of 17 samples. A small uncompressed AIFF
parser prepares piano WAVs without an audio codec dependency. These are
**prepared derivatives**, not natural continuous 10–19-second recordings;
musical notes are not complete songs. Preparation never runs inside the codec.
Manifest CSVs record source, rights, transformations, duration, rate, channels,
size and source/prepared SHA256 hashes. Results copy the exact manifest.

## 18. Benchmark CLI and experiments

```sh
python benchmark.py --experiment all --quick
python benchmark.py --experiment all
```

Quick mode defaults to synthetic; full mode defaults to public data. Delivered results use public data;
Quick and synthetic-full runs automatically use separate default directories:

```sh
python benchmark.py --experiment all --quick --output results/quick
python benchmark.py --experiment all --dataset public
python benchmark.py --experiment all --output results/synthetic-full
python benchmark.py --experiment lossless --dataset public
python benchmark.py --experiment lossy --dataset public
python benchmark.py --experiment parallel --dataset public
python benchmark.py --experiment scheduling --dataset public
```

`--manifest path.csv` accepts the same manifest schema with file paths relative
to project root. `--repeats N` requires N>=3. Conflicting output mode/dataset
is rejected. Rerunning a group in a compatible directory replaces that group.

- **Lossless**: Huffman vs delta; all files, 16384-sample blocks, one worker.
  Complete file sizes, metadata, exact PCM, separate encoding/decoding times,
  entropy/unique symbols and histograms.
- **Lossy**: quantized vs quantized-delta, Q=1/16/64/256/1024/4096; CR, MSE,
  SNR, times, exact equality between methods at each Q, waveform plots and
  reconstructed WAV listening examples.
- **Parallel**: same delta workload at 1/2/4/8 workers, execution time, MB/s,
  speedup and efficiency; separately 1024/4096/16384/65536-sample blocks at
  two workers, including metadata cost.
- **Scheduling**: FCFS/SRPT, 1/2/4/8/16/32 requests, burst/dynamic traces,
  two workers, 4096-sample blocks and delta. Short/medium/long fixtures are
  repeated/cropped to **5/20/120 seconds at 8 kHz**, prepared offline to make
  the sweep practical. Both policies receive identical inputs and planned
  trace. Actual arrivals, means/medians/P95/maxima, makespan, requests/s,
  MB/s, per-request/duration responses and block execution events are saved.

Quick mode reduces Qs/workers/block sizes/request counts and fixture durations
for a smoke test. Every configuration runs at least three measured times.
Warm-up exercises real encode/decode blocks until every worker PID is observed. No
artificial processing delays enter measurements. Waiting for real arrival
deadlines and UI polling is separate from worker execution.

## 19. Metrics

| Metric | Definition |
| --- | --- |
| CR | Complete WAV bytes / complete SAC bytes |
| Saving (%) | `(1 - SAC bytes / WAV bytes) * 100`; may be negative |
| Metadata | Complete SAC bytes - packed payload bytes |
| MSE | Mean squared PCM error, computed in float64, PCM units squared |
| SNR (dB) | `10*log10(mean(original^2)/MSE)` |
| PCM accuracy (%) | Exactly matching channel samples / all samples * 100 |
| Encoding/decoding (s) | Submit preparation through completed file assembly |
| Worker (s) | Sum of measured execution spans, excluding IPC/startup |
| Response (s) | Completion - arrival, including preparation and queueing |
| Speedup / efficiency | `T1/Tp` / `(T1/Tp)/p`, paired by repetition |
| Data throughput | Input bytes / seconds / 1000000 (decimal MB/s) |
| Request throughput | Completed requests / makespan (requests/s) |

Timers use perf_counter. Request response spans scheduler intake through
file assembly; it excludes HTTP upload/client download transfer. Exact
nonzero reconstruction has +inf SNR; exact
silence has undefined/NaN SNR; zero signal power with error has -inf SNR.
Empty PCM has MSE=0, accuracy=100%, exact_match=true and undefined SNR.
WAV/SAC container headers have positive size, so size ratios never divide by
zero. Negative savings honestly report expansion.

## 20. Experimental results

Full public measurements: [summary](results/summary.md),
[configuration](results/config.json), [manifest](results/manifest.csv),
[CSVs](results/csv), [figures](results/figures).
Synthetic smoke measurements: [quick summary](results/quick/summary.md).
CSV files retain individual repetitions. Summaries show means; raw repetitions
allow variability analysis. PNG figures use white backgrounds and clear units;
most also export SVG. Waveform/Gantt previews use PNG. No fabricated results
are presented. The public workload contains 435 seconds, 43.396 MB of WAV
data and three stereo fixtures. Each lossless measurement below averages
10 files and three repetitions, with 16384-sample blocks and one worker.

| Category | Huffman CR | Delta + Huffman CR | Exact PCM |
| --- | --- | --- | --- |
| Speech | 0.4446 | 1.2159 | 100% |
| Isolated piano notes | 2.1289 | 4.3996 | 100% |
| Environment | 0.9558 | 1.4701 | 100% |

![Measured lossless compression ratios](results/figures/lossless_compression_ratio.png)

Delta improved CR in these category averages. For speech, empirical entropy
fell from 12.142 to 8.952 bits/symbol, and mean distinct symbols per file fell
from 7758.4 to 1317.9, reducing frequency-table cost. Interpolation introduces
correlation and can favor delta, so these prepared inputs should not be used
to claim universal performance on natural recordings. CR below 1 means
expansion, including all metadata. See the summary for per-category entropy,
metadata overhead, separate encode/decode timings and subsequent experiments.

The full parallel sweep used the same 43.396 MB workload and 16384-sample
blocks. Means over three measured repetitions (startup excluded):

| Workers | Execution (s) | Throughput (MB/s) | Speedup | Efficiency |
| --- | --- | --- | --- | --- |
| 1 | 10.6808 | 4.0632 | 1.0000 | 100.00% |
| 2 | 5.5136 | 7.8710 | 1.9372 | 96.86% |
| 4 | 2.9590 | 14.6662 | 3.6097 | 90.24% |
| 8 | 1.8934 | 22.9209 | 5.6413 | 70.52% |

![Measured and ideal parallel speedup](results/figures/parallel_speedup.png)

Eight workers were fastest among tested counts; speedup remained below the
ideal 8x. At two workers, increasing block size from 1024 to 65536 reduced
metadata from 59.77 MB to 8.32 MB and execution time from 12.0299 to 4.0768 s.
Aggregate workload CR increased from 0.5630 to 1.4840. This aggregate ratio
(sum WAV sizes / sum SAC sizes) differs from an unweighted mean of per-file
ratios, which gives small, highly compressible files equal weight.

Lossy results below are means over all 30 prepared files and repetitions.
Both methods reconstruct identical PCM at each Q, including exact Q=1.

| Q | Quantized CR | Quantized + delta CR | MSE (PCM units squared) | SNR (dB) |
| --- | --- | --- | --- | --- |
| 1 | 1.1764 | 2.3619 | 0 | +inf |
| 16 | 3.0091 | 5.5951 | 23.69 | 49.8253 |
| 64 | 4.7088 | 7.5435 | 341.36 | 38.4144 |
| 256 | 6.6766 | 9.9017 | 7397.35 | 24.9041 |
| 1024 | 8.6000 | 12.2864 | 146038.23 | 12.1223 |
| 4096 | 11.0066 | 14.0649 | 2695261.33 | -0.5549 |

![Measured lossy compression-quality tradeoff](results/figures/ratio_vs_snr.png)

Larger Q improved mean CR while increasing distortion. Negative mean SNR at
Q=4096 shows severe reconstruction error on these inputs. Category averages
do not imply delta wins on every file; the summary counts paired wins/ties/
losses, and raw CSVs preserve each observation.

At 32 requests, scheduling measurements averaged over three repetitions:

| Arrival trace | Policy | Mean response (s) | P95 response (s) | Long-request mean (s) | Requests/s |
| --- | --- | --- | --- | --- | --- |
| Burst | FCFS | 4.1622 | 8.0740 | 4.4633 | 3.8860 |
| Burst | SRPT | 2.2685 | 7.4172 | 5.1280 | 3.8350 |
| Dynamic | FCFS | 3.7249 | 7.2506 | 4.0141 | 3.9120 |
| Dynamic | SRPT | 1.9029 | 6.6963 | 4.6450 | 3.8971 |

![Measured burst response by request count](results/figures/scheduling_burst_average_response_seconds.png)

SRPT reduced mean/P95 response, increased long-request mean response and had
slightly lower throughput in these 32-request traces. These observations
illustrate the latency/fairness tradeoff on this workload. The complete sweep
includes counts 1,2,4,8,16,32 and both trace types; raw per-request and block
events remain available for inspection. Independent auditing recomputed
response/P95/makespan and checked all 756 completed requests, 100710 parallel
block events and 82620 scheduling block events for missing/duplicate blocks
and overlapping worker slots; all checks passed (see validation.json).

Listening examples from the lossy run are in `results/listening/q*.wav`.
They are generated locally and excluded from Git.

## 21. Testing and demo verification

```sh
pytest -v
```

**84 tests pass.** Tests cover deterministic/optimal Huffman, signed/constant/
empty inputs, padding, PCM extrema, overflow-safe delta, negative quantization
and all Qs, mono/stereo, empty/single/multi-block containers, partial final
blocks, shuffled assembly, independent SAC decoding, damaged files, actual
shared CPU processes, simultaneous requests, worker errors/recovery, busy
configuration, graceful draining, API round trips and UI construction.

Virtual A(0,8), B(1,2) one-unit-block tests give average responses 8.5 FCFS and
6.0 SRPT. Controlled-future tests exercise the real dispatcher when a shorter
request arrives during a running block. These are policy tests, never real
benchmark results.

A running local Edge/Chromium browser also uploaded/compressed a WAV, confirmed
100% PCM matching, ran a multi-file workload, observed the execution timeline
and opened the results tab. The in-app Browser backend was unavailable, so
standalone Playwright with installed Edge performed manual verification.
Playwright is optional tooling, not a project runtime dependency.

## 22. Project structure

```text
codec.py          WAV, Huffman, transforms, SAC format, reference operations
scheduler.py      shared pool, request state, FCFS/SRPT and execution events
app.py            FastAPI, Gradio, waveform/timeline render helpers
benchmark.py      preparation, experiments, CSVs, figures and summary
test_codec.py     algorithm, container, scheduler and API tests
requirements.txt  pinned dependencies
data/             speech/, music/, environment/, manifests, ignored source cache
results/          csv/, figures/, summary.md, config.json, manifest.csv, quick/
outputs/          ignored uploads and demo outputs
```

Plot helpers live with the demo and are imported lazily by benchmarks. Imports
never start a pool or server. Benchmark working/listening WAVs are ignored by
Git, alongside datasets, environments, credentials and temporary files.

## 23. Reproducibility and limitations

config.json records CPU model, logical cores, RAM, OS, Python, NumPy, Pandas,
seed and UTC run time. Seed **232** controls signals/workload ordering.
Source checksums and actual arrival/execution traces are retained. Timing
varies with CPU scaling, thermal state and other system activity. Warm-up
excludes process startup from benchmarks; a user's first request includes it.

The implementation loads input/partitioned jobs in memory. Python bit handling,
per-block tables, process transfer and serial assembly limit scaling. It targets
classroom workloads. Sample-count estimates ignore entropy-dependent cost and
operation type. Linear interpolation from 8 kHz to 44.1 kHz introduces local
correlation that can favor delta; native-rate recordings are useful follow-up
controls. Prepared repeated clips and isolated notes do not establish
performance on arbitrary long-form natural recordings.

## 24. Git history and publication

Local commits follow the requested phases: initialization; WAV/Huffman;
transforms; SAC format; shared scheduling; API/UI; experiments; final tests,
measured results and documentation. Inspect `git log --oneline`.
There was no initial repository or remote. No public repository was created.
To publish to a repository you own:

```sh
git remote add origin YOUR_REPOSITORY_URL
git push -u origin master
```

No force push is needed.
