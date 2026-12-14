# Kiểm tra và sửa overhead Huffman

## Nguyên nhân đã xác minh

Đúng file gây lỗi là `speech-us-gov-0023.wav`: **19.200.252 byte**, dài 600,0065 giây. Với Delta + Huffman, block 16.384 mẫu, code baseline `1b2140e` tạo SAC **27.899.905 byte**, CR khoảng **0,688×**.

| Thành phần | Trước sửa (byte) | Sau sửa (byte) |
| --- | ---: | ---: |
| File Header | 32 | 32 |
| Block Headers: 586 × 29 | 16.994 | 16.994 |
| Codec Metadata riêng | 0 | 8 |
| Huffman Codebooks | 15.362.752 | 220.096 |
| Payload gồm padding | 12.520.127 | 13.120.933 |
| **Tổng SAC** | **27.899.905** | **13.358.063** |

Bitstream đã được bit packing MSB-first, không lưu mỗi bit thành byte/ký tự. **55% SAC là các bảng tần suất lặp theo block**; header chỉ khoảng 0,061%. Int32 cho sai phân trong RAM là cần thiết vì hiệu hai mẫu PCM16 có thể tới ±65.535. Mỗi mục `(symbol int32, frequency uint32)` 8 byte không sai về công thức; vấn đề là lưu lại hàng trăm lần.

Sau sửa, codebook chỉ còn **27.512 mục**, lưu một lần. Payload tăng khoảng 0,601 MB do dùng model toàn file thay cho model cục bộ, nhưng giảm khoảng 15,143 MB codebook; tổng SAC giảm **52,12%**, CR tăng **0,6882× → 1,4374×**. Đã giải nén và đối chiếu chính xác từng mẫu PCM ở cả ba lượt.

## Ba pipeline giữ nguyên theo đồ án

- Baseline: **PCM → Huffman**.
- Lossless: **PCM → Delta → Huffman**. Mỗi block lưu mẫu đầu `x[0]`; residual `x[i]-x[i-1]` tính bằng int32; decoder cộng dồn int64 rồi kiểm tra miền PCM trước khi về int16.
- Lossy: **PCM → Uniform Quantization → Huffman**. `z = floor(x/Q)`, khôi phục `Q*z + floor(Q/2)`. Với Q = 64, sai số khôi phục trừ gốc nằm trong **[-31, 32]**, trị tuyệt đối ≤ 32. Q = 1 khôi phục chính xác.

Không có Canonical Huffman, ZigZag, Rice, raw fallback hoặc thư viện nén thay thế trong pipeline mới. Min-Heap, DFS và công thức lượng tử hóa vẫn như cũ. Phương pháp `quantized_delta` cũ chỉ được giữ cho tương thích API/file và thí nghiệm lịch sử; ba lựa chọn demo và phép so sánh trong báo cáo này dùng đúng ba pipeline trên.

## Một bảng Huffman cho toàn file

1. `compression_jobs` đọc WAV và chia block như trước. Preprocess để thống kê tần suất tất cả symbol của file; với Delta, loại mẫu khởi tạo của từng block khỏi các residual cần mã hóa.
2. Dựng **một cây Min-Heap và bảng mã DFS** từ tần suất chung. Symbol được sắp tăng trước khi đưa vào heap; số thứ tự tăng dần phá hòa, giữ cách xử lý đồng tần suất xác định như bản cũ.
3. Các job giữ cùng một bảng mã theo file; worker chỉ transform và bit-pack block của mình. Không dựng lại cây trong worker và không tạo Worker Pool mới.
4. Ghi bảng tần suất **một lần** ngay sau file header. Mỗi block chỉ giữ metadata cần khôi phục độc lập và payload; mẫu đầu Delta vẫn ở block header.
5. Khi đọc SAC, kiểm tra bảng chung, dựng cây **một lần trong parent**, rồi truyền cây đó cho các job giải mã block song song. `ProcessPoolExecutor` truyền model qua IPC; đây là một model chung về nội dung, không phải chia sẻ bộ nhớ writable giữa các process.

Thời gian thống kê, dựng cây/bảng mã, đọc/ghi và serialization đều nằm trong Encoding/Decoding Time. Không chuyển chi phí dựng bảng ra ngoài vùng đo. Không sửa quy tắc FCFS/SRPT hoặc cách đếm công việc theo block; `scheduler.py` chỉ thêm cây đã đọc vào tham số job giải nén.

## Binary format và kiểm chứng

