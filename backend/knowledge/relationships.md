# Join paths và cardinality

## Tài nguyên đến video và kênh

`dw.dim_stock.dh_stock_id → dw.fact_editing.dh_stock_id → dw.bridge_editing_vid.editing_code → dw.dim_video.video_id → dw.dim_channel.channel_id`.

Quan hệ có thể là many-to-many. Phải pre-aggregate view hoặc revenue theo grain nguồn trước khi join để tránh nhân bản số liệu. Với câu hỏi vận hành hiện tại, ưu tiên `mart.mart_resources_video_channel`.

## Tài nguyên đến dự án

`dw.dim_resource.repository_id → dw.dim_repository.sub_project_id → dw.dim_sub_project.project_id → dw.dim_project.project_id`. `dw.dim_stock` và `dw.dim_resources` cung cấp business key DH Stock cho các nguồn ERP, mua ngoài và legacy.

## Phân phối đến team

`dw.fact_distribution.team` là nguồn dimension `team_usage` của `mart.mart_team_usage`. Chuẩn hóa chữ hoa/thường, khoảng trắng và tên team cũ trước khi group by.

## Revenue/view đến resource

Ưu tiên `mart.mart_resource_channel`. Khi truy vết Fact, revenue/view phải được tổng hợp về cùng kỳ và cùng resource trước khi ghép với bridge/video.
