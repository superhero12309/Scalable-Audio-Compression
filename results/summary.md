# Measured experimental results

Mode: **full**. Dataset: **public**, 30 files. Repetitions: 3; separate warm-up excluded.

Inputs are prepared derivatives: repeated/cropped digit speech, isolated piano notes, and environmental clips for public data. Synthetic runs are analytic fixtures, not real-world recordings. See manifest for exact provenance. Results do not establish performance on natural long-form music or speech. Linear interpolation from 8 kHz speech to 44.1 kHz introduces local correlation and can favor delta coding; repeated clips and channel averaging also change symbol distributions. Native-rate and natural continuous recordings are useful follow-up controls.

Hardware: 13th Gen Intel(R) Core(TM) i7-13650HX; 20 logical cores; RAM 25480257536 bytes; Windows-10-10.0.26300-SP0; Python 3.10.11.

Times use perf_counter. Encoding/decoding seconds include preparation, dispatch, IPC and assembly. Worker seconds sum execution spans only. Response includes preparation and queueing, excluding HTTP upload/client download. Parallel warm-ups exclude process startup. MB = 1,000,000 bytes. Error bars are omitted; raw repetitions are retained for variability analysis. Measurements came from this development session, not an otherwise idle isolated host; background activity and thermal effects can affect timings.

## Lossless (means across repetitions/files)

| category | method | compression_ratio | encoding_seconds | decoding_seconds | accuracy_pct |
| --- | --- | --- | --- | --- | --- |
| environment | delta | 1.4701 | 0.6222 | 1.1954 | 100.0000 |
| environment | huffman | 0.9558 | 0.9856 | 1.6025 | 100.0000 |
| music | delta | 4.3996 | 0.1834 | 0.3314 | 100.0000 |
| music | huffman | 2.1289 | 0.2140 | 0.5286 | 100.0000 |
| speech | delta | 1.2159 | 0.2823 | 0.8177 | 100.0000 |
| speech | huffman | 0.4446 | 0.7200 | 1.4318 | 100.0000 |

Delta mean CR = 2.3619; Huffman mean CR = 1.1764. All lossless outputs exact: True. Frequency table overhead can make SAC larger than WAV; CR below 1 is expansion.

Observed symbol distributions (means per file, before Huffman):

| category | method | unique_symbols | entropy_bits_per_symbol |
| --- | --- | --- | --- |
| environment | delta | 10662.4000 | 10.0353 |
| environment | huffman | 22914.8000 | 11.4878 |
| music | delta | 1255.8000 | 4.1687 |
| music | huffman | 6793.9000 | 7.2125 |
| speech | delta | 1317.9000 | 8.9517 |
| speech | huffman | 7758.4000 | 12.1415 |

Metadata as a percentage of complete SAC size:

| category | method | metadata_pct |
| --- | --- | --- |
| environment | delta | 57.6702 |
| environment | huffman | 69.7313 |
| music | delta | 8.6157 |
| music | huffman | 21.4216 |
| speech | delta | 32.9281 |
| speech | huffman | 67.1559 |

Compare symbol entropy with codebook cost: a lower-entropy residual stream can also reduce the number of distinct symbols and hence frequency-table bytes. Global empirical entropy is descriptive; Huffman trees are built per block, so it is not itself the measured packed file size.

## Lossy (means across repetitions/files)

| method | q | compression_ratio | mse | snr_db |
| --- | --- | --- | --- | --- |
| quantized | 1 | 1.1764 | 0.0000 | inf |
| quantized | 16 | 3.0091 | 23.6899 | 49.8253 |
| quantized | 64 | 4.7088 | 341.3640 | 38.4144 |
| quantized | 256 | 6.6766 | 7397.3539 | 24.9041 |
| quantized | 1024 | 8.6000 | 146038.2289 | 12.1223 |
| quantized | 4096 | 11.0066 | 2695261.3281 | -0.5549 |
| quantized_delta | 1 | 2.3619 | 0.0000 | inf |
| quantized_delta | 16 | 5.5951 | 23.6899 | 49.8253 |
| quantized_delta | 64 | 7.5435 | 341.3640 | 38.4144 |
| quantized_delta | 256 | 9.9017 | 7397.3539 | 24.9041 |
| quantized_delta | 1024 | 12.2864 | 146038.2289 | 12.1223 |
| quantized_delta | 4096 | 14.0649 | 2695261.3281 | -0.5549 |

Quantized and quantized-delta reconstructions were compared sample by sample at every Q. They match. CR depends on both transformed symbol distribution and table overhead; delta is not assumed to win.

