# Phạm vi Semantic Analytics

Hệ thống cho phép RAG đọc metadata của toàn bộ 49 bảng và 267 cột. Truy vấn định lượng ưu tiên bốn Mart trong `semantic/semantic_model.json`. Các Dim/Fact joins đã được kiểm thử chạy qua các dataset được đăng ký trong `semantic/warehouse_model.json`.

Các phép được phép: SELECT, filter, group by, HAVING trên metric, order by, Top N, N tháng gần nhất và so sánh kỳ. Model chỉ sinh query plan; backend mới là thành phần ghép join path và biên dịch SQL từ whitelist. Model không được gửi SQL thô vào PostgreSQL.

Phải hỏi lại khi từ “hiệu quả” hoặc “tốt nhất” chưa nêu KPI, tên thực thể khớp nhiều giá trị, hoặc người dùng yêu cầu ghép metric không cùng grain.

AI chỉ nhìn thấy một tool số liệu là `execute_query_plan`; tool này tự chuyển plan sang compiler Mart hoặc warehouse theo catalog. Function chuyên biệt chỉ giữ cho contribution/Pareto/cohort/anomaly/ROI đa Fact và forecast. Cách này giảm nhầm route giữa nhiều tool nhưng vẫn giữ SQL read-only và join path được kiểm soát.

Các dimension nghiệp vụ được loại `NULL` mặc định. Câu hỏi về entity phải trả cả mã và tên khi catalog có sẵn. Tỷ lệ sử dụng phải nằm trong 0–100%; khi dữ liệu Mart vi phạm miền này, hệ thống phải cảnh báo và ưu tiên tính theo `Distribution_Usage` bằng số tài nguyên distinct.
