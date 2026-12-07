\set ON_ERROR_STOP on
SET TIME ZONE 'Asia/Ho_Chi_Minh';

-- Role passwords come from the container environment (psql >= 15 \getenv).
-- Fallbacks match .env.example so a bare `psql -f` still works locally.
\getenv reader_password DEMO_READER_PASSWORD
\if :{?reader_password}
\else
\set reader_password dh_demo_reader_2026
\endif
\getenv app_password APP_DB_PASSWORD
\if :{?app_password}
\else
\set app_password dh_app_demo_2026
\endif

-- =============================================================================
-- DH MEDIA DEMO DATABASE
-- Consolidated DDL: schemas + DW/Mart tables + indexes + grants
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS dw;
CREATE SCHEMA IF NOT EXISTS mart;

COMMENT ON SCHEMA dw IS 'Full Dimension, Fact and Bridge scope from the business-confirmed Data Dictionary.';
COMMENT ON SCHEMA mart IS 'Four business-confirmed analytical Mart tables.';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dh_demo_reader') THEN
        CREATE ROLE dh_demo_reader LOGIN;
    END IF;
END
$$;

ALTER ROLE dh_demo_reader WITH LOGIN PASSWORD :'reader_password';
ALTER ROLE dh_demo_reader SET default_transaction_read_only = on;
ALTER ROLE dh_demo_reader SET statement_timeout = '10s';


CREATE TABLE IF NOT EXISTS dw.dim_company (
    company_id varchar(50) NOT NULL,
    company_name varchar(255) NOT NULL
);
COMMENT ON TABLE dw.dim_company IS 'Danh mục công ty trong hệ sinh thái DH Media, dùng để phân loại dữ liệu theo đơn vị order hoặc được phân phối.';
COMMENT ON COLUMN dw.dim_company.company_id IS 'Mã công ty';
COMMENT ON COLUMN dw.dim_company.company_name IS 'Tên công ty';

CREATE TABLE IF NOT EXISTS dw.dim_department (
    department_id varchar(50) NOT NULL,
    company_id varchar(50) NOT NULL,
    department_name varchar(255) NOT NULL
);
COMMENT ON TABLE dw.dim_department IS 'Danh mục phòng ban thuộc các công ty, phục vụ phân tích hoạt động theo cơ cấu tổ chức.';
COMMENT ON COLUMN dw.dim_department.department_id IS 'Mã phòng ban';
COMMENT ON COLUMN dw.dim_department.company_id IS 'Mã công ty';
COMMENT ON COLUMN dw.dim_department.department_name IS 'Tên phòng ban';

CREATE TABLE IF NOT EXISTS dw.dim_order_employee (
    order_employee_id text NOT NULL,
    department_id text NOT NULL,
    employee_name text NOT NULL,
    position bigint,
    role text,
    team text
);
COMMENT ON TABLE dw.dim_order_employee IS 'Danh mục nhân viên tạo yêu cầu đặt hàng (Order) hoặc PO trong hệ thống sản xuất.';
COMMENT ON COLUMN dw.dim_order_employee.order_employee_id IS 'Mã nhân viên order';
COMMENT ON COLUMN dw.dim_order_employee.department_id IS 'Mã phòng ban của nhân viên order';
COMMENT ON COLUMN dw.dim_order_employee.employee_name IS 'Tên nhân viên order';
COMMENT ON COLUMN dw.dim_order_employee.position IS '1:1';
COMMENT ON COLUMN dw.dim_order_employee.role IS 'Chức vụ';
COMMENT ON COLUMN dw.dim_order_employee.team IS 'Team';

CREATE TABLE IF NOT EXISTS dw.dim_project (
    project_id varchar(50) NOT NULL,
    project_name varchar(255),
    status varchar(255),
    note varchar(50)
);
COMMENT ON TABLE dw.dim_project IS 'Danh mục dự án/chương trình sản xuất nội dung của DH Media.';
COMMENT ON COLUMN dw.dim_project.project_id IS 'Mã dự án';
COMMENT ON COLUMN dw.dim_project.project_name IS 'Tên dự án';
COMMENT ON COLUMN dw.dim_project.status IS 'Trạng thái';
COMMENT ON COLUMN dw.dim_project.note IS 'Ghi chú';

CREATE TABLE IF NOT EXISTS dw.dim_sub_project (
    sub_project_id varchar(50) NOT NULL,
    project_id varchar(50),
    sub_project_name varchar(255),
    description text,
    project varchar(50)
);
COMMENT ON TABLE dw.dim_sub_project IS 'Danh mục dự án con thuộc từng dự án chính, phục vụ quản lý các dòng nhạc cụ thể trong từng dự án.';
COMMENT ON COLUMN dw.dim_sub_project.sub_project_id IS 'Mã dự án con';
COMMENT ON COLUMN dw.dim_sub_project.project_id IS 'Mã dự án';
COMMENT ON COLUMN dw.dim_sub_project.sub_project_name IS 'Tên dự án con';
COMMENT ON COLUMN dw.dim_sub_project.description IS '1:1';
COMMENT ON COLUMN dw.dim_sub_project.project IS 'Dự án';

CREATE TABLE IF NOT EXISTS dw.dim_repository (
    repository_id varchar(50) NOT NULL,
    sub_project_id varchar(50),
    repository_name varchar(255),
    project varchar(50),
    note varchar(50)
);
COMMENT ON TABLE dw.dim_repository IS 'Danh mục kho lưu trữ tài nguyên thuộc các dự án và dự án con.';
COMMENT ON COLUMN dw.dim_repository.repository_id IS 'Mã kho';
COMMENT ON COLUMN dw.dim_repository.sub_project_id IS 'Mã dự án con';
COMMENT ON COLUMN dw.dim_repository.repository_name IS 'Tên kho';
COMMENT ON COLUMN dw.dim_repository.project IS 'Dự án';
COMMENT ON COLUMN dw.dim_repository.note IS 'Ghi chú';

CREATE TABLE IF NOT EXISTS dw.dim_resource (
    resource_id varchar(50) NOT NULL,
    repository_id varchar(50),
    resource_name varchar(255),
    acceptance_score numeric(18,2),
    acceptance_cost numeric(18,2),
    acceptance_date date,
    production_plan_detail_id varchar(50),
    status varchar(255),
    so_id text,
    po_detail_id text,
    song_code text,
    project_id varchar(50),
    po_id text
);
COMMENT ON TABLE dw.dim_resource IS 'Danh mục tài nguyên nội dung (nhạc, video, footage...) được sản xuất hoặc sử dụng trong hệ thống.';
COMMENT ON COLUMN dw.dim_resource.resource_id IS 'Mã tài nguyên';
COMMENT ON COLUMN dw.dim_resource.repository_id IS 'Mã kho';
COMMENT ON COLUMN dw.dim_resource.resource_name IS 'Tên tài nguyên';
COMMENT ON COLUMN dw.dim_resource.acceptance_score IS 'Điểm nghiệm thu';
COMMENT ON COLUMN dw.dim_resource.acceptance_cost IS 'Chi phí nghiệm thu';
COMMENT ON COLUMN dw.dim_resource.acceptance_date IS 'Ngày nghiệm thu';
COMMENT ON COLUMN dw.dim_resource.production_plan_detail_id IS 'Mã chi tiết kế hoạch sản xuất';
COMMENT ON COLUMN dw.dim_resource.status IS 'Trạng thái';
COMMENT ON COLUMN dw.dim_resource.so_id IS 'Mã Sale Order nối sang bảng Dim_SO';
COMMENT ON COLUMN dw.dim_resource.po_detail_id IS 'FK → purchase_order_line';
COMMENT ON COLUMN dw.dim_resource.song_code IS '1:1';
COMMENT ON COLUMN dw.dim_resource.project_id IS 'Mã dự án';
COMMENT ON COLUMN dw.dim_resource.po_id IS 'Mã Purchase Order nối sang bảng Dim_PO';

CREATE TABLE IF NOT EXISTS dw.dim_purchased_resource (
    dh_stock_id text,
    resources_name text,
    repository_id text,
    partner_id text,
    buy_date text,
    repository_type text,
    sub_project_id text
);
COMMENT ON TABLE dw.dim_purchased_resource IS 'Danh mục tài nguyên được mua từ bên ngoài hoặc đối tác, phục vụ theo dõi quy trình thu mua.';
COMMENT ON COLUMN dw.dim_purchased_resource.dh_stock_id IS 'Mã DH Stock của TN đó';
COMMENT ON COLUMN dw.dim_purchased_resource.resources_name IS 'Tên TN đó';
COMMENT ON COLUMN dw.dim_purchased_resource.repository_id IS 'Mã kho';
COMMENT ON COLUMN dw.dim_purchased_resource.partner_id IS 'Mã đối tác';
COMMENT ON COLUMN dw.dim_purchased_resource.buy_date IS 'Ngày mua';
COMMENT ON COLUMN dw.dim_purchased_resource.repository_type IS 'Loại kho (Trả 1 lần hay trả nhiều lần)';
COMMENT ON COLUMN dw.dim_purchased_resource.sub_project_id IS 'Lấy mã của "Không có dự án con" ứng với từng dự án trong file 
Mapping từ repository sang sheet nguồn thu mua | Thông tin kho nhạc thu mua để lấy ra dự án sau đó tìm các mã của dự án con "Không có dự án con" ứng với từng dự án trong bảng dim sub project';

