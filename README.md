# Scalable Audio Compression

Đồ án CS232: nén WAV theo block bằng Huffman, delta và lượng tử hóa; xử lý song song với một Worker Pool dùng chung và hai scheduler FCFS/SRPT. Giao diện Gradio có đúng **hai tab**, dùng engine thật và số liệu đo trực tiếp.

## Cài đặt và chạy

Python 3.10 hoặc 3.11. Trên Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python dataset.py
python -m pytest -q
python app.py
```

Mở **http://127.0.0.1:8000/ui/**. API: **http://127.0.0.1:8000/docs**. Dừng bằng Ctrl+C. Trên Linux, kích hoạt môi trường bằng `source .venv/bin/activate`.

Nếu đã có dataset cục bộ, bỏ qua `python dataset.py`. Dataset chưa có thì tab nén vẫn dùng được với file upload; tab Multi-user hiển thị hướng dẫn chuẩn bị dữ liệu. Sau khi tải dataset, khởi động lại ứng dụng để cập nhật danh sách file.

## Tab 1 · Audio Compression

Chọn **Loại thao tác**; giao diện chỉ hiện phần đang dùng và giữ lại dữ liệu khi đổi loại.

1. **Nén:** upload WAV PCM signed 16-bit mono/stereo, chọn **Huffman**, **Delta + Huffman** hoặc **Uniform Quantization + Huffman**, rồi nhấn **Nén**. Nghe Original Audio và tải SAC; không tự giải nén.
2. **Giải nén:** dùng SAC vừa nén được điền sẵn hoặc upload SAC đã lưu, rồi nhấn **Giải nén**. Nghe Restored Audio và tải WAV khôi phục; thuật toán được đọc từ SAC. Thêm **WAV gốc đối chiếu** để tính sai số; khi vừa nén trong demo, WAV gốc được điền tự động.

Hai phương pháp đầu giữ nguyên mẫu PCM. Phương pháp lossy là **PCM → Uniform Quantization → Huffman**, dùng **Q = 64**, có mất mát và không thêm bước Delta. Block size mặc định **16.384 mẫu/kênh**. Phương pháp `quantized_delta` cũ chỉ giữ cho tương thích API/file và thí nghiệm lịch sử.

| Thông số | Cách tính |
| --- | --- |
| Original Size | Dung lượng toàn bộ WAV đầu vào, MB = 1.000.000 byte |
| Compressed Size | Dung lượng toàn bộ SAC, gồm header, codebook và payload |
| Compression Ratio | Byte WAV / byte SAC; dưới 1× nghĩa là tăng dung lượng |
| Processing Time | Thời gian riêng bước nén, gồm chuẩn bị, chờ, IPC và ghép SAC |

Phần Restore hiển thị **Restore Time** riêng sau khi giải nén. Hai phần dùng chung Worker Pool và chạy theo hai thao tác độc lập.

Khi có WAV gốc, phần giải nén hiển thị **NMAE (%) — Normalized Mean Absolute Error**, sai số tuyệt đối trung bình chuẩn hóa theo toàn dải PCM16: **`mean(abs(ans − cur)) / (2 × 32768) × 100`**. Mốc biên độ được lấy từ `max(abs(int16.min), abs(int16.max))`; tổng dải là **65.536**. Mẫu được đổi sang int32 trước khi trừ để không tràn số; với stereo, mẫu của cả hai kênh đều được tính. WAV đối chiếu phải cùng sample rate, số kênh và số mẫu; khi không khớp, hệ thống báo không thể đối chiếu. SAC tải lên riêng vẫn giải nén được khi không có WAV gốc nhưng sẽ báo chưa tính sai số, không tự hiển thị 0%. Khi upload SAC khác, WAV đối chiếu cũ được xóa để tránh dùng nhầm. WAV không có mẫu sẽ báo sai số không xác định. Restore Time đo bước giải nén, không gồm tính sai số.

Giữ nguyên sample rate, số frame và số kênh. Lossless bảo toàn PCM; các chunk metadata phụ của WAV có thể không được giữ.

## Tab 2 · Multi-user Demo

Chọn **số user**, **số worker**, upload chung một hoặc nhiều **WAV và SAC**, rồi nhấn nút duy nhất **Compare FCFS vs SRPT**. **Trong cùng một lượt có thể có user nén và user giải nén**; thao tác được xác định riêng theo file của từng user:

- **User nhận WAV → nén**, tải kết quả SAC.
- **User nhận SAC → giải nén**, tải kết quả WAV; thuật toán, Q và block size được đọc từ SAC.

Ví dụ upload `a.wav` và `b.sac`, chọn 4 user: User 1 nén `a.wav`, User 2 giải nén `b.sac`, User 3 nén `a.wav`, User 4 giải nén `b.sac`. Bảng lịch đến hiển thị thêm cột **Thao tác** để kiểm tra trước khi chạy. Nếu không upload, dùng danh sách WAV MUSAN đã chọn như trước.

Workload nén mặc định gồm một bản ghi MUSAN trên 5 phút trước ba file khoảng 1–2 giây. Với cả hai loại, mỗi user gửi một file theo thứ tự chọn; nếu số user lớn hơn số file, danh sách được lặp. File gốc không bị cắt, ghép, resample hoặc kéo dài. Thử **1 worker** để thấy rõ thứ tự, sau đó **2/4 worker** để quan sát xử lý đồng thời.

Các request nén dùng **Delta + Huffman, Q = 1, block size = 16.384**; request giải nén dùng đúng cấu hình lưu trong SAC. Hệ thống warm-up các worker, chạy **FCFS**, rồi **SRPT** trên cùng danh sách user, thao tác của từng user, file, arrival trace và số worker. Các request nén và giải nén cùng vào một scheduler và một Worker Pool, được điều phối theo block; không tách pool theo user hoặc theo loại thao tác.

**Arrival Mode** có ba lựa chọn:

- **All at once:** mọi user gửi tại giây 0, đăng ký cùng một batch.
- **Random in time window:** sinh uniform trong `[0, T]`, sắp theo thời gian và gán file lần lượt cho các user. Chỉ chế độ này hiện **Time Window (seconds)** và **Random Seed**; cùng seed/cấu hình tạo cùng lịch cho cả hai scheduler.
- **Manual:** nhập một mốc giây cho mỗi user, ví dụ `0, 0.5, 1, 2`. Thứ tự tương ứng User 1, User 2, ...; có thể nhập thời điểm không tăng dần, demo vẫn gửi theo thứ tự arrival.

Bảng **User ID / File name / Thao tác / Arrival time** cập nhật trước khi chạy. Sender chỉ gọi scheduler khi tới mốc đã định; user chưa đến chưa có request trong scheduler. Các user có cùng mốc được gửi cùng một batch. **Arrival Timeline** phân biệt lịch dự kiến với thời điểm tiếp nhận thật của FCFS/SRPT. Tiền xử lý file, dựng bảng Huffman và tải máy có thể làm việc gửi thực tế trễ hơn dự kiến; các mốc thực được ghi lại, không thay bằng timing giả. Bộ gửi lịch đến chỉ là một thread điều phối, không tạo thêm CPU worker pool.

Giao diện hiển thị:

- **Hàng đợi:** các block chờ theo ưu tiên thực tế, tối đa 24 block kèm tổng số còn chờ.
- **Worker:** block của user đang được giao cho từng worker.
- **Tiến độ file:** số block đã xong và phần trăm hoàn thành; cùng màu user xuyên suốt hai lượt.
- **Worker Timeline FCFS/SRPT:** mỗi đoạn màu là khoảng chạy thực tế của một block; hai hình dùng chung thang thời gian để đối chiếu.
- **Completed requests over time:** đường bậc thang tăng tại thời điểm file đã nén và ghép xong.
- **Bảng so sánh:** Total Execution Time, Average/P95 Request Latency và Throughput.
- **Arrival Timeline:** cùng màu user, vòng tròn là lịch dự kiến; mũi tên/ô vuông là arrival thực tế của FCFS/SRPT. Chi tiết hàng đợi/tiến độ được thu gọn để giữ màn hình gọn.

| Chỉ số | Cách đo |
| --- | --- |
| Total Execution Time (s) | Từ giây 0 của lượt chạy tới khi request cuối hoàn tất, gồm cả khoảng chờ arrival |
| Throughput (requests/s) | Số request hoàn tất / Total Execution Time |
| Average Request Latency (s) | Trung bình thời điểm hoàn tất trừ thời điểm tiếp nhận từng request |
| P95 Request Latency (s) | Phân vị 95 của latency thực tế, tính trước khi làm tròn |

Các mốc dùng `perf_counter`; số liệu không gồm warm-up, vẽ biểu đồ kết quả sau khi hoàn tất hay truyền file qua HTTP. Khoảng trống timeline thể hiện thời gian chờ arrival, chuẩn bị hoặc điều phối. Chu kỳ cập nhật tiến độ 0,1 giây; request ngắn có thể xong giữa hai lần cập nhật. Không có dữ liệu giả hoặc trì hoãn worker để dựng animation.

FCFS ưu tiên request đến trước. SRPT xấp xỉ thời gian còn lại bằng **số mẫu chưa hoàn tất**, gồm cả block đang chạy; chỉ đổi ưu tiên tại ranh giới block. SRPT có thể giảm latency cho file ngắn nhưng không đảm bảo tăng throughput, và có thể khiến file dài chờ lâu hơn. Tải máy và thứ tự hai lượt ảnh hưởng số đo; demo không thay thế benchmark lặp nhiều lần.

Các nút xử lý của hai tab được tuần tự hóa trong cùng nhóm Gradio để tránh đổi cấu hình pool khi demo khác đang chạy. API vẫn dùng chung pool; tránh gửi request API trong lúc trình bày so sánh.

## Dataset MUSAN

```powershell
python dataset.py
```

Chuẩn bị tối đa **50 file mỗi nhóm**, seed **232**: Very Short [1,10), Short [10,30), Medium [30,60), Long [60,300), Very Long [300,900] giây. Chọn Speech/Music/Noise theo nguồn sẵn có, xác minh toàn bộ PCM và SHA256; không tổng hợp audio để bù thiếu quota hoặc dung lượng.

Xem [nguồn dữ liệu](data/MUSAN.md), [manifest](data/musan/manifest.csv), [báo cáo](data/musan/report.md), [catalog snapshot](data/musan/catalog.json) và `data/musan/licenses/`. Giữ các thông báo LICENSE/ANNOTATIONS của từng nguồn. WAV chỉ lưu cục bộ, không đưa lên GitHub. Chạy lại tiếp tục tải file thiếu và kiểm tra file đã có.

## Benchmark

Đã sửa overhead gây hiện tượng WAV 19,200 MB thành SAC 27,900 MB: nguyên nhân chính là bảng tần suất Huffman lặp ở từng block. Encoder mới dùng **một cây/bảng Huffman thông thường chung cho toàn file**, chỉ lưu bảng tần suất một lần; worker nén/giải nén block bằng cùng model. Không dùng Canonical Huffman hoặc thêm codec mới. Xem [phân tích nguyên nhân, kiểm chứng thuật toán và kết quả trước/sau](results/codec_audit/README.md).

```powershell
python benchmark.py --experiment lossless --quick
python benchmark.py --experiment lossy --quick
python benchmark.py --experiment scheduling --quick
python benchmark.py --experiment all
```

Có các thí nghiệm `lossless`, `lossy`, `parallel`, `scheduling`, `all`; ít nhất ba lượt đo mỗi cấu hình, loại warm-up. Quick giảm số file/cấu hình, giữ nguyên WAV. Kết quả gồm CSV, biểu đồ PNG/SVG, cấu hình máy, manifest và tổng hợp; quick ở `results/quick/`, full ở `results/musan/`. Dùng `--manifest`, `--output`, `--repeats` nếu cần. Không trộn kết quả khác manifest/chế độ trong cùng thư mục.

[Kết quả quick cũ (SAC v1)](results/quick/summary.md) đo lossless trên ba WAV MUSAN gốc, mỗi loại một file. Kết quả trước/sau bảng Huffman chung ở [codec_audit](results/codec_audit/measurements.md). Chưa có kết quả full sweep; xem [hướng dẫn kết quả](results/README.md).

## Cấu trúc

```text
app.py            Hai tab Gradio, nén/giải nén, API và vòng đời scheduler
multiuser.py      Workload, tiến độ trực tiếp, timeline, biểu đồ và bảng so sánh
codec.py          WAV PCM16, Huffman, delta, lượng tử hóa và container SAC
scheduler.py      Một Worker Pool dùng chung, FCFS/SRPT tại ranh giới block
dataset.py        Chọn, tải và xác minh MUSAN
benchmark.py      Thí nghiệm, CSV, biểu đồ và tổng hợp
codec_audit.py    Đo trước/sau từ cùng WAV và code baseline Git; phân tích từng thành phần SAC
test_codec.py     Codec, scheduler, API và nén/giải nén qua demo
test_multiuser.py Workload, hàng đợi, chỉ số, biểu đồ và hai scheduler thật
test_dataset.py   Ranh giới thời lượng, lựa chọn dữ liệu và xác minh WAV
data/musan/       Dataset cục bộ, manifest, catalog, giấy phép và báo cáo
results/          Kết quả benchmark có thể tái lập
outputs/          Kết quả demo cục bộ, được tạo tự động và bỏ qua bởi Git
```

`outputs/` chỉ chứa file phát sinh khi chạy demo; có thể dọn khi đã dừng ứng dụng và không cần tải kết quả cũ. Các thư mục `work/` trong kết quả benchmark là dữ liệu trung gian, không thuộc báo cáo. Giữ `data/musan/licenses/`, manifest và CSV/biểu đồ trong `results/` để bảo toàn nguồn dữ liệu và bằng chứng thực nghiệm. Âm thanh warm-up chỉ khởi tạo worker, không dùng làm dataset hoặc đưa vào số đo.

API: `POST /api/compress`, `POST /api/decompress`, `GET /api/requests/{id}`, `GET /api/requests/{id}/result`, `GET /api/system`. API hỗ trợ 4 phương pháp codec, block size 1.024/4.096/16.384/65.536 và 1/2/4/8 worker. Encoder ghi **SAC v2**: metadata, một bảng tần suất chung, block độc lập sau khi đọc model, payload bit và CRC32. Decoder đọc cả **SAC v1/v2**, không cần WAV gốc. CR vẫn có thể dưới 1 khi chi phí bảng/header lớn hơn phần tiết kiệm; không có raw fallback hoặc thuật toán thay thế.

Đây là demo cục bộ: trạng thái request ở RAM, file kết quả ở `outputs/`. Input/jobs cũng ở bộ nhớ; nhiều file dài có thể tốn RAM. Kiểm thử dùng dữ liệu nhỏ có kiểm soát để kiểm tra tính đúng; số đo trình bày lấy từ dataset và worker thực tế.
