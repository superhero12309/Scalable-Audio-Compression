# Measured experimental results

Mode: **quick**. Dataset: **synthetic**, 3 files. Repetitions: 3; separate warm-up excluded.

Inputs are prepared derivatives: repeated/cropped digit speech, isolated piano notes, and environmental clips for public data. Synthetic runs are analytic fixtures, not real-world recordings. See manifest for exact provenance. Results do not establish performance on natural long-form music or speech.

Hardware: 13th Gen Intel(R) Core(TM) i7-13650HX; 20 logical cores; RAM 25480257536 bytes; Windows-10-10.0.26300-SP0; Python 3.10.11.

Times use perf_counter. Encoding/decoding seconds include preparation, dispatch, IPC and assembly. Worker seconds sum execution spans only. Response includes preparation and queueing. Parallel warm-ups exclude process startup. MB = 1,000,000 bytes. Error bars are omitted; raw repetitions are retained for variability analysis.

## Lossless (means across repetitions/files)

| category | method | compression_ratio | encoding_seconds | decoding_seconds | accuracy_pct |
| --- | --- | --- | --- | --- | --- |
| environment | delta | 0.2731 | 0.0490 | 0.0785 | 100.0000 |
| environment | huffman | 0.2670 | 0.0441 | 0.0817 | 100.0000 |
| music | delta | 1.0424 | 0.0108 | 0.0415 | 100.0000 |
| music | huffman | 0.2645 | 0.0382 | 0.0881 | 100.0000 |
| speech | delta | 1.2619 | 0.0088 | 0.0262 | 100.0000 |
| speech | huffman | 0.4038 | 0.0225 | 0.0515 | 100.0000 |

Delta mean CR = 0.8591; Huffman mean CR = 0.3118. All lossless outputs exact: True. Frequency table overhead can make SAC larger than WAV; CR below 1 is expansion.

## Lossy (means across repetitions/files)

| method | q | compression_ratio | mse | snr_db |
| --- | --- | --- | --- | --- |
| quantized | 1 | 0.3118 | 0.0000 | inf |
| quantized | 64 | 1.6262 | 443.6888 | 49.2277 |
| quantized | 1024 | 3.6838 | 113598.5090 | 25.1546 |
| quantized_delta | 1 | 0.8591 | 0.0000 | inf |
| quantized_delta | 64 | 3.6676 | 443.6888 | 49.2277 |
| quantized_delta | 1024 | 10.1566 | 113598.5090 | 25.1546 |

Quantized and quantized-delta reconstructions were compared sample by sample at every Q. They match. CR depends on both transformed symbol distribution and table overhead; delta is not assumed to win.

## Parallel (means across repetitions/files)

| workers | execution_seconds | throughput_mb_s | speedup | efficiency |
| --- | --- | --- | --- | --- |
| 1 | 0.0720 | 1.1065 | 1.0000 | 1.0000 |
| 2 | 0.0613 | 1.2981 | 1.1750 | 0.5875 |

Fastest tested count: 2 workers (mean 0.0613 s). Python process overhead, IPC, serialization and serial preparation/assembly limit scaling; measured speedup may be below 1.

## Block Size (means across repetitions/files)

| block_size | compression_ratio | metadata_bytes | execution_seconds | throughput_mb_s |
| --- | --- | --- | --- | --- |
| 1024 | 0.3414 | 193043.0000 | 0.0590 | 1.3501 |
| 16384 | 0.5542 | 95095.0000 | 0.0591 | 1.3464 |

## Scheduling (means across repetitions/files)

| arrival_kind | concurrent_requests | policy | average_response_seconds | p95_response_seconds | throughput_requests_s |
| --- | --- | --- | --- | --- | --- |
| burst | 1 | FCFS | 0.0157 | 0.0157 | 66.0491 |
| burst | 1 | SRPT | 0.0100 | 0.0100 | 101.3340 |
| burst | 4 | FCFS | 0.0279 | 0.0327 | 110.7650 |
| burst | 4 | SRPT | 0.0146 | 0.0250 | 149.7247 |
| dynamic | 1 | FCFS | 0.0186 | 0.0186 | 54.5994 |
| dynamic | 1 | SRPT | 0.0181 | 0.0181 | 55.1877 |
| dynamic | 4 | FCFS | 0.0098 | 0.0155 | 36.9127 |
| dynamic | 4 | SRPT | 0.0096 | 0.0138 | 38.8759 |

Long-request response (s), averaged across counts and repetitions:

| arrival_kind | policy | response_seconds |
| --- | --- | --- |
| burst | FCFS | 0.0204 |
| burst | SRPT | 0.0184 |
| dynamic | FCFS | 0.0175 |
| dynamic | SRPT | 0.0157 |

SRPT is a sample-count block-boundary approximation with two workers. Workloads are repeated/cropped to 5, 20 and 120 s at 8 kHz in full mode (scaled smoke durations in quick mode). Burst requests register together; dynamic arrival deadlines are paced, with actual arrivals retained. No artificial worker delay is used. Compare each policy at the same count and trace; do not interpret aggregated averages as a universal SRPT advantage.

## Reproduce

See config.json, manifest.csv, csv/arrival_trace.csv, raw request/block events and CSV repetitions. Figures are generated from these CSVs. Full configurations differ from quick mode; results directories should remain separate.
