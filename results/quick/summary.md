# Measured experimental results

Mode: **quick**. Dataset: **synthetic**, 3 files. Repetitions: 3; separate warm-up excluded.

Inputs are prepared derivatives: repeated/cropped digit speech, isolated piano notes, and environmental clips for public data. Synthetic runs are analytic fixtures, not real-world recordings. See manifest for exact provenance. Results do not establish performance on natural long-form music or speech. Linear interpolation from 8 kHz speech to 44.1 kHz introduces local correlation and can favor delta coding; repeated clips and channel averaging also change symbol distributions. Native-rate and natural continuous recordings are useful follow-up controls.

Hardware: 13th Gen Intel(R) Core(TM) i7-13650HX; 20 logical cores; RAM 25480257536 bytes; Windows-10-10.0.26300-SP0; Python 3.10.11.

Times use perf_counter. Encoding/decoding seconds include preparation, dispatch, IPC and assembly. Worker seconds sum execution spans only. Response includes preparation and queueing, excluding HTTP upload/client download. Parallel warm-ups exclude process startup. MB = 1,000,000 bytes. Error bars are omitted; raw repetitions are retained for variability analysis. Measurements came from this development session, not an otherwise idle isolated host; background activity and thermal effects can affect timings.

## Lossless (means across repetitions/files)

| category | method | compression_ratio | encoding_seconds | decoding_seconds | accuracy_pct |
| --- | --- | --- | --- | --- | --- |
| environment | delta | 0.2731 | 0.0277 | 0.0402 | 100.0000 |
| environment | huffman | 0.2670 | 0.0225 | 0.0407 | 100.0000 |
| music | delta | 1.0424 | 0.0066 | 0.0233 | 100.0000 |
| music | huffman | 0.2645 | 0.0217 | 0.0484 | 100.0000 |
| speech | delta | 1.2619 | 0.0059 | 0.0164 | 100.0000 |
| speech | huffman | 0.4038 | 0.0146 | 0.0274 | 100.0000 |

Delta mean CR = 0.8591; Huffman mean CR = 0.3118. All lossless outputs exact: True. Frequency table overhead can make SAC larger than WAV; CR below 1 is expansion.

Observed symbol distributions (means per file, before Huffman):

| category | method | unique_symbols | entropy_bits_per_symbol |
| --- | --- | --- | --- |
| environment | delta | 9413.0000 | 13.0562 |
| environment | huffman | 9680.0000 | 13.1046 |
| music | delta | 1142.0000 | 9.7856 |
| music | huffman | 9793.0000 | 13.1230 |
| speech | delta | 1309.0000 | 6.3091 |
| speech | huffman | 6537.0000 | 7.9975 |

Metadata as a percentage of complete SAC size:

| category | method | metadata_pct |
| --- | --- | --- |
| environment | delta | 77.6534 |
| environment | huffman | 78.0693 |
| music | delta | 36.1731 |
| music | huffman | 78.2423 |
| speech | delta | 50.1500 |
| speech | huffman | 79.7699 |

Compare symbol entropy with codebook cost: a lower-entropy residual stream can also reduce the number of distinct symbols and hence frequency-table bytes. Global empirical entropy is descriptive; Huffman trees are built per block, so it is not itself the measured packed file size.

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

Across 27 paired file/Q/repetition measurements, quantized-delta had higher CR in 24, equal CR in 0, and lower CR in 3. These are dataset-specific observations, not a guarantee.

## Parallel (means across repetitions/files)

| workers | execution_seconds | throughput_mb_s | speedup | efficiency |
| --- | --- | --- | --- | --- |
| 1 | 0.0333 | 2.3862 | 1.0000 | 1.0000 |
| 2 | 0.0292 | 2.7232 | 1.1417 | 0.5709 |

Fastest tested count: 2 workers (mean 0.0292 s). Python process overhead, IPC, serialization and serial preparation/assembly limit scaling; measured speedup may be below 1.

## Block Size (means across repetitions/files)

| block_size | compression_ratio | metadata_bytes | execution_seconds | throughput_mb_s |
| --- | --- | --- | --- | --- |
| 1024 | 0.3414 | 193043.0000 | 0.0307 | 2.5923 |
| 16384 | 0.5542 | 95095.0000 | 0.0288 | 2.7578 |

## Scheduling (means across repetitions/files)

| arrival_kind | concurrent_requests | policy | average_response_seconds | p95_response_seconds | throughput_requests_s |
| --- | --- | --- | --- | --- | --- |
| burst | 1 | FCFS | 0.0097 | 0.0097 | 106.0766 |
| burst | 1 | SRPT | 0.0086 | 0.0086 | 117.0075 |
| burst | 4 | FCFS | 0.0119 | 0.0141 | 268.9360 |
| burst | 4 | SRPT | 0.0080 | 0.0138 | 270.7339 |
| dynamic | 1 | FCFS | 0.0088 | 0.0088 | 113.6306 |
| dynamic | 1 | SRPT | 0.0094 | 0.0094 | 107.0044 |
| dynamic | 4 | FCFS | 0.0059 | 0.0089 | 40.3746 |
| dynamic | 4 | SRPT | 0.0060 | 0.0089 | 41.4241 |

Long-request response (s), averaged across counts and repetitions:

| arrival_kind | policy | response_seconds |
| --- | --- | --- |
| burst | FCFS | 0.0099 |
| burst | SRPT | 0.0117 |
| dynamic | FCFS | 0.0092 |
| dynamic | SRPT | 0.0094 |

SRPT is a sample-count block-boundary approximation with two workers. Workloads are repeated/cropped to 5, 20 and 120 s at 8 kHz in full mode (scaled smoke durations in quick mode). Burst requests register together; dynamic arrival deadlines are paced, with actual arrivals retained. No artificial worker delay is used. Compare each policy at the same count and trace; do not interpret aggregated averages as a universal SRPT advantage.

## Reproduce

See config.json, manifest.csv, csv/arrival_trace.csv, raw request/block events and CSV repetitions. Figures are generated from these CSVs. Full configurations differ from quick mode; results directories should remain separate.