Across 540 paired file/Q/repetition measurements, quantized-delta had higher CR in 534, equal CR in 0, and lower CR in 6. These are dataset-specific observations, not a guarantee.

## Parallel (means across repetitions/files)

| workers | execution_seconds | throughput_mb_s | speedup | efficiency |
| --- | --- | --- | --- | --- |
| 1 | 10.6808 | 4.0632 | 1.0000 | 1.0000 |
| 2 | 5.5136 | 7.8710 | 1.9372 | 0.9686 |
| 4 | 2.9590 | 14.6662 | 3.6097 | 0.9024 |
| 8 | 1.8934 | 22.9209 | 5.6413 | 0.7052 |

Fastest tested count: 8 workers (mean 1.8934 s). Python process overhead, IPC, serialization and serial preparation/assembly limit scaling; measured speedup may be below 1.

## Block Size (means across repetitions/files)

| block_size | compression_ratio | metadata_bytes | execution_seconds | throughput_mb_s |
| --- | --- | --- | --- | --- |
| 1024 | 0.5630 | 59768180.0000 | 12.0299 | 3.6078 |
| 4096 | 0.7265 | 40558421.0000 | 7.9443 | 5.4625 |
| 16384 | 1.0403 | 21285857.0000 | 5.4777 | 7.9230 |
| 65536 | 1.4840 | 8318340.0000 | 4.0768 | 10.6448 |

## Scheduling (means across repetitions/files)

| arrival_kind | concurrent_requests | policy | average_response_seconds | p95_response_seconds | throughput_requests_s |
| --- | --- | --- | --- | --- | --- |
| burst | 1 | FCFS | 0.5944 | 0.5944 | 1.6829 |
| burst | 1 | SRPT | 0.5852 | 0.5852 | 1.7089 |
| burst | 2 | FCFS | 0.6238 | 0.6353 | 3.1349 |
| burst | 2 | SRPT | 0.3232 | 0.5862 | 3.2513 |
| burst | 4 | FCFS | 0.6742 | 0.7841 | 4.9928 |
| burst | 4 | SRPT | 0.2871 | 0.7042 | 5.0523 |
| burst | 8 | FCFS | 1.1438 | 1.5610 | 5.0074 |
| burst | 8 | SRPT | 0.4777 | 1.3859 | 5.0293 |
| burst | 16 | FCFS | 2.5448 | 5.0301 | 3.1597 |
| burst | 16 | SRPT | 1.5894 | 4.5711 | 3.1906 |
| burst | 32 | FCFS | 4.1622 | 8.0740 | 3.8860 |
| burst | 32 | SRPT | 2.2685 | 7.4172 | 3.8350 |
| dynamic | 1 | FCFS | 0.5854 | 0.5854 | 1.7082 |
| dynamic | 1 | SRPT | 0.6140 | 0.6140 | 1.6293 |
| dynamic | 2 | FCFS | 0.5799 | 0.5827 | 3.2599 |
| dynamic | 2 | SRPT | 0.3292 | 0.5972 | 3.1902 |
| dynamic | 4 | FCFS | 0.6446 | 0.7042 | 4.9500 |
| dynamic | 4 | SRPT | 0.2694 | 0.7020 | 5.0096 |
| dynamic | 8 | FCFS | 1.0729 | 1.4186 | 4.9759 |
| dynamic | 8 | SRPT | 0.4353 | 1.3706 | 4.9409 |
| dynamic | 16 | FCFS | 2.3031 | 4.5919 | 3.2237 |
| dynamic | 16 | SRPT | 1.4542 | 4.2897 | 3.1842 |
| dynamic | 32 | FCFS | 3.7249 | 7.2506 | 3.9120 |
| dynamic | 32 | SRPT | 1.9029 | 6.6963 | 3.8971 |

Long-request response (s), averaged across counts and repetitions:

| arrival_kind | policy | response_seconds |
| --- | --- | --- |
| burst | FCFS | 3.2227 |
| burst | SRPT | 3.6050 |
| dynamic | FCFS | 2.9204 |
| dynamic | SRPT | 3.3120 |

SRPT is a sample-count block-boundary approximation with two workers. Workloads are repeated/cropped to 5, 20 and 120 s at 8 kHz in full mode (scaled smoke durations in quick mode). Burst requests register together; dynamic arrival deadlines are paced, with actual arrivals retained. No artificial worker delay is used. Compare each policy at the same count and trace; do not interpret aggregated averages as a universal SRPT advantage.

## Reproduce

See config.json, manifest.csv, csv/arrival_trace.csv, raw request/block events and CSV repetitions. Figures are generated from these CSVs. Full configurations differ from quick mode; results directories should remain separate.
