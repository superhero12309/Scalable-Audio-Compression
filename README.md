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
