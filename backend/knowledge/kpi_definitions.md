# Định nghĩa KPI trong scope hiện tại

## Doanh thu

- Mã: `revenue`
- Công thức: `SUM(revenue)`
- Đơn vị: USD
- Nguồn: `mart.mart_resource_channel`, `mart.mart_team_usage`

## Lượt xem

- Mã: `views`
- Công thức: `SUM(view)`
- Đơn vị: view

## Tăng trưởng doanh thu tháng

- Mã: `growth_revenue_pct`
- Công thức: `100 * (revenue_current - revenue_previous) / NULLIF(revenue_previous, 0)`
- Đơn vị: phần trăm

## Tăng trưởng lượt xem tháng

- Mã: `growth_view_pct`
- Công thức: `100 * (view_current - view_previous) / NULLIF(view_previous, 0)`
- Đơn vị: phần trăm

## Tỷ lệ sử dụng tài nguyên

- Mã: `usage_rate_pct`
- Công thức: `100 * SUM(usage_resources) / NULLIF(SUM(distributed_resources), 0)`
- Grain: team-tháng

## RPM

- Mã: `rpm`
- Công thức: `1000 * SUM(revenue) / NULLIF(SUM(view), 0)`
- Đơn vị: USD/1.000 views
- Điều kiện: doanh thu và lượt xem phải cùng grain và cùng kỳ.

## SLA phân phối trung bình

- Mã: `avg_distribution_sla_days`
- Công thức Mart: trung bình gia quyền `sla_ord_distribution` theo `number_resources`.
- Đơn vị: ngày

## ROI

- Mã: `roi_pct`
- Định nghĩa: tỷ suất lợi nhuận trên chi phí đầu tư.
- Công thức khái niệm: `100 * (revenue - cost) / NULLIF(cost, 0)`.
- Trạng thái định lượng: chưa hỗ trợ vì bốn Mart chưa có cost cùng grain; chỉ trả định nghĩa.

## Forecast doanh thu

- Baseline: trung bình trọng số ba tháng gần nhất, trọng số 50%–30%–20%.
- Horizon: một tháng kế tiếp.
- Chưa phải mô hình ML production và chưa có khoảng tin cậy.