CREATE TABLE IF NOT EXISTS dw.dim_channel (
    channel_id varchar(50) NOT NULL,
    channel_name varchar(255),
    company_name text,
    employee_name varchar(255),
    project_id text,
    sub_project_id text,
    link text,
    network text,
    company varchar(50)
);
COMMENT ON TABLE dw.dim_channel IS 'Danh mục kênh YouTube hoặc nền tảng phân phối nội dung do DH Media quản lý.';
COMMENT ON COLUMN dw.dim_channel.channel_id IS 'Mã kênh';
COMMENT ON COLUMN dw.dim_channel.channel_name IS 'Tên kênh';
COMMENT ON COLUMN dw.dim_channel.company_name IS '1:1';
COMMENT ON COLUMN dw.dim_channel.employee_name IS 'Tên nhân viên';
COMMENT ON COLUMN dw.dim_channel.project_id IS 'Mã dự án';
COMMENT ON COLUMN dw.dim_channel.sub_project_id IS 'Mã dự án con';
COMMENT ON COLUMN dw.dim_channel.link IS 'Link kênh';
COMMENT ON COLUMN dw.dim_channel.network IS 'Map id trong bảng network vào networkid trong bảng cms và lấy id trong bảng cms map sang trường cmsid của bảng channel_deal để map với channelid';
COMMENT ON COLUMN dw.dim_channel.company IS 'Công ty';

CREATE TABLE IF NOT EXISTS dw.dim_artist (
    artist_id varchar(255) NOT NULL,
    artist_name varchar(255)
);
COMMENT ON TABLE dw.dim_artist IS 'Danh mục các nghệ sĩ từ báo cáo distro';
COMMENT ON COLUMN dw.dim_artist.artist_id IS 'Mã nghệ sĩ';
COMMENT ON COLUMN dw.dim_artist.artist_name IS 'Tên nghệ sĩ';

CREATE TABLE IF NOT EXISTS dw.dim_platform (
    platform_id varchar(255) NOT NULL,
    platform_name varchar(255)
);
COMMENT ON TABLE dw.dim_platform IS 'Danh mục các nền tảng phát hành nhạc từ báo cáo distro';
COMMENT ON COLUMN dw.dim_platform.platform_id IS 'Mã nền tảng';
COMMENT ON COLUMN dw.dim_platform.platform_name IS 'Tên nền tảng';

CREATE TABLE IF NOT EXISTS dw.dim_net (
    net_id varchar(50) NOT NULL,
    net_name varchar(255)
);
COMMENT ON TABLE dw.dim_net IS 'Danh mục các NET để bật kênh';
COMMENT ON COLUMN dw.dim_net.net_id IS 'Mã NET';
COMMENT ON COLUMN dw.dim_net.net_name IS 'Tên NET';

CREATE TABLE IF NOT EXISTS dw.dim_partners (
    partner_id varchar(50) NOT NULL,
    partner_name varchar(255)
);
COMMENT ON TABLE dw.dim_partners IS 'Danh mục các đối tác (Đối với tài nguyên thu mua)';
COMMENT ON COLUMN dw.dim_partners.partner_id IS 'Mã đối tác';
COMMENT ON COLUMN dw.dim_partners.partner_name IS 'Tên đối tác';

CREATE TABLE IF NOT EXISTS dw.dim_video (
    video_id varchar(50) NOT NULL,
    channel_id varchar(50),
    video_url varchar(500),
    published_date date,
    video_name text
);
COMMENT ON TABLE dw.dim_video IS 'Danh mục video được đăng tải trên các kênh, chứa thông tin metadata của video (Trong mô tả của video có mã ISRC).';
COMMENT ON COLUMN dw.dim_video.video_id IS 'Mã video';
COMMENT ON COLUMN dw.dim_video.channel_id IS 'Mã kênh';
COMMENT ON COLUMN dw.dim_video.video_url IS 'Đường dẫn video';
COMMENT ON COLUMN dw.dim_video.published_date IS 'Ngày phát hành';
COMMENT ON COLUMN dw.dim_video.video_name IS 'Tên video';

CREATE TABLE IF NOT EXISTS dw.dim_stock (
    dh_stock_id varchar(50) NOT NULL,
    name text,
    isrc varchar(50),
    stock_stored_date date,
    resource_age_days varchar(50),
    status varchar(255)
);
COMMENT ON TABLE dw.dim_stock IS 'Danh mục các tài nguyên được lưu trữ trên DH Stock đã nghiệm thu và sẵn sàng khai thác.';
COMMENT ON COLUMN dw.dim_stock.dh_stock_id IS 'Mã DH Stock';
COMMENT ON COLUMN dw.dim_stock.name IS '1:1';
COMMENT ON COLUMN dw.dim_stock.isrc IS 'Mã ISRC';
COMMENT ON COLUMN dw.dim_stock.stock_stored_date IS 'Ngày lưu kho';
COMMENT ON COLUMN dw.dim_stock.resource_age_days IS 'Số ngày tồn kho tài nguyên';
COMMENT ON COLUMN dw.dim_stock.status IS 'Trạng thái';

CREATE TABLE IF NOT EXISTS dw.dim_distributed_employee (
    emp_id text,
    department_id text,
    emp_name text,
    team text,
    role text
);
COMMENT ON TABLE dw.dim_distributed_employee IS 'Danh mục nhân viên nhận tài nguyên từ DH Stock để sử dụng hoặc khai thác.';
COMMENT ON COLUMN dw.dim_distributed_employee.emp_id IS 'Mã nhân viên được phân phối';
COMMENT ON COLUMN dw.dim_distributed_employee.department_id IS 'Phòng ban';
COMMENT ON COLUMN dw.dim_distributed_employee.emp_name IS 'Tên nhân viên';
COMMENT ON COLUMN dw.dim_distributed_employee.team IS 'Team';
COMMENT ON COLUMN dw.dim_distributed_employee.role IS 'Chức vụ';

CREATE TABLE IF NOT EXISTS dw.dim_resource_before_erp (
    isrc text,
    resource_name text,
    aceptance_score text,
    aceptance_price text,
    a_and_r text,
    artist text,
    subproject_id text,
    resource_id text
);
COMMENT ON TABLE dw.dim_resource_before_erp IS 'Danh mục tài nguyên lịch sử được tạo trước khi triển khai ERP.';
COMMENT ON COLUMN dw.dim_resource_before_erp.isrc IS 'ISRC';
COMMENT ON COLUMN dw.dim_resource_before_erp.resource_name IS 'Tên TN đó';
COMMENT ON COLUMN dw.dim_resource_before_erp.aceptance_score IS 'Điểm nghiệm thu';
COMMENT ON COLUMN dw.dim_resource_before_erp.aceptance_price IS 'Giá nghiệm thu';
COMMENT ON COLUMN dw.dim_resource_before_erp.a_and_r IS 'A&R phụ trách';
COMMENT ON COLUMN dw.dim_resource_before_erp.artist IS 'Nghệ sĩ';
COMMENT ON COLUMN dw.dim_resource_before_erp.subproject_id IS 'Map từ Subgerne trong file mapping theo tên sang dim sub project để lấy ra các subproject id của từng subgerne';
COMMENT ON COLUMN dw.dim_resource_before_erp.resource_id IS 'Mã TN trước khi có ERP';

CREATE TABLE IF NOT EXISTS dw.dim_purchase_order (
    po_id varchar(50) NOT NULL,
    po_created_date date,
    order_employee_id varchar(50),
    ordering_company varchar(50),
    status varchar(255),
    po_confirmed_date date
);
COMMENT ON TABLE dw.dim_purchase_order IS 'Dữ liệu phát sinh đơn đặt hàng (Purchase Order), ghi nhận yêu cầu sản xuất hoặc thu mua tài nguyên.';
COMMENT ON COLUMN dw.dim_purchase_order.po_id IS 'Mã PO';
COMMENT ON COLUMN dw.dim_purchase_order.po_created_date IS 'Ngày tạo PO';
COMMENT ON COLUMN dw.dim_purchase_order.order_employee_id IS 'Mã nhân viên đặt hàng';
COMMENT ON COLUMN dw.dim_purchase_order.ordering_company IS 'Công ty đặt hàng';
COMMENT ON COLUMN dw.dim_purchase_order.status IS 'Trạng thái (Nháp, Xác nhận, Từ chối.... (còn nữa)';
COMMENT ON COLUMN dw.dim_purchase_order.po_confirmed_date IS 'Ngày xác nhận PO';

