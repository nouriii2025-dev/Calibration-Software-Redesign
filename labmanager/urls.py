from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views

urlpatterns = [
    path("signup/", views.signup_view, name="signup"),
    path("login/", views.RoleAwareLoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(next_page="login"), name="logout"),
    path("", views.dashboard, name="dashboard"),
    path("jobs/new/", views.job_create, name="job_create"),
    path("jobs/<int:pk>/", views.job_detail, name="job_detail"),
    path("jobs/<int:pk>/scan-instrument/", views.scan_instrument, name="scan_instrument"),
    path("certificates/<int:pk>/", views.certificate_detail, name="certificate_detail"),
    path("certificates/<int:pk>/scan/", views.scan_certificate, name="scan_certificate"),
    path("instruments/", views.instrument_list, name="instrument_list"),
    path("instruments/<int:pk>/toggle/", views.instrument_toggle, name="instrument_toggle"),
    path("technicians/", views.technician_list, name="technician_list"),
    path("technicians/<int:pk>/toggle/", views.technician_toggle, name="technician_toggle"),
    path("certificates/<int:pk>/print/",views.certificate_print,name="certificate_print",),
    path("uncertainty/<int:pk>/",views.uncertainty,name="uncertainty",),
    path("certificate/<int:pk>/save-uncertainty/",views.save_uncertainty,name="save_uncertainty",),
    path("jobs/<int:pk>/edit/",views.job_edit,name="job_edit",),
    path("certificate/<int:pk>/export-excel/",views.export_certificate_excel,name="export_certificate_excel",),
    path("certificates/<int:pk>/export-calculations/", views.export_calculations_excel, name="export_calculations_excel"),
    path("register/download/", views.download_register, name="download_register"),
    path("notifications/", views.notification_list, name="notification_list"),
    path("notifications/<int:pk>/open/", views.notification_open, name="notification_open"),
    path("notifications/mark-all-read/", views.notifications_mark_all_read, name="notifications_mark_all_read"),
    path("master-data/", views.master_data_list, name="master_data_list"),
    path("master-data/<int:pk>/download/", views.master_data_download, name="master_data_download"),
    path("master-data/<int:pk>/edit/", views.master_data_edit, name="master_data_edit"),
    path("master-data/<int:pk>/delete/", views.master_data_delete, name="master_data_delete"),
    path("documents/<int:pk>/", views.document_download, name="document_download"),
    path("rejected-reviews/<int:pk>/pdf/", views.rejected_review_pdf, name="rejected_review_pdf"),
]