Encoder ghi **SAC v2**, vẫn magic `SAC1`; decoder đọc cả v1/v2. File header 32 byte và block header 29 byte giữ layout/offset để không ảnh hưởng scheduler. V2 thêm **8 byte Codec Metadata** (số symbol và CRC32 của bảng chung), sau đó một bảng `(int32 symbol, uint32 frequency)`. Flag trong block header cho biết payload dùng model chung; block không có codebook riêng.

CRC kiểm tra bảng chung và từng payload. Parser kiểm tra số symbol tổng, tổng số bit theo tần suất/độ dài mã, frame, kênh, block ID, kích thước và dữ liệu thừa/thiếu. Decoder kiểm tra padding, số mẫu, trạng thái cây và miền PCM. Tests xác nhận số lần dựng cây, xử lý đồng tần suất, đổi thứ tự block, âm biên ±32.768, stereo, file rỗng, SAC v1 và lỗi checksum.

Padding báo bằng bit để không đếm đôi byte cuối: **8 × (File Header + Block Headers + Codec Metadata + Codebooks) + Payload bits + Padding bits = 8 × SAC bytes**. Xem phân rã chính xác từng file trong CSV; không loại metadata khỏi CR.

## Thực nghiệm trước và sau

Xem [bảng số đo](measurements.md), [CSV tổng hợp](comparison.csv), CSV từng lượt `before.csv`, `after.csv`, manifest có SHA256 và cấu hình máy. Dùng **cùng 6 WAV MUSAN nguyên bản**, tổng 33,773450 MB, gồm speech/music/noise và file 19,2 MB gây lỗi; không cắt/ghép/lặp/resample. Đây là tập hồi quy, không phải full benchmark 250 file.

Mỗi phương pháp chạy **3 lượt mỗi file**, một worker tuần tự, cùng block 16.384 và lossy **Q = 64** trước/sau. Warm-up thật trước mỗi phương pháp. Encoding/decoding gồm toàn bộ chuẩn bị, dựng bảng/cây và đọc/ghi, không gồm tính quality metrics hay layout. Tổng thời gian là tổng trung bình từng file; CR = tổng byte WAV / tổng byte SAC; MSE/SNR gộp toàn bộ mẫu PCM. Không so trực tiếp thời gian tuần tự này với 6,180 giây của UI nhiều worker.

Kết quả tổng trên 6 WAV: Huffman **88,167 → 29,160 MB**, Delta + Huffman **57,893 → 24,995 MB**, Quantization + Huffman **18,056 → 15,270 MB**. Hai lossless có MSE = 0; lossy có cùng MSE **354,7615**, SNR **46,5299 dB** trước/sau. Riêng file 19,2 MB, lossy cho MSE **342,3273**, SNR **43,0723 dB**, giống phiên bản cũ ở Q = 64.

Thời gian không luôn giảm: tổng Encoding Time của lossy trong lượt đo này tăng **7,804 → 9,064 giây**. Alphabet sau lượng tử hóa vốn nhỏ nên dựng cây cục bộ rẻ; bước thống kê toàn file thêm một lượt preprocessing tuần tự. Hai lossless giảm tổng Encoding Time, cả ba giảm tổng Decoding Time; xem CSV từng lượt để thấy biến động tải máy. Không loại thời gian dựng bảng để tạo kết luận tăng tốc.

```powershell
python codec_audit.py --phase before
python codec_audit.py --phase after
python codec_audit.py --phase report
python -m pytest -q
```

`before` nạp đúng engine từ Git commit `1b2140e`, không giữ bản sao engine cũ trong source. Các phase xác minh SHA256 của cùng manifest; chạy lại một phase sẽ đo lại và ghi đè CSV của phase đó. Giữ block size và Q như nhau để chỉ đo ảnh hưởng của bảng Huffman chung; không tăng Q hoặc đổi block size để làm đẹp CR. File SAC/WAV tạm được giữ ngoài Git.

Một bảng chung làm giảm mạnh overhead nhưng có thể tăng payload so với các model cục bộ khi phân bố âm thanh thay đổi. File có entropy cao, ít lặp hoặc quá ngắn vẫn có thể **CR < 1** vì chi phí bảng chung/header vượt phần tiết kiệm. Không che giấu và không chuyển sang thuật toán khác khi gặp trường hợp đó.

Hai trường hợp còn CR < 1 sau sửa đều ở Huffman trực tiếp: `music-rfm-0003` **0,8750×** (bảng chung 335.280 byte) và `speech-us-gov-0109` **0,9052×** (193.152 byte). Payload nhỏ hơn PCM gốc, nhưng phần tiết kiệm chưa đủ trả chi phí bảng chung. Cả hai vẫn giải mã chính xác; không có fallback làm đẹp số đo.
