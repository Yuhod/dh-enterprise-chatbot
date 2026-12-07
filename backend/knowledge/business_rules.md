# Quy tắc nghiệp vụ và truy vấn

1. Data Dictionary và KPI Catalog được coi là tài liệu business đã xác nhận.
2. PostgreSQL chỉ có hai schema ứng dụng: `dw` và `mart`; không lưu metadata/RAG trong database.
3. AI không được gửi SQL tự do. Truy vấn linh hoạt phải được biên dịch từ query plan và whitelist trong `semantic/semantic_model.json`.
4. Câu hỏi định nghĩa, grain, cột, quan hệ và công thức phải gọi RAG retrieval.
5. Câu hỏi định lượng ưu tiên bốn Mart; chỉ đọc Dim/Fact khi có join path và policy được phê duyệt.
6. Không thực hiện `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, đọc secret hoặc truy cập trực tiếp `dw` từ người dùng.
7. Khi “tốt nhất” không nêu KPI, phải hỏi lại: doanh thu, lượt xem, số kênh hay số video sử dụng.
8. ROI có định nghĩa nhưng chưa được phép trả số vì bốn Mart hiện tại chưa có chi phí cùng grain.
9. Forecast hiện là baseline trọng số ba tháng, không được mô tả là mô hình ML production.
10. Data Quality không thuộc scope hỏi đáp hiện tại; DW được coi là đầu vào đã kiểm nghiệm.