CREATE TABLE IF NOT EXISTS dw.dim_sale_order (
    so_id varchar(50) NOT NULL,
    po_id varchar(50),
    so_created_date date,
    so_confirmed_date date,
    status varchar(255)
);
COMMENT ON TABLE dw.dim_sale_order IS 'Dữ liệu phát sinh lệnh sản xuất (Sales Order), theo dõi quá trình thực hiện yêu cầu từ PO.';
COMMENT ON COLUMN dw.dim_sale_order.so_id IS 'Mã SO';
COMMENT ON COLUMN dw.dim_sale_order.po_id IS 'Mã PO';
COMMENT ON COLUMN dw.dim_sale_order.so_created_date IS 'Ngày tạo SO';
COMMENT ON COLUMN dw.dim_sale_order.so_confirmed_date IS 'Ngày xác nhận SO';
COMMENT ON COLUMN dw.dim_sale_order.status IS 'Trạng thái';

CREATE TABLE IF NOT EXISTS dw.fact_sale_order_detail (
    so_detail_id varchar(50) NOT NULL,
    so_id varchar(50),
    repository varchar(50),
    song_qty numeric(20),
    deadline varchar(50),
    expected_score numeric(18,2),
    production_qty numeric(20),
    pending_qty numeric(20)
);
COMMENT ON TABLE dw.fact_sale_order_detail IS 'Chi tiết từng hạng mục sản xuất trong SO, bao gồm số lượng, deadline và hình thức sử dụng.';
COMMENT ON COLUMN dw.fact_sale_order_detail.so_detail_id IS 'Mã chi tiết SO';
COMMENT ON COLUMN dw.fact_sale_order_detail.so_id IS 'Mã SO';
COMMENT ON COLUMN dw.fact_sale_order_detail.repository IS 'Kho tài nguyên';
COMMENT ON COLUMN dw.fact_sale_order_detail.song_qty IS 'Số lượng bài hát';
COMMENT ON COLUMN dw.fact_sale_order_detail.deadline IS 'Hạn hoàn thành';
COMMENT ON COLUMN dw.fact_sale_order_detail.expected_score IS 'Điểm kỳ vọng';
COMMENT ON COLUMN dw.fact_sale_order_detail.production_qty IS 'Số lượng sản xuất';
COMMENT ON COLUMN dw.fact_sale_order_detail.pending_qty IS 'Số lượng chờ';

CREATE TABLE IF NOT EXISTS dw.fact_production_plan (
    production_plan_id varchar(50) NOT NULL,
    plan_name varchar(255),
    created_date date,
    production_month date,
    status varchar(255),
    created_by varchar(50)
);
COMMENT ON TABLE dw.fact_production_plan IS 'Dữ liệu kế hoạch sản xuất tổng thể, theo dõi tiến độ và trạng thái sản xuất.';
COMMENT ON COLUMN dw.fact_production_plan.production_plan_id IS 'Mã kế hoạch sản xuất';
COMMENT ON COLUMN dw.fact_production_plan.plan_name IS 'Tên kế hoạch sản xuất';
COMMENT ON COLUMN dw.fact_production_plan.created_date IS 'Ngày tạo';
COMMENT ON COLUMN dw.fact_production_plan.production_month IS 'Tháng sản xuất';
COMMENT ON COLUMN dw.fact_production_plan.status IS 'Trạng thái';
COMMENT ON COLUMN dw.fact_production_plan.created_by IS 'Người tạo';

CREATE TABLE IF NOT EXISTS dw.fact_production_plan_detail (
    production_plan_detail_id varchar(50) NOT NULL,
    production_plan_id varchar(50),
    so_detail_id varchar(50),
    production_manager varchar(50),
    ar_manager varchar(50),
    status text
);
COMMENT ON TABLE dw.fact_production_plan_detail IS 'Chi tiết tài nguyên thuộc từng kế hoạch sản xuất, phục vụ theo dõi nghiệm thu và tiến độ.';
COMMENT ON COLUMN dw.fact_production_plan_detail.production_plan_detail_id IS 'Mã chi tiết kế hoạch sản xuất';
COMMENT ON COLUMN dw.fact_production_plan_detail.production_plan_id IS 'Mã kế hoạch sản xuất';
COMMENT ON COLUMN dw.fact_production_plan_detail.so_detail_id IS 'Mã SO Detail';
COMMENT ON COLUMN dw.fact_production_plan_detail.production_manager IS 'Quản lý sản xuất';
COMMENT ON COLUMN dw.fact_production_plan_detail.ar_manager IS 'A&R phụ trách';
COMMENT ON COLUMN dw.fact_production_plan_detail.status IS '1:1';

CREATE TABLE IF NOT EXISTS dw.fact_artist_assignment (
    production_plan_detail_id varchar(50) NOT NULL,
    artist_id varchar(255),
    artist_name varchar(255)
);
COMMENT ON TABLE dw.fact_artist_assignment IS 'Ghi nhận nghệ sĩ được phân công cho từng chi tiết kế hoạch sản xuất.';
COMMENT ON COLUMN dw.fact_artist_assignment.production_plan_detail_id IS 'Mã chi tiết kế hoạch sản xuất';
COMMENT ON COLUMN dw.fact_artist_assignment.artist_id IS 'Mã nghệ sĩ';
COMMENT ON COLUMN dw.fact_artist_assignment.artist_name IS 'Tên nghệ sĩ';

CREATE TABLE IF NOT EXISTS dw.fact_editing (
    editing_id varchar(50) NOT NULL,
    editing_code varchar(50),
    dh_stock_id varchar(50),
    position varchar(50),
    duration numeric(20)
);
COMMENT ON TABLE dw.fact_editing IS 'Dữ liệu sử dụng tài nguyên DH Stock để biên tập và tạo thành phẩm video.';
COMMENT ON COLUMN dw.fact_editing.editing_id IS 'Mã biên tập';
COMMENT ON COLUMN dw.fact_editing.editing_code IS 'Mã biên tập';
COMMENT ON COLUMN dw.fact_editing.dh_stock_id IS 'Mã DH Stock';
COMMENT ON COLUMN dw.fact_editing.position IS 'Vị trí';
COMMENT ON COLUMN dw.fact_editing.duration IS 'Thời lượng';

CREATE TABLE IF NOT EXISTS dw.fact_music_evaluation (
    music_evaluation_id varchar(50) NOT NULL,
    resource_id varchar(50),
    version varchar(50),
    internal_score numeric(18,2),
    marketing_score numeric(18,2),
    status varchar(255),
    comment varchar(255),
    review_date date
);
COMMENT ON TABLE dw.fact_music_evaluation IS 'Kết quả đánh giá chất lượng tài nguyên âm nhạc sau sản xuất theo các tiêu chí nội bộ và marketing.';
COMMENT ON COLUMN dw.fact_music_evaluation.music_evaluation_id IS 'Mã chấm nhạc';
COMMENT ON COLUMN dw.fact_music_evaluation.resource_id IS 'Mã tài nguyên';
COMMENT ON COLUMN dw.fact_music_evaluation.version IS 'Phiên bản';
COMMENT ON COLUMN dw.fact_music_evaluation.internal_score IS 'Điểm nội bộ';
COMMENT ON COLUMN dw.fact_music_evaluation.marketing_score IS 'Điểm Marketing';
COMMENT ON COLUMN dw.fact_music_evaluation.status IS 'Trạng thái';
COMMENT ON COLUMN dw.fact_music_evaluation.comment IS 'Nhận xét';
COMMENT ON COLUMN dw.fact_music_evaluation.review_date IS 'Ngày nhận xét';

CREATE TABLE IF NOT EXISTS dw.fact_evaluation_assignment (
    music_evaluation_id varchar(50) NOT NULL,
    reviewer_id varchar(50),
    score numeric(18,2),
    reviewer_name varchar(255)
);
COMMENT ON TABLE dw.fact_evaluation_assignment IS 'Ghi nhận việc phân công nhân sự thực hiện chấm điểm tài nguyên âm nhạc.';
COMMENT ON COLUMN dw.fact_evaluation_assignment.music_evaluation_id IS 'Mã chấm nhạc';
COMMENT ON COLUMN dw.fact_evaluation_assignment.reviewer_id IS 'Mã người chấm';
COMMENT ON COLUMN dw.fact_evaluation_assignment.score IS 'Điểm';
COMMENT ON COLUMN dw.fact_evaluation_assignment.reviewer_name IS 'Tên người chấm';

CREATE TABLE IF NOT EXISTS dw.fact_distribution (
    distribution_id varchar(50) NOT NULL,
    dh_stock_id varchar(50),
    distribution_date date,
    recipient_company varchar(50),
    department varchar(50),
    team varchar(50),
    employee varchar(50),
    distributed_employee_id varchar(50)
);
COMMENT ON TABLE dw.fact_distribution IS 'Dữ liệu phân phối tài nguyên từ DH Stock đến các bộ phận, nhân sự hoặc kênh khai thác.';
COMMENT ON COLUMN dw.fact_distribution.distribution_id IS 'Mã phân phối';
COMMENT ON COLUMN dw.fact_distribution.dh_stock_id IS 'Mã DH Stock';
COMMENT ON COLUMN dw.fact_distribution.distribution_date IS 'Ngày phân phối';
COMMENT ON COLUMN dw.fact_distribution.recipient_company IS 'Công ty nhận phân phối';
COMMENT ON COLUMN dw.fact_distribution.department IS 'Phòng ban';
COMMENT ON COLUMN dw.fact_distribution.team IS 'Nhóm làm việc';
COMMENT ON COLUMN dw.fact_distribution.employee IS 'Nhân sự';
COMMENT ON COLUMN dw.fact_distribution.distributed_employee_id IS 'Mã nhân viên được phân phối';

