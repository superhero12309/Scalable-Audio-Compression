# Nguồn dữ liệu đánh giá

Dự án sử dụng **MUSAN**, giữ nguyên từng WAV; không tạo bản ghi dài bằng ghép hoặc lặp clip.

- Nguồn chính: [FluidInference/musan](https://huggingface.co/datasets/FluidInference/musan/tree/main).
- Bổ sung: [burak-ozenc/dsp-game](https://huggingface.co/datasets/burak-ozenc/dsp-game/tree/main), [musan_mini100](https://huggingface.co/datasets/alexwengg/musan_mini100/tree/main), [musan_mini50](https://huggingface.co/datasets/alexwengg/musan_mini50/tree/main), [musan_mini](https://huggingface.co/datasets/alexwengg/musan_mini/tree/main).
- Nguồn gốc: [OpenSLR SLR17](https://www.openslr.org/17/). Trích dẫn: David Snyder, Guoguo Chen, Daniel Povey, *MUSAN: A Music, Speech, and Noise Corpus*, 2015.

Snapshot nguồn chính chỉ có WAV Noise. Các nguồn bổ sung cung cấp Speech/Music; manifest lưu repository, revision và URL của từng file. File trùng tên MUSAN được ưu tiên theo thứ tự nguồn trên.

Chạy `python dataset.py`. Đọc `musan/manifest.csv`, `musan/report.md`, `musan/report.json`, `musan/catalog.json` và `musan/licenses/`.

Giấy phép phụ thuộc bản ghi và nguồn con. Kiểm tra LICENSE/ANNOTATIONS đã lưu; không suy ra quyền sử dụng audio từ giấy phép chung của repository. Các thông báo bản quyền giữ nguyên ngôn ngữ gốc để tránh thay đổi nội dung pháp lý. Mọi WAV bị loại khỏi Git.
