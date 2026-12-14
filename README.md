# Hệ thống nén âm thanh có khả năng mở rộng

Đồ án CS232 triển khai Huffman, dự đoán delta, lượng tử hóa, xử lý block song song và hàng đợi FCFS/SRPT trên CPU. Demo dùng FastAPI và Gradio; thí nghiệm đo thời gian xử lý thực tế.

## Cài đặt và chạy

Yêu cầu Python 3.10 hoặc 3.11. Trên Windows PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python dataset.py
pytest -q
python app.py
```

Mở **http://127.0.0.1:8000/ui/**. API: **http://127.0.0.1:8000/docs**. Dừng bằng Ctrl+C. Linux kích hoạt môi trường bằng `source .venv/bin/activate`.

## Dataset MUSAN

Nguồn chính: [FluidInference/musan](https://huggingface.co/datasets/FluidInference/musan/tree/main). Snapshot được kiểm tra chỉ có WAV Noise. Theo lựa chọn bổ sung nguồn, chương trình dùng bản sao MUSAN tại `burak-ozenc/dsp-game`, `alexwengg/musan_mini100`, `alexwengg/musan_mini50` và `alexwengg/musan_mini`. Khi trùng tên MUSAN, ưu tiên nguồn chính.

| Nhóm | Khoảng thời lượng | Mục tiêu |
| --- | --- | ---: |
| Very Short / rất ngắn | 1 ≤ t < 10 giây | 50 |
| Short / ngắn | 10 ≤ t < 30 giây | 50 |
| Medium / trung bình | 30 ≤ t < 60 giây | 50 |
| Long / dài | 60 ≤ t < 300 giây | 50 |
| Very Long / rất dài | 300 ≤ t ≤ 900 giây | 50 |

Khoảng không chồng lấn: đúng 10 giây thuộc Short; đúng 300 giây thuộc Very Long. Có Speech, Music và Noise trên toàn tập; từng nhóm có thể thiếu loại khi nguồn không có.

Chương trình đọc header bằng HTTP Range, chọn với seed **232**, rồi tải **từng WAV được chọn**. Không tải archive hoặc toàn bộ dataset. Giữ nguyên byte, mẫu PCM, thời lượng, tần số lấy mẫu và số kênh: không ghép, cắt, lặp, resample hoặc tạo stereo giả. Đọc hết PCM để phát hiện file bị cắt cụt; chọn WAV PCM16 mono/stereo phù hợp codec.

```powershell
python dataset.py
python benchmark.py --dataset musan --prepare-only
```

Chạy lại dùng catalog snapshot đã lưu, xác minh file và tiếp tục tải file thiếu. Chỉ xóa `data/musan/catalog.json` nếu chủ động muốn khám phá snapshot mới. Đổi seed/quota tạo lựa chọn mới, không tự xóa WAV đã tải.

- [Manifest](data/musan/manifest.csv): tên, đường dẫn, loại, nhóm, thời lượng, frame, rate, bit depth, kênh, dung lượng, URL, revision, SHA256 và seed.
- [Báo cáo chuẩn bị](data/musan/report.md): số file từng nhóm và mức đạt mục tiêu dung lượng.
- [Báo cáo JSON](data/musan/report.json): thiếu hụt, lỗi và snapshot nguồn.
- `data/musan/catalog.json`: header ứng viên để lặp lại lựa chọn.
- `data/musan/licenses/`: LICENSE, ANNOTATIONS và thông tin nguồn.

Mục tiêu khoảng **250 file, 1–2 GB**. Nếu không đạt, chương trình báo rõ, không thêm dữ liệu giả. Giấy phép khác nhau theo bản ghi: xem LICENSE/ANNOTATIONS, không áp dụng nhãn license cấp repository cho mọi WAV. Xem [MUSAN gốc / OpenSLR](https://www.openslr.org/17/).

**Audio không đưa lên GitHub.** Chỉ commit mã, manifest, catalog, giấy phép và báo cáo. Dataset FSDD/ESC-50/Iowa, dữ liệu tổng hợp dùng đánh giá và kết quả cũ đã được thay thế. Tín hiệu kiểm thử/warm-up nhỏ không thuộc dataset đánh giá.

## Trình bày demo

1. **Dataset MUSAN:** xem số file theo nhóm và loại; tải manifest/báo cáo.
2. **Nén và nghe thử:** tải WAV, xem thông số, nén, nghe bản khôi phục và so dạng sóng.
3. **Hàng đợi & CPU:** nạp file rất dài đến trước, file rất ngắn theo sau; chạy FCFS rồi SRPT với cùng đầu vào và lịch đến dự kiến. Bảng cập nhật file, block chờ/chạy/xong và tiến độ. So sánh phản hồi trung bình, P95 và thông lượng.
4. **Kết quả thí nghiệm:** đọc CSV, biểu đồ và tổng hợp từ `results/musan/`.

Bắt đầu với **1 worker, 4 yêu cầu, khoảng cách đến 0 giây** để thấy rõ hàng đợi, sau đó thử 2/4 worker. Mỗi màu timeline là một yêu cầu; mỗi hàng là một worker. Block lớn giảm metadata nhưng làm điểm chuyển lịch thưa hơn.

## Multi-user Demo — trình bày nhanh

Mở tab **Multi-user Demo**, giữ bộ MUSAN mặc định gồm **một file trên 5 phút và ba file rất ngắn**. Có thể thay bằng upload nhiều WAV hoặc tự chọn file từ dataset. Nếu dùng cả hai, file upload đứng trước. Chọn số user, worker, block size, thuật toán và scheduler, rồi nhấn **Start**. Mỗi user gửi một yêu cầu độc lập; nếu số user lớn hơn số file, danh sách file được lặp theo thứ tự.

Màn hình thể hiện một luồng duy nhất **Hàng đợi → Worker đang xử lý → Tiến độ từng user → Hoàn tất**. Mỗi user giữ cùng một màu ở mọi phần và cả hai timeline. Khi request hoàn tất, bấm **Tải SAC của user này** ngay trong ô Hoàn tất.

Nhấn **Compare FCFS vs SRPT** để chạy lần lượt hai chính sách trên **cùng file gốc, thứ tự user, số worker, thuật toán, Q và block size**. Bảng kết quả hiển thị:

| Chỉ số | Cách đo |
| --- | --- |
| Tổng thời gian | Từ lúc bắt đầu gửi batch đến khi file cuối hoàn tất, gồm chuẩn bị đầu vào |
| Thông lượng MB/s | Tổng byte WAV của mọi request / tổng thời gian / 1.000.000 |
| Latency trung bình | Trung bình thời điểm hoàn tất trừ thời điểm tiếp nhận của từng request |
| P95 latency | Phân vị 95 của latency từng request, tính từ giá trị chưa làm tròn |

Hai **Worker Timeline** đặt cạnh nhau; mỗi đoạn màu là thời gian thực thi một block. Hai biểu đồ dùng cùng mốc tương đối bắt đầu gửi workload; khoảng trống đầu thể hiện chuẩn bị/điều phối. Chỉ số không gồm warm-up, vẽ biểu đồ hay tải file. Thử **1 worker** để thấy rõ ảnh hưởng thứ tự, rồi tăng lên **2/4 worker** để quan sát xử lý đồng thời.

Tab dùng đúng Scheduler và ProcessPoolExecutor chung của API, không tạo engine hoặc pool riêng. Các request được đăng ký thành một batch trước khi dispatch để mọi user cùng có mặt trong hàng đợi. Hàng đợi hiển thị tối đa **24 block chờ** theo ưu tiên tại thời điểm snapshot; tổng block vẫn được ghi đầy đủ. Worker hiển thị block đang được giao thực tế; tiến độ chỉ tăng khi block xử lý xong. Không có sleep để giả lập xử lý; chu kỳ cập nhật giao diện là 0,2 giây nên request rất ngắn có thể xong giữa hai lần cập nhật.

SRPT là xấp xỉ theo số mẫu chưa hoàn tất và chỉ chuyển tại ranh giới block. Không mặc định SRPT luôn thắng, đặc biệt với ít request hoặc nhiều worker. Khi Compare, tránh gửi thêm yêu cầu từ tab/API khác vì chúng cũng dùng chung pool; bộ nhớ đệm, tải máy và thứ tự chạy hai lượt có thể ảnh hưởng số đo. Đây là demo trực tiếp, không thay thế benchmark nhiều lần lặp.

## Phương pháp nén

| Giá trị | Quy trình | Khôi phục |
| --- | --- | --- |
| `huffman` | PCM → Huffman | Chính xác |
| `delta` | PCM → delta → Huffman | Chính xác |
| `quantized` | PCM → lượng tử hóa → Huffman | Mất mát khi Q > 1 |
| `quantized_delta` | PCM → lượng tử hóa → delta → Huffman | Cùng PCM với quantized tại cùng Q |

Thuật toán tự triển khai, không dùng thư viện codec có sẵn. Q: **1, 4, 16, 64, 256, 1024, 4096, 8192**; lossless luôn Q=1. Metadata có thể khiến SAC lớn hơn WAV; delta không đảm bảo luôn tốt hơn.

Đầu vào: **WAV PCM signed 16-bit, mono/stereo**. Giữ nguyên rate, frame, kênh và thứ tự kênh. Lossless bảo toàn PCM, không bảo toàn mọi chunk metadata phụ của container WAV.

Huffman dùng heap với phá hòa xác định, đóng gói bit MSB-first. Delta lưu mẫu đầu block, sai phân int32 và tổng tiền tố int64 để tránh tràn. Lượng tử hóa: `floor(x/Q)`; khôi phục `Q*q + floor(Q/2)`; thực hiện trước delta để tránh tích lũy sai số.

## Song song và scheduling

```mermaid
flowchart LR
    A[WAV gốc] --> B[Tách kênh và block]
    B --> C[Hàng đợi FCFS hoặc SRPT]
    C --> D[Pool CPU dùng chung]
    D --> E[Sắp kết quả theo kênh và block]
    E --> F[SAC hoặc WAV khôi phục]