CREATE TABLE IF NOT EXISTS dw.fact_label_operation (
    resource_id varchar(50) NOT NULL,
    release_status varchar(255),
    release_date date,
    acceptance_url varchar(500),
    isrc varchar(50),
    distributor varchar(50)
);
COMMENT ON TABLE dw.fact_label_operation IS 'Dữ liệu vận hành phát hành nhạc, cấp mã ISRC và quản lý trạng thái phát hành tài nguyên.';
COMMENT ON COLUMN dw.fact_label_operation.resource_id IS 'Mã tài nguyên';
COMMENT ON COLUMN dw.fact_label_operation.release_status IS 'Trạng thái phát hành';
COMMENT ON COLUMN dw.fact_label_operation.release_date IS 'Ngày phát hành';
COMMENT ON COLUMN dw.fact_label_operation.acceptance_url IS 'Đường dẫn nghiệm thu';
COMMENT ON COLUMN dw.fact_label_operation.isrc IS 'Mã ISRC';
COMMENT ON COLUMN dw.fact_label_operation.distributor IS 'Nhà phân phối';

CREATE TABLE IF NOT EXISTS dw.fact_youtube_operation (
    dh_stock_id varchar(50) NOT NULL,
    isrc varchar(50),
    cid varchar(50),
    net varchar(50),
    stock_url varchar(500),
    submitted_date date
);
COMMENT ON TABLE dw.fact_youtube_operation IS 'Dữ liệu vận hành YouTube bao gồm CID, ISRC, Net và thông tin upload lên hệ thống YouTube.';
COMMENT ON COLUMN dw.fact_youtube_operation.dh_stock_id IS 'Mã DH Stock';
COMMENT ON COLUMN dw.fact_youtube_operation.isrc IS 'Mã ISRC';
COMMENT ON COLUMN dw.fact_youtube_operation.cid IS 'Content ID';
COMMENT ON COLUMN dw.fact_youtube_operation.net IS 'NET';
COMMENT ON COLUMN dw.fact_youtube_operation.stock_url IS 'Đường dẫn DH Stock';
COMMENT ON COLUMN dw.fact_youtube_operation.submitted_date IS 'Ngày gửi';

CREATE TABLE IF NOT EXISTS dw.fact_revenue_yt (
    revenue_id numeric(18,2) NOT NULL,
    video_id varchar(50),
    revenue_amount numeric(18,2),
    revenue_date date
);
COMMENT ON TABLE dw.fact_revenue_yt IS 'Dữ liệu doanh thu phát sinh từ video hoặc tài nguyên trên Youtube.';
COMMENT ON COLUMN dw.fact_revenue_yt.revenue_id IS 'Mã doanh thu';
COMMENT ON COLUMN dw.fact_revenue_yt.video_id IS 'Mã video';
COMMENT ON COLUMN dw.fact_revenue_yt.revenue_amount IS 'Doanh thu';
COMMENT ON COLUMN dw.fact_revenue_yt.revenue_date IS 'Ngày ghi nhận doanh thu';

CREATE TABLE IF NOT EXISTS dw.fact_view_yt (
    view_id varchar(50) NOT NULL,
    video_id varchar(50),
    view_count numeric(20),
    recorded_date date,
    rpm numeric(18,2),
    average_watch_time varchar(50),
    average_view_rate varchar(50)
);
COMMENT ON TABLE dw.fact_view_yt IS 'Dữ liệu lượt xem và các chỉ số hiệu suất video trên Youtube theo thời gian.';
COMMENT ON COLUMN dw.fact_view_yt.view_id IS 'Mã lượt xem';
COMMENT ON COLUMN dw.fact_view_yt.video_id IS 'Mã video';
COMMENT ON COLUMN dw.fact_view_yt.view_count IS 'Số lượt xem';
COMMENT ON COLUMN dw.fact_view_yt.recorded_date IS 'Ngày ghi nhận';
COMMENT ON COLUMN dw.fact_view_yt.rpm IS 'Doanh thu trên 1.000 lượt xem (RPM)';
COMMENT ON COLUMN dw.fact_view_yt.average_watch_time IS 'Thời gian xem trung bình';
COMMENT ON COLUMN dw.fact_view_yt.average_view_rate IS 'Tỷ lệ xem trung bình';

CREATE TABLE IF NOT EXISTS dw.fact_purchase_cost (
    cost_id numeric(18,2) NOT NULL,
    resource_id varchar(50),
    total_cost numeric(18,2),
    additional_cost numeric(18,2),
    incurred_datetime date
);
COMMENT ON TABLE dw.fact_purchase_cost IS 'Dữ liệu chi phí phát sinh liên quan đến hoạt động thu mua tài nguyên.';
COMMENT ON COLUMN dw.fact_purchase_cost.cost_id IS 'Mã chi phí';
COMMENT ON COLUMN dw.fact_purchase_cost.resource_id IS 'Mã tài nguyên';
COMMENT ON COLUMN dw.fact_purchase_cost.total_cost IS 'Tổng chi phí';
COMMENT ON COLUMN dw.fact_purchase_cost.additional_cost IS 'Chi phí phát sinh';
COMMENT ON COLUMN dw.fact_purchase_cost.incurred_datetime IS 'Thời gian phát sinh';

CREATE TABLE IF NOT EXISTS dw.fact_view_stream_distro (
    id varchar(50) NOT NULL,
    stream_count numeric(20),
    recorded_date date,
    platform varchar(255),
    isrc varchar(50),
    artist varchar(255),
    view_count numeric(20)
);
COMMENT ON TABLE dw.fact_view_stream_distro IS 'Dữ liệu doanh thu phát sinh từ video hoặc tài nguyên trên các nền tảng phân phối.';
COMMENT ON COLUMN dw.fact_view_stream_distro.id IS 'Mã bản ghi';
COMMENT ON COLUMN dw.fact_view_stream_distro.stream_count IS 'Số lượt nghe';
COMMENT ON COLUMN dw.fact_view_stream_distro.recorded_date IS 'Ngày ghi nhận';
COMMENT ON COLUMN dw.fact_view_stream_distro.platform IS 'Nền tảng';
COMMENT ON COLUMN dw.fact_view_stream_distro.isrc IS 'Mã ISRC';
COMMENT ON COLUMN dw.fact_view_stream_distro.artist IS 'Nghệ sĩ';
COMMENT ON COLUMN dw.fact_view_stream_distro.view_count IS 'Số lượt xem';

CREATE TABLE IF NOT EXISTS dw.fact_revenue_distro (
    id varchar(50) NOT NULL,
    revenue_amount numeric(18,2),
    revenue_month date,
    platform varchar(255),
    isrc varchar(50),
    artist varchar(255),
    exchange_rate numeric(20,4)
);
COMMENT ON TABLE dw.fact_revenue_distro IS 'Dữ liệu doanh thu theo tháng của báo cáo Distro';
COMMENT ON COLUMN dw.fact_revenue_distro.id IS 'Mã bản ghi';
COMMENT ON COLUMN dw.fact_revenue_distro.revenue_amount IS 'Doanh thu';
COMMENT ON COLUMN dw.fact_revenue_distro.revenue_month IS 'Tháng ghi nhận doanh thu';
COMMENT ON COLUMN dw.fact_revenue_distro.platform IS 'Nền tảng';
COMMENT ON COLUMN dw.fact_revenue_distro.isrc IS 'Mã ISRC';
COMMENT ON COLUMN dw.fact_revenue_distro.artist IS 'Nghệ sĩ';
COMMENT ON COLUMN dw.fact_revenue_distro.exchange_rate IS 'Lấy exchange rate theo revenue_date';

CREATE TABLE IF NOT EXISTS dw.fact_revenue_by_resources (
    revenue_id numeric(18,2) NOT NULL,
    video_id varchar(50),
    resource_id varchar(50),
    revenue_amount numeric(18,2),
    recorded_date date,
    view numeric
);
COMMENT ON TABLE dw.fact_revenue_by_resources IS 'Dữ liệu doanh thu theo ngày của từng đầu tài nguyên';
COMMENT ON COLUMN dw.fact_revenue_by_resources.revenue_id IS 'Mã doanh thu';
COMMENT ON COLUMN dw.fact_revenue_by_resources.video_id IS 'Mã video';
COMMENT ON COLUMN dw.fact_revenue_by_resources.resource_id IS 'Mã tài nguyên';
COMMENT ON COLUMN dw.fact_revenue_by_resources.revenue_amount IS 'Doanh thu';
COMMENT ON COLUMN dw.fact_revenue_by_resources.recorded_date IS 'Ngày ghi nhận';
COMMENT ON COLUMN dw.fact_revenue_by_resources.view IS 'View của từng TN';

