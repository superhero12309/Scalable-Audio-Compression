# Kết quả thí nghiệm MUSAN

Kết quả của dataset cũ đã được xóa. Không sử dụng lại số liệu từ bản ghi cắt/lặp hoặc dữ liệu tổng hợp.

- `quick/`: lượt kiểm tra lossless rút gọn đã đo trên ba WAV MUSAN gốc, mỗi loại một file, ba lần lặp. Xem [tổng hợp](quick/summary.md). Manifest chứa toàn bộ dataset; file thực sự được đo xác định bởi `file_id` trong `quick/csv/lossless.csv`.
- `musan/`: kết quả đầy đủ sau khi chạy `python benchmark.py --experiment all`. Chưa chạy full sweep trong lần cập nhật này.

Mỗi thư mục kết quả chứa `config.json`, `manifest.csv`, `csv/`, `figures/` và `summary.md`. Thời gian phụ thuộc máy và tải nền; lượt quick chỉ kiểm tra quy trình, chưa đủ kết luận hiệu năng toàn bộ dataset.

Audio đầu vào, WAV khôi phục và file SAC được giữ cục bộ, không commit lên GitHub.