```

Block: **1024/4096/16384/65536 mẫu mỗi kênh**. Pool: **1/2/4/8 worker**, không lồng pool, tối đa một future đang chạy mỗi slot. Mỗi block có codebook riêng và giải mã độc lập.

FCFS chọn yêu cầu đến sớm nhất còn block chờ. SRPT chọn yêu cầu ít **mẫu chưa hoàn tất** nhất, kể cả block đang chạy. Đây là xấp xỉ SRPT ở ranh giới block trên nhiều worker; block đang chạy không bị ngắt. Yêu cầu dài có thể chờ lâu hơn. Chỉ đổi cấu hình khi rảnh. API và demo chia sẻ scheduler.

## Thí nghiệm

```powershell
python benchmark.py --experiment lossless
python benchmark.py --experiment lossy
python benchmark.py --experiment parallel
python benchmark.py --experiment scheduling
python benchmark.py --experiment all
```

- **Lossless:** Huffman so với delta; CR, entropy, symbol, thời gian và PCM chính xác.
- **Lossy:** quantized so với quantized-delta tại cùng Q; CR, MSE, SNR và đối chiếu PCM.
- **Song song:** cùng các WAV gốc **trên 5 phút**, qua 1/2/4/8 worker; lưu `parallel_manifest.csv`. Đo thêm kích thước block.
- **Scheduling:** 2/4/8/16/32 yêu cầu, có very_short và very_long; burst/dynamic. FCFS/SRPT dùng cùng file, thứ tự, thời điểm đến dự kiến; lưu thời điểm đến thực. Không biến đổi WAV để rút ngắn thí nghiệm.

Ít nhất **3 lượt đo** mỗi cấu hình, warm-up thật trên mỗi worker. Chế độ rút gọn:

```powershell
python benchmark.py --experiment lossless --quick
```

Quick giảm file/cấu hình, giữ nguyên thời lượng WAV. Song song/scheduling vẫn cần file dài. Full ở `results/musan/`, quick ở `results/quick/`. Tùy chọn `--output`, `--manifest`; đường dẫn WAV tính từ gốc dự án. Không trộn khác manifest/chế độ trong cùng thư mục.

CSV giữ từng lượt; `config.json` ghi máy, seed, phiên bản, checksum manifest. Biểu đồ/`summary.md` tạo từ CSV. **Kết quả cũ đã xóa; cần đo lại trước khi kết luận trên MUSAN.** Full sweep có thể cần nhiều giờ.

## Chỉ số

| Chỉ số | Định nghĩa |
| --- | --- |
| CR | Byte WAV / byte SAC đầy đủ |
| Saving (%) | `(1 - SAC/WAV) * 100`, có thể âm |
| Metadata | Byte SAC trừ payload |
| MSE | Sai số bình phương trung bình, float64 |
| SNR (dB) | `10*log10(mean(original²)/MSE)` |
| Accuracy (%) | Tỷ lệ mẫu PCM khớp chính xác |
| Response (s) | Hoàn tất trừ thời điểm đến, gồm chuẩn bị và chờ |
| Worker (s) | Tổng thời gian chạy block, không gồm IPC/khởi tạo |
| Speedup / efficiency | `T1/Tp` và `(T1/Tp)/p` |
| Throughput | Byte đầu vào/giây hoặc yêu cầu hoàn tất/giây |

MB = 1.000.000 byte; dùng `perf_counter`. Thời gian API không gồm truyền mạng. SNR chính xác có thể vô cực; im lặng chính xác là không xác định. JSON biểu diễn rõ các trường hợp này.

## API và SAC

| Endpoint | Chức năng |
| --- | --- |
| `POST /api/compress` | WAV, method, q, block_size → request_id |
| `POST /api/decompress` | SAC → request_id |
| `GET /api/requests/{id}` | Trạng thái, tiến độ, thời gian |
| `GET /api/requests/{id}/result` | Tải đầu ra |
| `GET /api/system` | Cấu hình, hàng đợi, worker, sự kiện |

SAC v1, magic `SAC1`: header container `<4sBIBBQBIII`, block `<BIIiIIII`, bảng symbol/tần suất `<iI`, payload bit. Lưu rate, depth, channels, frames, method, block size/count và Q. Kiểm tra dữ liệu thiếu/thừa, trùng block, padding, checksum và miền mẫu. CRC32 bảo vệ thân block, không dùng xác thực.

Demo cục bộ không lưu bền trạng thái yêu cầu qua khởi động lại. Đầu ra ở `outputs/`; SAC lưu sẵn giải mã độc lập.

## Cấu trúc và giới hạn

```text
codec.py          WAV, Huffman, delta, lượng tử hóa, SAC
scheduler.py      Pool dùng chung và FCFS/SRPT
app.py            API, demo tiếng Việt, dạng sóng, timeline
multiuser.py      Tab nhiều user, snapshot trực quan và so sánh hai chính sách
dataset.py        Chọn, tải, xác minh MUSAN
benchmark.py      Thí nghiệm, CSV, biểu đồ, tổng hợp
test_codec.py     Kiểm thử codec, scheduler, API, giao diện
test_dataset.py   Kiểm thử lựa chọn, ranh giới, workload
test_multiuser.py Kiểm thử hàng đợi, workload, chỉ số và pool thực
data/musan/       WAV cục bộ, manifest, catalog, giấy phép, báo cáo
results/          Kết quả benchmark mới sau khi chạy
```

Seed/snapshot tái lập lựa chọn; thời gian phụ thuộc tải CPU, nhiệt độ và RAM. Chương trình giữ input/jobs trong bộ nhớ, xử lý bit bằng Python nên nhiều file dài có thể tốn RAM và thời gian. Ước lượng SRPT theo số mẫu chưa xét entropy/chi phí phương pháp. Đọc riêng phản hồi yêu cầu dài để đánh giá tính công bằng.

Kiểm thử dùng tín hiệu nhỏ có kiểm soát; không coi chúng là kết quả benchmark MUSAN. Chạy `pytest -q` để xác minh phiên bản hiện tại.

Phiên bản cập nhật đã vượt qua **103 kiểm thử**, bao gồm Multi-user Demo chạy qua pool thật, kiểm tra cùng workload cho hai scheduler và đối chiếu PCM giải nén ở chế độ lossless/lượng tử hóa. Đã kiểm tra trình duyệt với 4 user trên MUSAN gốc: một file 302 giây cùng ba file khoảng 1,2–1,4 giây; cả 8 request qua hai scheduler hoàn tất, file SAC tải được và giải nén khớp PCM gốc. Đã đo lossless quick trên ba loại âm thanh, mỗi cấu hình ba lượt; xem [kết quả kiểm tra rút gọn](results/quick/summary.md). Chưa chạy toàn bộ benchmark đầy đủ.