CREATE TABLE IF NOT EXISTS dw.bridge_editing_vid (
    editing_code varchar(50) NOT NULL,
    video_id varchar(50)
);
COMMENT ON TABLE dw.bridge_editing_vid IS 'Bảng cầu nối giữa biên tập và video';
COMMENT ON COLUMN dw.bridge_editing_vid.editing_code IS 'Mã biên tập';
COMMENT ON COLUMN dw.bridge_editing_vid.video_id IS 'Mã video';

CREATE TABLE IF NOT EXISTS dw.fact_purchase_order_detail (
    po_detail_id text,
    po_id text,
    qty_order numeric(18,2),
    repository text,
    repository_id text
);
COMMENT ON TABLE dw.fact_purchase_order_detail IS 'Bảng dữ liệu ghi nhận về chi tiết trong từng đơn purchase order';
COMMENT ON COLUMN dw.fact_purchase_order_detail.po_detail_id IS 'Mã PO Detail';
COMMENT ON COLUMN dw.fact_purchase_order_detail.po_id IS 'Mã PO';
COMMENT ON COLUMN dw.fact_purchase_order_detail.qty_order IS 'Số lượng Order';
COMMENT ON COLUMN dw.fact_purchase_order_detail.repository IS '1:1';
COMMENT ON COLUMN dw.fact_purchase_order_detail.repository_id IS 'Mã kho';

CREATE TABLE IF NOT EXISTS dw.dim_project_stock (
    project_id text,
    project_name text
);
COMMENT ON TABLE dw.dim_project_stock IS 'Bảng dự án lưu trên Quản lý kênh';
COMMENT ON COLUMN dw.dim_project_stock.project_id IS 'Mã dự án được tổ chức trên Quản lý kênh';
COMMENT ON COLUMN dw.dim_project_stock.project_name IS 'Tên dự án được tổ chức trên Quản lý kênh';

CREATE TABLE IF NOT EXISTS dw.dim_subproject_stock (
    sub_project_id text,
    sub_project_name text
);
COMMENT ON TABLE dw.dim_subproject_stock IS 'Bảng dự án con lưu trên Quản lý kênh';
COMMENT ON COLUMN dw.dim_subproject_stock.sub_project_id IS 'Mã dự án con được tổ chức trên Quản lý kênh';
COMMENT ON COLUMN dw.dim_subproject_stock.sub_project_name IS 'Tên dự án con được tổ chức trên Quản lý kênh';

CREATE TABLE IF NOT EXISTS dw.dim_company_stock (
    company_id text,
    company_name text
);
COMMENT ON TABLE dw.dim_company_stock IS 'Bảng công ty lưu trên Quản lý kênh';
COMMENT ON COLUMN dw.dim_company_stock.company_id IS 'Mã công ty được tổ chức trên Quản lý kênh';
COMMENT ON COLUMN dw.dim_company_stock.company_name IS 'Tên công ty được tổ chức trên Quản lý kênh';

CREATE TABLE IF NOT EXISTS dw.dim_isrc (
    dh_stock_id text,
    isrc text
);
COMMENT ON TABLE dw.dim_isrc IS 'Bảng cầu lưu mã ISRC nối sang doanh thu theo các distro (Tránh null ở Dim_Stock)';
COMMENT ON COLUMN dw.dim_isrc.dh_stock_id IS 'Mã DH Stock';
COMMENT ON COLUMN dw.dim_isrc.isrc IS 'Mã ISRC';

CREATE TABLE IF NOT EXISTS dw.dim_a_and_r (
    ma_a_and_r text,
    ten_a_and_r text
);
COMMENT ON TABLE dw.dim_a_and_r IS 'Bảng lưu các A&R phần sản xuất nhạc';
COMMENT ON COLUMN dw.dim_a_and_r.ma_a_and_r IS 'Mã của A&R sản xuất nhạc';
COMMENT ON COLUMN dw.dim_a_and_r.ten_a_and_r IS 'Tên của A&R sản xuất nhạc';

CREATE TABLE IF NOT EXISTS dw.dim_editing (
    editing_code text,
    ediiting_name text,
    software text,
    date date
);
COMMENT ON TABLE dw.dim_editing IS 'bảng lưu trữ các mã biên tập';
COMMENT ON COLUMN dw.dim_editing.editing_code IS 'Mã biên tập';
COMMENT ON COLUMN dw.dim_editing.ediiting_name IS 'Tên biên tập';
COMMENT ON COLUMN dw.dim_editing.software IS 'Phần mềm biên tập';
COMMENT ON COLUMN dw.dim_editing.date IS 'Ngày tạo';

CREATE TABLE IF NOT EXISTS dw.dim_usd (
    record_date date,
    exchange_rate double precision
);
COMMENT ON TABLE dw.dim_usd IS 'Bảng lưu trữ giá trị USD theo ngày';
COMMENT ON COLUMN dw.dim_usd.record_date IS 'Lấy giá trị theo ngày từ tháng 6 năm 2025';
COMMENT ON COLUMN dw.dim_usd.exchange_rate IS 'Lấy giá trị tỷ giá USD theo ngày từ tháng 6 năm 2025 đến nay và lấy tăng dần';

CREATE TABLE IF NOT EXISTS mart.mart_team_usage (
    team_usage text,
    distributed_resources bigint,
    usage_resources bigint,
    view bigint,
    revenue numeric(20,4),
    growth_view numeric(20,4),
    growth_revenue numeric(20,4),
    metric_month date NOT NULL,
    department text
);
COMMENT ON TABLE mart.mart_team_usage IS 'Bảng mart tổng hợp tài nguyên đã được phân phối và sử dụng theo team phân phối';
COMMENT ON COLUMN mart.mart_team_usage.team_usage IS 'Lấy distinct';
COMMENT ON COLUMN mart.mart_team_usage.distributed_resources IS 'Số TN được phân phối = COUNT(Fact_Distribution[DH_Stock_ID])

Groupby theo team';
COMMENT ON COLUMN mart.mart_team_usage.usage_resources IS 'Số tài nguyên đã sử dụng = 
VAR PublishedVideoIds =
    CALCULATETABLE (
        VALUES ( dim_video[video_id] ),
        KEEPFILTERS ( NOT ISBLANK ( dim_video[published_date] ) )
    )

VAR EditingCodesCoVideoPublished =
    CALCULATETABLE (
        VALUES ( Bridge_Editing_Vid[editing_code] ),
        TREATAS ( PublishedVideoIds, Bridge_Editing_Vid[video_id])
    )

RETURN
    CALCULATE (
        DISTINCTCOUNT ( fact_editing[dh_stock_id] ),
        TREATAS ( EditingCodesCoVideoPublished, fact_editing[editing_code] ),
        NOT ISBLANK ( fact_editing[dh_stock_id] )
    )

Groupby theo team';
COMMENT ON COLUMN mart.mart_team_usage.view IS 'Groupby theo team';
COMMENT ON COLUMN mart.mart_team_usage.revenue IS 'Groupby theo team';
COMMENT ON COLUMN mart.mart_team_usage.growth_view IS 'Tính tổng view của (tháng sau - tháng trước) / tháng trước';
COMMENT ON COLUMN mart.mart_team_usage.growth_revenue IS 'Tính tổng doah thu của (tháng sau - tháng trước) / tháng trước';
COMMENT ON COLUMN mart.mart_team_usage.metric_month IS 'Tháng chốt số liệu; cột kỹ thuật phục vụ phân tích theo thời gian.';
COMMENT ON COLUMN mart.mart_team_usage.department IS 'Phòng ban; cột kỹ thuật phục vụ drill-down.';

CREATE TABLE IF NOT EXISTS mart.mart_resource_channel (
    resource_id text,
    resource_name text,
    project text,
    sub_project text,
    acceptance_score numeric(20,4),
    resource_type text,
    view bigint,
    revenue numeric(20,4),
    growth_view numeric(20,4),
    growth_revenue numeric(20,4),
    channel_use bigint,
    video_use bigint,
    metric_month date NOT NULL
);
COMMENT ON TABLE mart.mart_resource_channel IS '';
COMMENT ON COLUMN mart.mart_resource_channel.resource_id IS 'Resource_ID';
COMMENT ON COLUMN mart.mart_resource_channel.resource_name IS 'Resource_Name';
COMMENT ON COLUMN mart.mart_resource_channel.project IS 'Project';
COMMENT ON COLUMN mart.mart_resource_channel.sub_project IS 'Sub_Project';
COMMENT ON COLUMN mart.mart_resource_channel.acceptance_score IS 'Acceptance_Score';
COMMENT ON COLUMN mart.mart_resource_channel.resource_type IS 'Nếu mã dh_stock_id nằm trong bảng dim_purchase_resource thì sẽ để là ''Thu mua'' còn lại là sản xuất';
COMMENT ON COLUMN mart.mart_resource_channel.view IS 'View';
COMMENT ON COLUMN mart.mart_resource_channel.revenue IS 'Revenue';
COMMENT ON COLUMN mart.mart_resource_channel.growth_view IS 'So với tháng trước và có công thức : T(háng này - tháng trước) / tháng trước';
COMMENT ON COLUMN mart.mart_resource_channel.growth_revenue IS 'So với tháng trước và có công thức : T(háng này - tháng trước) / tháng trước';
COMMENT ON COLUMN mart.mart_resource_channel.channel_use IS 'So Luong Kenh Su Dung = 
CALCULATE(
    DISTINCTCOUNT(Dim_Channel[Channel_ID]),
    USERELATIONSHIP(Dim_Video[Channel_ID], Dim_Channel[Channel_ID])
)';
COMMENT ON COLUMN mart.mart_resource_channel.video_use IS 'So Luong Video Su Dung = 
DISTINCTCOUNT(Dim_Video[Video_ID])';
COMMENT ON COLUMN mart.mart_resource_channel.metric_month IS 'Tháng chốt số liệu; cột kỹ thuật phục vụ tăng trưởng và dự báo.';

