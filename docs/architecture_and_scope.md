# Luồng tổng thể

1. Backend bảo đảm có đúng một admin bootstrap trong `dh_app`. Không có public registration; admin tạo tài khoản thường từ dashboard quản trị.
2. Người dùng đăng nhập trên Streamlit. FastAPI xác minh mật khẩu và phát bearer token ngẫu nhiên; chỉ hash của token được lưu trong `dh_app.auth.sessions`.
3. Tài khoản mới hoặc vừa được reset mật khẩu phải đổi mật khẩu tạm trước khi gọi API nghiệp vụ.
4. Người dùng chọn một hội thoại cũ hoặc tạo hội thoại mới. Mọi request riêng tư gửi bearer token, không gửi `user_id`. Admin có thể chọn một user để đọc lịch sử qua endpoint quản trị riêng, nhưng không có endpoint gửi câu hỏi thay user.
5. FastAPI xác thực token, lấy `user_id` phía server và chỉ đọc hội thoại có đúng chủ sở hữu trong `dh_app.chat`.
6. Backend nạp ngữ cảnh hội thoại, sau đó Agent xác định intent: RAG, Mart query, Dim–Fact query, advanced analytics, function ổn định hoặc forecast.
7. MCP gọi tool tương ứng. RAG tìm context trong tài liệu/index; câu định lượng được chuyển thành query plan.
8. Query compiler kiểm tra dataset/mart, dimension, metric, filter, HAVING, order, period và limit bằng whitelist.
9. Backend tự ghép join path đã đăng ký; PostgreSQL role `dh_demo_reader` chạy SELECT read-only trên `dh_demo.mart` hoặc `dh_demo.dw`.
10. Backend ghi exchange vào `dh_app.chat` bằng `user_id` đã xác thực rồi trả text, bảng, chart, nguồn và trace.

## Phân tách dữ liệu

| Database | Schema | Quyền ứng dụng | Nội dung |
|---|---|---|---|
| `dh_demo` | `dw`, `mart` | `dh_demo_reader`: chỉ đọc | Dữ liệu phân tích DH Media |
| `dh_app` | `auth` | `dh_app`: đọc/ghi | Người dùng, password hash, phiên và audit quản trị |
| `dh_app` | `chat` | `dh_app`: đọc/ghi | Hội thoại và tin nhắn theo chủ sở hữu |

Tách database vận hành khỏi database phân tích giúp tài khoản/chat không làm thay đổi mô hình dữ liệu nghiệp vụ. Dùng hai schema trong cùng `dh_app` cho phép khóa ngoại `chat.conversations.user_id -> auth.users.id` và transaction nhất quán.

## Ranh giới bảo mật

- `POST /api/chat`, `/api/conversations/*` và `/api/tools` đều yêu cầu bearer token hợp lệ và đã hoàn tất đổi mật khẩu tạm.
- `/api/admin/*` kiểm tra role ở backend; ẩn nút trên UI không phải là cơ chế phân quyền.
- API admin xem hội thoại chỉ hỗ trợ `GET`; việc chọn user khác sẽ khóa tạo/xóa hội thoại và khóa ô nhập ở UI.
- API tạo/sửa tài khoản chỉ chấp nhận Gmail hợp lệ; email được chuẩn hóa thành chữ thường trước khi lưu.
- Database có unique partial index trên role `admin`; API cũng cấm sửa/xóa admin duy nhất từ trang quản lý user.
- `session_id` chỉ định một hội thoại; nó không có quyền thay thế danh tính. Backend luôn lọc và kiểm tra `user_id` lấy từ token.
- Bộ nhớ ngữ cảnh của Agent dùng khóa ghép `user_id:session_id`, tránh lẫn context kể cả khi hai client gửi cùng `session_id`.
- Token gốc chỉ trả cho client tại thời điểm đăng nhập; database lưu SHA-256 để token có thể thu hồi khi đăng xuất hoặc bởi admin.
- Mật khẩu băm bằng `scrypt` với salt riêng. Đăng nhập sai được đếm và khóa tạm thời theo cấu hình.

## Phân ranh scope

- Toàn bộ 49 bảng được load vào DB để làm metadata/lineage và chuẩn bị mở rộng Text-to-SQL.
- KPI chuẩn ưu tiên bốn Mart. Các truy vấn Dim–Fact chạy qua 13 dataset trong `warehouse_model.json`; model không gửi SQL thô.
- Join hai Fact YouTube/Distro luôn pre-aggregate theo grain nguồn trước khi ghép.
- Function MCP chuyên biệt giữ các luồng demo quan trọng ổn định; các phép Pareto, percentile, cohort, anomaly, contribution, SLA và ROI dùng SQL template versioned.
- ROI định lượng pre-aggregate Fact doanh thu và Fact chi phí riêng theo resource-tháng trước khi join, tránh nhân bản số liệu.
- Quy doanh thu về nhân sự quản lý kênh chưa chạy cho tới khi business xác nhận attribution rule.
- Data Quality không nằm trong scope khách hàng hiện tại.
- Xác minh email, quy trình tự quên mật khẩu và MFA chưa thuộc scope phiên bản này; admin có thể cấp lại mật khẩu tạm.
