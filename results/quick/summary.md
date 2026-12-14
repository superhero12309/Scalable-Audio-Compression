# Kết quả thí nghiệm đã đo

Chế độ: **quick**. Dataset: **musan**, manifest 250 file. Số lượt đo: 3; loại thời gian warm-up. Chế độ quick chỉ đo một phần manifest; xem file_id trong CSV.

Dữ liệu MUSAN giữ nguyên WAV, mẫu PCM, thời lượng và tần số lấy mẫu. Nguồn và mã SHA256 nằm trong manifest. Các nhóm thiếu được ghi trong data/musan/report.md.

Phần cứng: 13th Gen Intel(R) Core(TM) i7-13650HX; 20 nhân logic; RAM 25480257536 byte; Windows-10-10.0.26300-SP0; Python 3.10.11.

Đo bằng perf_counter. Mã hóa/giải mã gồm chuẩn bị, điều phối, IPC và ghép kết quả. Worker seconds chỉ cộng thời gian chạy block. Response gồm chờ hàng đợi, không gồm truyền HTTP. Warm-up loại chi phí khởi tạo tiến trình. MB = 1.000.000 byte. Lưu từng lượt đo để phân tích biến động; tải nền và nhiệt độ có thể ảnh hưởng kết quả.

## Nén không mất mát — trung bình các lượt đo và file

| category | method | compression_ratio | encoding_seconds | decoding_seconds | accuracy_pct |
| --- | --- | --- | --- | --- | --- |
| music | delta | 0.4373 | 3.4081 | 5.4887 | 100.0000 |
| music | huffman | 0.2770 | 4.3358 | 7.5462 | 100.0000 |
| noise | delta | 3.0200 | 0.0102 | 0.0275 | 100.0000 |
| noise | huffman | 3.2996 | 0.0096 | 0.0244 | 100.0000 |
| speech | delta | 0.6952 | 0.2640 | 0.5823 | 100.0000 |
| speech | huffman | 0.4151 | 0.4426 | 0.8006 | 100.0000 |

CR trung bình delta = 1.3841; Huffman = 1.3306. Mọi đầu ra lossless chính xác: True. Metadata có thể khiến SAC lớn hơn WAV; CR < 1 nghĩa là tăng dung lượng.

Phân bố symbol quan sát được (trung bình từng file, trước Huffman):

| category | method | unique_symbols | entropy_bits_per_symbol |
| --- | --- | --- | --- |
| music | delta | 17577.0000 | 12.7356 |
| music | huffman | 41910.0000 | 14.6192 |
| noise | delta | 117.0000 | 4.6756 |
| noise | huffman | 112.0000 | 4.3108 |
| speech | delta | 8729.0000 | 10.7334 |
| speech | huffman | 24144.0000 | 12.7226 |

Tỷ lệ metadata trong toàn bộ SAC (%):

| category | method | metadata_pct |
| --- | --- | --- |
| music | delta | 66.8690 |
| music | huffman | 76.9652 |
| noise | delta | 11.4861 |
| noise | huffman | 10.8880 |
| speech | delta | 55.0676 |
| speech | huffman | 69.2609 |

Đối chiếu entropy với chi phí codebook: ít symbol khác nhau có thể giảm bảng tần suất. Entropy toàn file chỉ mang tính mô tả; cây Huffman được dựng riêng từng block.

## Tái lập

Xem config.json, manifest.csv, csv/arrival_trace.csv, sự kiện và CSV từng lượt. Biểu đồ sinh từ CSV. Lưu riêng kết quả full và quick.