CREATE TABLE IF NOT EXISTS dw.dim_resources (
    erp_id text,
    song_code text,
    resource_name text,
    repository_id text,
    repository_type text,
    acceptance_score numeric(20,4),
    acceptance_cost numeric(20,4),
    acceptance_date date,
    production_plan_detail_id text,
    status text,
    so_id text,
    po_detail_id text,
    dh_stock_id text
);
COMMENT ON TABLE dw.dim_resources IS 'Bảng tổng hợp tài nguyên bao gồm ERP, tài nguyên thu mua và tài nguyên trước ERP';
COMMENT ON COLUMN dw.dim_resources.erp_id IS '1:1';
COMMENT ON COLUMN dw.dim_resources.song_code IS '1:1';
COMMENT ON COLUMN dw.dim_resources.resource_name IS '1:1';
COMMENT ON COLUMN dw.dim_resources.repository_id IS '1:1 (Chỉ lấy những bài có active = true)';
COMMENT ON COLUMN dw.dim_resources.repository_type IS 'Nếu nguồn từ excel thì sẽ lấy nguyên giá trị của trường "Cách tính giá"
Còn lại sẽ là giá trị "Kho sản xuất"';
COMMENT ON COLUMN dw.dim_resources.acceptance_score IS '1:1';
COMMENT ON COLUMN dw.dim_resources.acceptance_cost IS '1:1';
COMMENT ON COLUMN dw.dim_resources.acceptance_date IS '1:1';
COMMENT ON COLUMN dw.dim_resources.production_plan_detail_id IS 'FK → x_music_plan_detail (nullable – có thể bỏ qua KHSX)';
COMMENT ON COLUMN dw.dim_resources.status IS 'Chỉ tính riếng phần sản xuất của ERP
- Nếu cột state trong bảng x_music_song có giá trị là ''approved'' và cột produce_state = 6 thì status sẽ là ''Không nghiệm thu''
- Nếu cột state trong bảng x_music_song có giá trị là ''approved'' và cột produce_state != 6 thì status sẽ là ''Đã nghiệm thu''
- Nếu cột state trong bảng x_music_song có giá trị là ''draft'' thì status sẽ là ''Đang sản  xuất'' 
=> Còn nếu được insert từ các nguồn khác thì trạng thái sẽ là "Đã nghiệm thu"';
COMMENT ON COLUMN dw.dim_resources.so_id IS 'FK → sale_order';
COMMENT ON COLUMN dw.dim_resources.po_detail_id IS 'FK → purchase_order_line';
COMMENT ON COLUMN dw.dim_resources.dh_stock_id IS 'Chỉ lấy những bản ghi active = true';

CREATE TABLE IF NOT EXISTS mart.mart_avg_sla_ord_disribution (
    repository text,
    sub_project text,
    project text,
    number_resources bigint,
    sla_ord_distribution numeric(20,4),
    snapshot_date date NOT NULL
);
COMMENT ON TABLE mart.mart_avg_sla_ord_disribution IS 'Bảng tổng hợp số lượng tài nguyên và SLA từ lúc phân phối tới lúc';
COMMENT ON COLUMN mart.mart_avg_sla_ord_disribution.repository IS '1:1';
COMMENT ON COLUMN mart.mart_avg_sla_ord_disribution.sub_project IS '1:1';
COMMENT ON COLUMN mart.mart_avg_sla_ord_disribution.project IS '1:1';
COMMENT ON COLUMN mart.mart_avg_sla_ord_disribution.number_resources IS 'Đếm distinct các tài nguyên được sản xuất từ source ERP và before ERP';
COMMENT ON COLUMN mart.mart_avg_sla_ord_disribution.sla_ord_distribution IS 'Tính theo công thức: SLA_avg_ord_phân_phối = 
AVERAGEX(
    Fact_Distribution,
    VAR CurrentStockId = Fact_Distribution[dh_stock_id]
    VAR DistributionDate = Fact_Distribution[distribution_date]

    VAR PoIds =
        CALCULATETABLE(
            VALUES(''silver dim_resources''[po_detail_id]),
            FILTER(
                ALL(''silver dim_resources''),
                ''silver dim_resources''[dh_stock_id] = CurrentStockId
            )
        )

    VAR PoConfirmedDate =
        CALCULATE(
            MIN(Dim_Purchase_Order[po_confirmed_date]),
            TREATAS(
                PoIds,
                Dim_Purchase_Order[po_id]
            )
        )

    RETURN
        IF(
            NOT ISBLANK(PoConfirmedDate)
                && NOT ISBLANK(DistributionDate),
            DATEDIFF(
                PoConfirmedDate,
                DistributionDate,
                DAY
            )
        )
)';
COMMENT ON COLUMN mart.mart_avg_sla_ord_disribution.snapshot_date IS 'Ngày chốt snapshot; cột kỹ thuật phục vụ freshness.';

CREATE TABLE IF NOT EXISTS mart.mart_resources_video_channel (
    link_video text,
    link_channel text,
    resource_id text,
    position bigint,
    network text,
    company text,
    department text,
    employee text,
    video_id text,
    channel_id text
);
COMMENT ON TABLE mart.mart_resources_video_channel IS 'Bảng tổng hợp các tài nguyên thuộc từng video, kênh, phòng ban, nhân sự cầm kênh tương ứng';
COMMENT ON COLUMN mart.mart_resources_video_channel.link_video IS '1:1';
COMMENT ON COLUMN mart.mart_resources_video_channel.link_channel IS '1:1';
COMMENT ON COLUMN mart.mart_resources_video_channel.resource_id IS 'Join với video_id để lấy editing_code từ đó lấy ra các mã dh_stock_id cảu từng biên tập ứng với từng video';
COMMENT ON COLUMN mart.mart_resources_video_channel.position IS 'Từ editing_code và dh_stock_id lấy ra vị trí của từng dh_stock_id';
COMMENT ON COLUMN mart.mart_resources_video_channel.network IS 'join với dim_net từ dim_channel để lấy ra net thuộc kênh';
COMMENT ON COLUMN mart.mart_resources_video_channel.company IS 'join với dim_company_stock để lấy ra tên từ mã của bảng dim_channel';
COMMENT ON COLUMN mart.mart_resources_video_channel.department IS 'department';
COMMENT ON COLUMN mart.mart_resources_video_channel.employee IS '1:1';
COMMENT ON COLUMN mart.mart_resources_video_channel.video_id IS 'Business key video; cột kỹ thuật phục vụ join có kiểm soát.';
COMMENT ON COLUMN mart.mart_resources_video_channel.channel_id IS 'Business key channel; cột kỹ thuật phục vụ join có kiểm soát.';

