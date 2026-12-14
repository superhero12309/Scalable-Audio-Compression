# Measured codec audit

6 unchanged MUSAN WAVs; 3 repetitions per method and phase. Times are sums of per-file mean wall times, one sequential worker. MB = 1,000,000 bytes. CR uses aggregate actual file sizes; MSE/SNR pool all PCM samples.

| Phase | Algorithm | Original MB | Compressed MB | CR | Encoding s | Decoding s | MSE | SNR dB |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| before | huffman | 33.7734 | 88.1668 | 0.3831 | 26.8990 | 55.2764 | 0.0000 | inf |
| after | huffman | 33.7734 | 29.1600 | 1.1582 | 13.6973 | 42.8487 | 0.0000 | inf |
| before | delta | 33.7734 | 57.8927 | 0.5834 | 20.2776 | 46.3848 | 0.0000 | inf |
| after | delta | 33.7734 | 24.9950 | 1.3512 | 13.4837 | 39.6877 | 0.0000 | inf |
| before | quantized | 33.7734 | 18.0560 | 1.8705 | 7.8036 | 24.0845 | 354.7615 | 46.5299 |
| after | quantized | 33.7734 | 15.2702 | 2.2117 | 9.0639 | 22.1375 | 354.7615 | 46.5299 |

## Exact 19.200 MB regression

| phase | method | original_bytes | compressed_bytes | compression_ratio | encoding_seconds | decoding_seconds | mse | snr_db |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| after | delta | 19200252.0000 | 13358063.0000 | 1.4374 | 6.7820 | 20.5452 | 0.0000 | inf |
| after | huffman | 19200252.0000 | 15346714.0000 | 1.2511 | 6.7376 | 20.6430 | 0.0000 | inf |
| after | quantized | 19200252.0000 | 7786151.0000 | 2.4659 | 5.6040 | 12.0148 | 342.3273 | 43.0723 |
| before | delta | 19200252.0000 | 27899905.0000 | 0.6882 | 9.7684 | 23.3487 | 0.0000 | inf |
| before | huffman | 19200252.0000 | 40864742.0000 | 0.4698 | 15.5976 | 36.5151 | 0.0000 | inf |
| before | quantized | 19200252.0000 | 9122214.0000 | 2.1048 | 5.2309 | 14.9539 | 342.3273 | 43.0723 |

## Component accounting for the regression WAV

| phase | method | original_bytes | compressed_bytes | compression_ratio | file_header_bytes | block_header_bytes | codec_metadata_bytes | codebook_bytes | payload_bits | padding_bits |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| after | delta | 19200252.0000 | 13358063.0000 | 1.4374 | 32.0000 | 16994.0000 | 8.0000 | 220096.0000 | 104965482.0000 | 1982.0000 |
| after | huffman | 19200252.0000 | 15346714.0000 | 1.2511 | 32.0000 | 16994.0000 | 8.0000 | 391912.0000 | 119500105.0000 | 2039.0000 |
| after | quantized | 19200252.0000 | 7786151.0000 | 2.4659 | 32.0000 | 16994.0000 | 8.0000 | 8128.0000 | 62085804.0000 | 2108.0000 |
| before | delta | 19200252.0000 | 27899905.0000 | 0.6882 | 32.0000 | 16994.0000 | 0.0000 | 15362752.0000 | 100159015.0000 | 2001.0000 |
| before | huffman | 19200252.0000 | 40864742.0000 | 0.4698 | 32.0000 | 16994.0000 | 0.0000 | 26902408.0000 | 111560380.0000 | 2084.0000 |
| before | quantized | 19200252.0000 | 9122214.0000 | 2.1048 | 32.0000 | 16994.0000 | 0.0000 | 1641848.0000 | 59704694.0000 | 2026.0000 |

Payload and padding are reported in bits: headers/codebooks × 8 + payload_bits + padding_bits = SAC bytes × 8. Codec settings and DPCM first samples are included in file/block headers; v2 adds an 8-byte global-codebook header.

## Cases still below CR = 1 after the change

| method | file_id | original_bytes | compressed_bytes | compression_ratio | codebook_bytes | payload_bits |
| --- | --- | --- | --- | --- | --- | --- |
| huffman | music-rfm-0003 | 1482128.0000 | 1693800.0000 | 0.8750 | 335280.0000 | 10857001.0000 |
| huffman | speech-us-gov-0109 | 629492.0000 | 695405.0000 | 0.9052 | 193152.0000 | 4012994.0000 |

These files save fewer payload bytes than the one remaining frequency table costs. No fallback or alternative codec is used.
