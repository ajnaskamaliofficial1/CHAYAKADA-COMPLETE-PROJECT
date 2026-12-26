from django.urls import path
from . import views
from . import menu_views
from . import owner_views as ov
from . import admin_views as av
from . import chat_views as cv
from . import payments as pay

urlpatterns = [

    # Authentication
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),

    # Dashboard
    path("dashboard/", views.dashboard_router, name="dashboard"),
    path("main-admin/", av.overview_page, name="main_admin"),
    path("main-admin/shops/", av.shops_page, name="main_admin_shops"),
    path("main-admin/reports/", av.reports_page, name="main_admin_reports"),
    path("main-admin/audit/", av.audit_page, name="main_admin_audit"),
    path("main-admin/system/", av.system_page, name="main_admin_system"),
    path("main-admin/api/overview/", av.api_overview),
    path("main-admin/api/shops/", av.api_shops),
    path("main-admin/api/shops/<int:shop_id>/", av.api_shop_item),
    path("main-admin/api/shops/<int:shop_id>/accounts/", av.api_shop_add_owner),
    path("main-admin/api/users/<int:user_id>/", av.api_user_item),
    path("main-admin/api/users/<int:user_id>/reset-password/", av.api_user_reset_password),
    path("main-admin/api/reports/", av.api_reports),
    path("main-admin/api/reports.csv", av.api_reports_csv),
    path("main-admin/api/audit/", av.api_audit),
    path("main-admin/api/system/", av.api_system),
    path("main-admin/api/backup/", av.api_backup),
    path("owner/", views.owner_dashboard, name="owner_dashboard"),

    # Owner Menu Management
    path(
        "owner/menu/",
        menu_views.owner_menu_page,
        name="owner_menu_page"
    ),

    # Customer APIs
    path("api/orders/", views.create_order, name="create_order"),
    path("api/menu/", views.menu, name="menu"),
    path("api/my-orders/", views.my_orders, name="my_orders"),

    # Customer table-to-table chat
    # Online payments
    path("api/pay/options/", pay.pay_options),
    path("api/pay/create/", pay.pay_create),
    path("api/pay/verify/", pay.pay_verify),
    path("api/pay/claim/", pay.pay_claim),
    path("api/pay/webhook/<slug:shop_slug>/", pay.pay_webhook),

    path("api/chat/state/", cv.chat_state),
    path("api/chat/join/", cv.chat_join),
    path("api/chat/leave/", cv.chat_leave),
    path("api/chat/request/", cv.chat_request),
    path("api/chat/respond/", cv.chat_respond),
    path("api/chat/report/", cv.chat_report),
    path("api/chat/messages/", cv.chat_messages),
    path("api/chat/send/", cv.chat_send),
    path("api/chat/image/<int:message_id>/", cv.chat_image),

    # Owner Menu APIs
    path(
        "staff/api/menu/",
        menu_views.owner_menu_api,
        name="owner_menu_api"
    ),

    path(
        "staff/api/menu/<int:item_id>/",
        menu_views.owner_menu_item_api,
        name="owner_menu_item_api"
    ),

    # Staff APIs
    path("staff/", views.staff_dashboard, name="staff"),
    path("staff/api/bills/", views.staff_bills, name="staff_bills"),
    path("staff/api/action/", views.staff_action, name="staff_action"),
    path("staff/api/stock/", views.staff_stock, name="staff_stock"),
    path("staff/qr/", views.qr_sheet, name="qr_sheet"),

    # Owner pages
    path("owner/reports/", ov.reports_page, name="owner_reports"),
    path("owner/expenses/", ov.expenses_page, name="owner_expenses"),
    path("owner/tables/", ov.tables_page, name="owner_tables"),
    path("owner/settings/", ov.settings_page, name="owner_settings"),

    # Owner APIs
    path("owner/api/summary/", ov.api_summary, name="owner_api_summary"),
    path("owner/api/report/", ov.api_report, name="owner_api_report"),
    path("owner/api/report.csv", ov.api_report_csv, name="owner_api_report_csv"),
    path("owner/api/expenses/", ov.api_expenses, name="owner_api_expenses"),
    path("owner/api/expenses/<int:expense_id>/", ov.api_expense_item, name="owner_api_expense"),
    path("owner/api/tables/", ov.api_tables, name="owner_api_tables"),
    path("owner/api/tables/<int:table_id>/", ov.api_table_item, name="owner_api_table"),
    path("owner/api/tables/<int:table_id>/qr.png", ov.qr_png, name="owner_qr_png"),
    path("owner/api/tables/qr-all.zip", ov.qr_zip, name="owner_qr_zip"),
    path("owner/api/assistant/", ov.api_assistant, name="owner_api_assistant"),
    path("owner/api/payments/test/", ov.api_payments_test, name="owner_api_payments_test"),
    path("owner/api/chat-reports/", ov.api_chat_reports, name="owner_api_chat_reports"),
    path("owner/api/chat-reports/<int:report_id>/", ov.api_chat_report_item, name="owner_api_chat_report"),
    path("owner/api/settings/", ov.api_settings, name="owner_api_settings"),
    path("owner/api/password/", ov.api_password, name="owner_api_password"),
    path("owner/api/staff/", ov.api_staff, name="owner_api_staff"),
    path("owner/api/staff/<int:member_id>/", ov.api_staff_item, name="owner_api_staff_item"),

]