-- Search/join indexes derived from business keys and time columns.
CREATE INDEX IF NOT EXISTS idx_dim_company_company_id ON dw.dim_company (company_id);
CREATE INDEX IF NOT EXISTS idx_dim_department_department_id ON dw.dim_department (department_id);
CREATE INDEX IF NOT EXISTS idx_dim_department_company_id ON dw.dim_department (company_id);
CREATE INDEX IF NOT EXISTS idx_dim_order_employee_order_employee_id ON dw.dim_order_employee (order_employee_id);
CREATE INDEX IF NOT EXISTS idx_dim_order_employee_department_id ON dw.dim_order_employee (department_id);
CREATE INDEX IF NOT EXISTS idx_dim_project_project_id ON dw.dim_project (project_id);
CREATE INDEX IF NOT EXISTS idx_dim_sub_project_sub_project_id ON dw.dim_sub_project (sub_project_id);
CREATE INDEX IF NOT EXISTS idx_dim_sub_project_project_id ON dw.dim_sub_project (project_id);
CREATE INDEX IF NOT EXISTS idx_dim_repository_repository_id ON dw.dim_repository (repository_id);
CREATE INDEX IF NOT EXISTS idx_dim_repository_sub_project_id ON dw.dim_repository (sub_project_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_resource_id ON dw.dim_resource (resource_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_repository_id ON dw.dim_resource (repository_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_production_plan_detail_id ON dw.dim_resource (production_plan_detail_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_so_id ON dw.dim_resource (so_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_po_detail_id ON dw.dim_resource (po_detail_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_project_id ON dw.dim_resource (project_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_po_id ON dw.dim_resource (po_id);
CREATE INDEX IF NOT EXISTS idx_dim_purchased_resource_dh_stock_id ON dw.dim_purchased_resource (dh_stock_id);
CREATE INDEX IF NOT EXISTS idx_dim_purchased_resource_repository_id ON dw.dim_purchased_resource (repository_id);
CREATE INDEX IF NOT EXISTS idx_dim_purchased_resource_partner_id ON dw.dim_purchased_resource (partner_id);
CREATE INDEX IF NOT EXISTS idx_dim_purchased_resource_sub_project_id ON dw.dim_purchased_resource (sub_project_id);
CREATE INDEX IF NOT EXISTS idx_dim_channel_channel_id ON dw.dim_channel (channel_id);
CREATE INDEX IF NOT EXISTS idx_dim_channel_project_id ON dw.dim_channel (project_id);
CREATE INDEX IF NOT EXISTS idx_dim_channel_sub_project_id ON dw.dim_channel (sub_project_id);
CREATE INDEX IF NOT EXISTS idx_dim_artist_artist_id ON dw.dim_artist (artist_id);
CREATE INDEX IF NOT EXISTS idx_dim_platform_platform_id ON dw.dim_platform (platform_id);
CREATE INDEX IF NOT EXISTS idx_dim_net_net_id ON dw.dim_net (net_id);
CREATE INDEX IF NOT EXISTS idx_dim_partners_partner_id ON dw.dim_partners (partner_id);
CREATE INDEX IF NOT EXISTS idx_dim_video_video_id ON dw.dim_video (video_id);
CREATE INDEX IF NOT EXISTS idx_dim_video_channel_id ON dw.dim_video (channel_id);
CREATE INDEX IF NOT EXISTS idx_dim_stock_dh_stock_id ON dw.dim_stock (dh_stock_id);
CREATE INDEX IF NOT EXISTS idx_dim_stock_isrc ON dw.dim_stock (isrc);
CREATE INDEX IF NOT EXISTS idx_dim_distributed_employee_emp_id ON dw.dim_distributed_employee (emp_id);
CREATE INDEX IF NOT EXISTS idx_dim_distributed_employee_department_id ON dw.dim_distributed_employee (department_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_before_erp_isrc ON dw.dim_resource_before_erp (isrc);
CREATE INDEX IF NOT EXISTS idx_dim_resource_before_erp_subproject_id ON dw.dim_resource_before_erp (subproject_id);
CREATE INDEX IF NOT EXISTS idx_dim_resource_before_erp_resource_id ON dw.dim_resource_before_erp (resource_id);
CREATE INDEX IF NOT EXISTS idx_dim_purchase_order_po_id ON dw.dim_purchase_order (po_id);
CREATE INDEX IF NOT EXISTS idx_dim_purchase_order_order_employee_id ON dw.dim_purchase_order (order_employee_id);
CREATE INDEX IF NOT EXISTS idx_dim_sale_order_so_id ON dw.dim_sale_order (so_id);
CREATE INDEX IF NOT EXISTS idx_dim_sale_order_po_id ON dw.dim_sale_order (po_id);
CREATE INDEX IF NOT EXISTS idx_fact_sale_order_detail_so_detail_id ON dw.fact_sale_order_detail (so_detail_id);
CREATE INDEX IF NOT EXISTS idx_fact_sale_order_detail_so_id ON dw.fact_sale_order_detail (so_id);
CREATE INDEX IF NOT EXISTS idx_fact_production_plan_production_plan_id ON dw.fact_production_plan (production_plan_id);
CREATE INDEX IF NOT EXISTS idx_fact_production_plan_detail_production_plan_detail_id ON dw.fact_production_plan_detail (production_plan_detail_id);
CREATE INDEX IF NOT EXISTS idx_fact_production_plan_detail_production_plan_id ON dw.fact_production_plan_detail (production_plan_id);
CREATE INDEX IF NOT EXISTS idx_fact_production_plan_detail_so_detail_id ON dw.fact_production_plan_detail (so_detail_id);
CREATE INDEX IF NOT EXISTS idx_fact_artist_assignment_production_plan_detail_id ON dw.fact_artist_assignment (production_plan_detail_id);
CREATE INDEX IF NOT EXISTS idx_fact_artist_assignment_artist_id ON dw.fact_artist_assignment (artist_id);
CREATE INDEX IF NOT EXISTS idx_fact_editing_editing_id ON dw.fact_editing (editing_id);
CREATE INDEX IF NOT EXISTS idx_fact_editing_dh_stock_id ON dw.fact_editing (dh_stock_id);
CREATE INDEX IF NOT EXISTS idx_fact_music_evaluation_music_evaluation_id ON dw.fact_music_evaluation (music_evaluation_id);
CREATE INDEX IF NOT EXISTS idx_fact_music_evaluation_resource_id ON dw.fact_music_evaluation (resource_id);
CREATE INDEX IF NOT EXISTS idx_fact_evaluation_assignment_music_evaluation_id ON dw.fact_evaluation_assignment (music_evaluation_id);
CREATE INDEX IF NOT EXISTS idx_fact_evaluation_assignment_reviewer_id ON dw.fact_evaluation_assignment (reviewer_id);
CREATE INDEX IF NOT EXISTS idx_fact_distribution_distribution_id ON dw.fact_distribution (distribution_id);
CREATE INDEX IF NOT EXISTS idx_fact_distribution_dh_stock_id ON dw.fact_distribution (dh_stock_id);
CREATE INDEX IF NOT EXISTS idx_fact_distribution_distributed_employee_id ON dw.fact_distribution (distributed_employee_id);
CREATE INDEX IF NOT EXISTS idx_fact_label_operation_resource_id ON dw.fact_label_operation (resource_id);
CREATE INDEX IF NOT EXISTS idx_fact_label_operation_isrc ON dw.fact_label_operation (isrc);
CREATE INDEX IF NOT EXISTS idx_fact_youtube_operation_dh_stock_id ON dw.fact_youtube_operation (dh_stock_id);
CREATE INDEX IF NOT EXISTS idx_fact_youtube_operation_isrc ON dw.fact_youtube_operation (isrc);
CREATE INDEX IF NOT EXISTS idx_fact_revenue_yt_revenue_id ON dw.fact_revenue_yt (revenue_id);
CREATE INDEX IF NOT EXISTS idx_fact_revenue_yt_video_id ON dw.fact_revenue_yt (video_id);
CREATE INDEX IF NOT EXISTS idx_fact_revenue_yt_revenue_date ON dw.fact_revenue_yt (revenue_date);
CREATE INDEX IF NOT EXISTS idx_fact_view_yt_view_id ON dw.fact_view_yt (view_id);
CREATE INDEX IF NOT EXISTS idx_fact_view_yt_video_id ON dw.fact_view_yt (video_id);
CREATE INDEX IF NOT EXISTS idx_fact_view_yt_recorded_date ON dw.fact_view_yt (recorded_date);
CREATE INDEX IF NOT EXISTS idx_fact_purchase_cost_cost_id ON dw.fact_purchase_cost (cost_id);
CREATE INDEX IF NOT EXISTS idx_fact_purchase_cost_resource_id ON dw.fact_purchase_cost (resource_id);
CREATE INDEX IF NOT EXISTS idx_fact_view_stream_distro_recorded_date ON dw.fact_view_stream_distro (recorded_date);
CREATE INDEX IF NOT EXISTS idx_fact_view_stream_distro_isrc ON dw.fact_view_stream_distro (isrc);
CREATE INDEX IF NOT EXISTS idx_fact_revenue_distro_isrc ON dw.fact_revenue_distro (isrc);
CREATE INDEX IF NOT EXISTS idx_fact_revenue_by_resources_revenue_id ON dw.fact_revenue_by_resources (revenue_id);
CREATE INDEX IF NOT EXISTS idx_fact_revenue_by_resources_video_id ON dw.fact_revenue_by_resources (video_id);
CREATE INDEX IF NOT EXISTS idx_fact_revenue_by_resources_resource_id ON dw.fact_revenue_by_resources (resource_id);
CREATE INDEX IF NOT EXISTS idx_fact_revenue_by_resources_recorded_date ON dw.fact_revenue_by_resources (recorded_date);
CREATE INDEX IF NOT EXISTS idx_bridge_editing_vid_video_id ON dw.bridge_editing_vid (video_id);
CREATE INDEX IF NOT EXISTS idx_fact_purchase_order_detail_po_detail_id ON dw.fact_purchase_order_detail (po_detail_id);
CREATE INDEX IF NOT EXISTS idx_fact_purchase_order_detail_po_id ON dw.fact_purchase_order_detail (po_id);
CREATE INDEX IF NOT EXISTS idx_fact_purchase_order_detail_repository_id ON dw.fact_purchase_order_detail (repository_id);
CREATE INDEX IF NOT EXISTS idx_dim_project_stock_project_id ON dw.dim_project_stock (project_id);
CREATE INDEX IF NOT EXISTS idx_dim_subproject_stock_sub_project_id ON dw.dim_subproject_stock (sub_project_id);
CREATE INDEX IF NOT EXISTS idx_dim_company_stock_company_id ON dw.dim_company_stock (company_id);
CREATE INDEX IF NOT EXISTS idx_dim_isrc_dh_stock_id ON dw.dim_isrc (dh_stock_id);
CREATE INDEX IF NOT EXISTS idx_dim_isrc_isrc ON dw.dim_isrc (isrc);
CREATE INDEX IF NOT EXISTS idx_mart_team_usage_metric_month ON mart.mart_team_usage (metric_month);
CREATE INDEX IF NOT EXISTS idx_mart_resource_channel_resource_id ON mart.mart_resource_channel (resource_id);
CREATE INDEX IF NOT EXISTS idx_mart_resource_channel_metric_month ON mart.mart_resource_channel (metric_month);
CREATE INDEX IF NOT EXISTS idx_dim_resources_erp_id ON dw.dim_resources (erp_id);
CREATE INDEX IF NOT EXISTS idx_dim_resources_repository_id ON dw.dim_resources (repository_id);
CREATE INDEX IF NOT EXISTS idx_dim_resources_production_plan_detail_id ON dw.dim_resources (production_plan_detail_id);
CREATE INDEX IF NOT EXISTS idx_dim_resources_so_id ON dw.dim_resources (so_id);
CREATE INDEX IF NOT EXISTS idx_dim_resources_po_detail_id ON dw.dim_resources (po_detail_id);
CREATE INDEX IF NOT EXISTS idx_dim_resources_dh_stock_id ON dw.dim_resources (dh_stock_id);
CREATE INDEX IF NOT EXISTS idx_mart_avg_sla_ord_disribution_snapshot_date ON mart.mart_avg_sla_ord_disribution (snapshot_date);
CREATE INDEX IF NOT EXISTS idx_mart_resources_video_channel_resource_id ON mart.mart_resources_video_channel (resource_id);
CREATE INDEX IF NOT EXISTS idx_mart_resources_video_channel_video_id ON mart.mart_resources_video_channel (video_id);
CREATE INDEX IF NOT EXISTS idx_mart_resources_video_channel_channel_id ON mart.mart_resources_video_channel (channel_id);

REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA dw, mart FROM PUBLIC;
GRANT USAGE ON SCHEMA dw, mart TO dh_demo_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA dw, mart TO dh_demo_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA dw GRANT SELECT ON TABLES TO dh_demo_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA mart GRANT SELECT ON TABLES TO dh_demo_reader;


-- =============================================================================
-- DH APPLICATION DATABASE
-- Auth + login session + chat history + AI query/debug/audit logs
-- =============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dh_app') THEN
        CREATE ROLE dh_app LOGIN;
    END IF;
END
$$;

ALTER ROLE dh_app WITH LOGIN PASSWORD :'app_password';
ALTER ROLE dh_app SET timezone TO 'Asia/Ho_Chi_Minh';

SELECT 'CREATE DATABASE dh_app OWNER dh_app'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'dh_app')
\gexec

ALTER DATABASE dh_app OWNER TO dh_app;

\connect dh_app
SET TIME ZONE 'Asia/Ho_Chi_Minh';

REVOKE ALL ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA IF NOT EXISTS auth AUTHORIZATION dh_app;
CREATE SCHEMA IF NOT EXISTS chat AUTHORIZATION dh_app;
ALTER SCHEMA auth OWNER TO dh_app;
ALTER SCHEMA chat OWNER TO dh_app;

SET ROLE dh_app;

CREATE TABLE IF NOT EXISTS auth.users (
    id UUID PRIMARY KEY,
    email VARCHAR(320) NOT NULL UNIQUE,
    username VARCHAR(50) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    password_hash TEXT NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'user'
        CHECK (role IN ('user', 'admin')),
    is_active BOOLEAN NOT NULL DEFAULT true,
    must_change_password BOOLEAN NOT NULL DEFAULT false,
    failed_login_count INTEGER NOT NULL DEFAULT 0
        CHECK (failed_login_count >= 0),
    locked_until TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ,
    CHECK (email = lower(email)),
    CHECK (username = lower(username))
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_auth_single_admin
    ON auth.users (role)
    WHERE role = 'admin';

CREATE TABLE IF NOT EXISTS auth.sessions (
    token_hash CHAR(64) PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    user_agent VARCHAR(300) NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_auth_sessions_user
    ON auth.sessions (user_id);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_expiry
    ON auth.sessions (expires_at);

CREATE TABLE IF NOT EXISTS auth.admin_audit_log (
    id BIGSERIAL PRIMARY KEY,
    actor_user_id UUID REFERENCES auth.users(id) ON DELETE SET NULL,
    action VARCHAR(80) NOT NULL,
    target_user_id UUID,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_admin_audit_created
    ON auth.admin_audit_log (created_at DESC);

-- Current backend uses conversation.id as the chat session_id.
CREATE TABLE IF NOT EXISTS chat.conversations (
    id VARCHAR(100) PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
    title VARCHAR(160) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_conversations_user_updated
    ON chat.conversations (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat.messages (
    id BIGSERIAL PRIMARY KEY,
    conversation_id VARCHAR(100) NOT NULL
        REFERENCES chat.conversations(id) ON DELETE CASCADE,
    role VARCHAR(20) NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    payload JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_conversation
    ON chat.messages (conversation_id, id);
CREATE INDEX IF NOT EXISTS idx_chat_messages_created
    ON chat.messages (created_at DESC);

-- One row per AI request/response exchange.
-- Keeps the fields needed for debugging, evaluation and audit without forcing
-- the application to parse chat.messages.payload for every investigation.
CREATE TABLE IF NOT EXISTS chat.query_logs (
    id BIGSERIAL PRIMARY KEY,
    conversation_id VARCHAR(100)
        REFERENCES chat.conversations(id) ON DELETE CASCADE,
    user_id UUID
        REFERENCES auth.users(id) ON DELETE SET NULL,
    user_message_id BIGINT
        REFERENCES chat.messages(id) ON DELETE SET NULL,
    assistant_message_id BIGINT
        REFERENCES chat.messages(id) ON DELETE SET NULL,
    question TEXT NOT NULL,
    provider VARCHAR(30),
    model VARCHAR(120),
    tool_transport VARCHAR(20),
    intent VARCHAR(120),
    roadmap JSONB,
    rag_context JSONB,
    semantic_context JSONB,
    generated_sql TEXT,
    tool_name VARCHAR(120),
    status VARCHAR(20) NOT NULL DEFAULT 'success'
        CHECK (status IN ('success', 'error', 'timeout', 'blocked', 'clarification')),
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    row_count INTEGER CHECK (row_count IS NULL OR row_count >= 0),
    result JSONB,
    request_payload JSONB,
    response_payload JSONB,
    error_message TEXT,
    estimated_cost_usd NUMERIC(12,6)
        CHECK (estimated_cost_usd IS NULL OR estimated_cost_usd >= 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_chat_query_logs_conversation_created
    ON chat.query_logs (conversation_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_query_logs_user_created
    ON chat.query_logs (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_query_logs_status_created
    ON chat.query_logs (status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_chat_query_logs_tool_created
    ON chat.query_logs (tool_name, created_at DESC);

-- Detailed tool/MCP/RAG/compiler trace for one query log.
CREATE TABLE IF NOT EXISTS chat.trace_logs (
    id BIGSERIAL PRIMARY KEY,
    query_log_id BIGINT NOT NULL
        REFERENCES chat.query_logs(id) ON DELETE CASCADE,
    step_no INTEGER NOT NULL CHECK (step_no > 0),
    trace_type VARCHAR(40) NOT NULL DEFAULT 'tool',
    tool_name VARCHAR(120),
    source TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'success'
        CHECK (status IN ('success', 'error', 'timeout', 'blocked')),
    duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
    row_count INTEGER CHECK (row_count IS NULL OR row_count >= 0),
    generated_sql TEXT,
    input_payload JSONB,
    output_payload JSONB,
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (query_log_id, step_no)
);

CREATE INDEX IF NOT EXISTS idx_chat_trace_logs_query
    ON chat.trace_logs (query_log_id, step_no);
CREATE INDEX IF NOT EXISTS idx_chat_trace_logs_tool_created
    ON chat.trace_logs (tool_name, created_at DESC);

COMMENT ON SCHEMA auth IS 'DH Media application users and revocable login sessions.';
COMMENT ON SCHEMA chat IS 'User-owned assistant conversations/messages plus AI query and trace logs.';
COMMENT ON TABLE chat.conversations IS 'Chat threads. The current backend maps conversation.id directly to API session_id.';
COMMENT ON TABLE chat.query_logs IS 'Normalized AI request log: intent/roadmap, RAG context, semantic context, generated SQL, runtime, result and error.';
COMMENT ON TABLE chat.trace_logs IS 'Ordered execution trace per AI query: RAG/tool/MCP/query-compiler/SQL steps.';

RESET ROLE;
