# Báo cáo chuẩn bị dataset MUSAN

Seed: 232. Số WAV gốc: 250. Dung lượng: 1.144 GB.

| Nhóm thời lượng | Mục tiêu | Đã xác minh | Còn thiếu |

| --- | ---: | ---: | ---: |

| very_short | 50 | 50 | 0 |

| short | 50 | 50 | 0 |

| medium | 50 | 50 | 0 |

| long | 50 | 50 | 0 |

| very_long | 50 | 50 | 0 |

Phân loại: {'noise': 163, 'speech': 54, 'music': 33}.

Mục tiêu dung lượng 1–2 GB: đã đạt.

Xem report.json để biết lỗi và catalog.json để xem header ứng viên. Không biến đổi audio để bù nhóm thiếu.

Các khoảng: [1,10), [10,30), [30,60), [60,300), [300,900] giây. Một số nhóm ngắn chỉ có Noise; phân bố theo nguồn sẵn có.

Mẫu PCM, thời lượng, sample rate và số kênh được giữ nguyên. SHA256 đối chiếu metadata LFS của nguồn khi có.
