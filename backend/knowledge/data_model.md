# Data Model bốn Mart

## Mart_Team_Usage

Phân tích tài nguyên được phân phối, tài nguyên đã sử dụng, lượt xem và doanh thu theo team. Grain chạy AI: một team trong một tháng (`team_usage`, `metric_month`).

## Mart_Resource_Channel

Phân tích lượt xem, doanh thu, tăng trưởng và mức sử dụng tài nguyên. Grain chạy AI: một tài nguyên trong một tháng (`resource_id`, `metric_month`). Có thể lọc theo dự án, dự án con và loại tài nguyên.

## Mart_Avg_SLA_Ord_Disribution

Phân tích số lượng tài nguyên và số ngày trung bình từ lúc PO được xác nhận đến lúc phân phối. Grain chạy AI: repository–sub-project–project–snapshot.

## Mart_Resources_Video_Channel

Ánh xạ tài nguyên với video, kênh, network, công ty và nhân sự. Grain chạy AI: resource–video–channel. Đây là quan hệ nhiều-nhiều; không cộng doanh thu sau khi join nếu chưa pre-aggregate đúng grain.

## Full DW scope

Schema `dw` chứa đầy đủ 45 bảng Dimension/Fact/Bridge canonical, bao gồm `Fact_Artist_Assignment` vừa được business xác nhận. Danh sách cột và mapping business name → physical name nằm trong `schema_manifest.json`.

## Controlled Text-to-SQL trên Dim–Fact

`execute_query_plan` không nhận SQL thô. AI chọn loại nguồn, dataset/Mart, dimension, metric, filter, metric filter, sort và limit. Backend kiểm tra lại plan, lấy join SQL/công thức đã version-control, parameterize giá trị rồi chạy bằng user read-only.

Các dataset hiện có: `Project_Hierarchy`, `Resource_Catalog`, `Youtube_Performance`, `Distribution_Usage`, `Production_Artist`, `Purchase_Orders`, `Resource_Cost`, `Distro_Performance`, `Resource_Revenue`, `Resource_Video_Lineage`, `Distribution_SLA`, `Cross_Source_Revenue`, `Music_Evaluation`.

`Youtube_Performance` pre-aggregate revenue và view theo video-tháng trước khi join. `Distro_Performance` pre-aggregate revenue và stream/view theo tháng–platform–ISRC–artist. `Cross_Source_Revenue` có thêm loại tài nguyên Thu mua/Sản xuất để so sánh doanh thu. Đây là guardrail chống nhân bản số liệu khi join hai Fact.
