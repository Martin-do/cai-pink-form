from django.urls import path

from . import chancery_views, exports, views

urlpatterns = [
    # Priest portal
    path("portal/", views.my_dashboard, name="my_dashboard"),
    path("portal/parish/<int:parish_id>/log/", views.parish_log, name="parish_log"),
    path("portal/parish/<int:parish_id>/log/<int:entry_id>/delete/", views.parish_log_delete, name="parish_log_delete"),
    path("portal/parish/<int:parish_id>/custom-expense/", views.parish_custom_expense_create, name="parish_custom_expense_create"),
    path("portal/parish/<int:parish_id>/reports/", views.parish_reports, name="parish_reports"),
    path("portal/notifications/read/", views.notifications_mark_read, name="notifications_mark_read"),
    path("portal/live-status/", views.live_status_poll, name="live_status_poll"),
    path("parishes/<int:parish_id>/returns/", views.parish_history, name="parish_history"),
    path("parishes/<int:parish_id>/returns/<int:period_id>/edit/", views.return_edit, name="return_edit"),
    path("returns/<int:pk>/", views.return_detail, name="return_detail"),
    path("returns/<int:pk>/proofs/upload/", views.payment_proof_upload, name="payment_proof_upload"),
    path("returns/<int:pk>/proofs/<int:proof_id>/file/", views.payment_proof_file, name="payment_proof_file"),
    path("returns/<int:pk>/pdf/", exports.export_return_pdf, name="return_pdf"),
    path("returns/<int:pk>/xlsx/", exports.export_return_xlsx, name="return_xlsx"),
    # Chancery portal
    path("chancery/", chancery_views.chancery_dashboard, name="chancery_dashboard"),
    path("chancery/annual/", chancery_views.annual_summary, name="annual_summary"),
    path("chancery/pink-sheet/", chancery_views.chancery_pink_sheet, name="chancery_pink_sheet"),
    path("chancery/mandatory/", chancery_views.chancery_mandatory, name="chancery_mandatory"),
    path("chancery/mandatory/save/", chancery_views.mandatory_schedule_save, name="mandatory_schedule_save"),
    path("chancery/mandatory/import/", chancery_views.mandatory_import, name="mandatory_import"),
    path("chancery/mandatory/template/", chancery_views.mandatory_template, name="mandatory_template"),
    path("chancery/mandatory/push/", chancery_views.mandatory_push, name="mandatory_push"),
    path("chancery/announcements/", chancery_views.chancery_announcements, name="chancery_announcements"),
    path("chancery/announcements/push/", chancery_views.announcement_push, name="announcement_push"),
    path("chancery/periods/<int:period_id>/xlsx/", exports.export_period_xlsx, name="period_xlsx"),
    path("chancery/returns/<int:pk>/unlock/", chancery_views.return_unlock, name="return_unlock"),
    path("chancery/returns/<int:pk>/accept/", chancery_views.return_accept, name="return_accept"),
    path("chancery/returns/<int:pk>/waive/", chancery_views.return_waive, name="return_waive"),
    path("chancery/returns/<int:pk>/payment/", chancery_views.return_payment, name="return_payment"),
    path("chancery/returns/<int:pk>/proofs/<int:proof_id>/review/", chancery_views.payment_proof_review, name="payment_proof_review"),
    path("chancery/periods/", chancery_views.period_list, name="period_list"),
    path("chancery/periods/<int:pk>/toggle/", chancery_views.period_toggle, name="period_toggle"),
    path("chancery/periods/<int:pk>/early-submit/", chancery_views.period_toggle_early_submit, name="period_toggle_early_submit"),
    path("chancery/line-items/", chancery_views.line_items, name="line_items"),
]
