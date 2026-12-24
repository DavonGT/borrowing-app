from django.urls import path

from apps.borrowing import admin_views as borrowing_admin_views
from apps.inventory import admin_views as inventory_admin_views

from . import views

app_name = "administration"

urlpatterns = [
    path("", views.AdministrationIndexView.as_view(), name="index"),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("mfa/enroll/", views.mfa_enroll_view, name="mfa_enroll"),
    path("mfa/enroll/complete/", views.mfa_enroll_complete_view, name="mfa_enroll_complete"),
    path("mfa/challenge/", views.mfa_challenge_view, name="mfa_challenge"),
    path("reset-password/", views.reset_password_view, name="reset_password"),
    path("users/", views.user_list_view, name="user_list"),
    path("users/new/", views.user_new_view, name="user_new"),
    path("users/<int:account_id>/", views.user_detail_view, name="user_detail"),
    path("external-borrowers/new/", views.external_borrower_new_view,
         name="external_borrower_new"),
    path("inventory/categories/", inventory_admin_views.category_list_view,
         name="category_list"),
    path("inventory/categories/new/", inventory_admin_views.category_new_view,
         name="category_new"),
    path("inventory/categories/<int:category_id>/", inventory_admin_views.category_detail_view,
         name="category_detail"),
    path("inventory/equipment/", inventory_admin_views.equipment_list_view,
         name="equipment_list"),
    path("inventory/equipment/new/", inventory_admin_views.equipment_new_view,
         name="equipment_new"),
    path("inventory/equipment/labels/", inventory_admin_views.equipment_labels_batch_view,
         name="equipment_labels_batch"),
    path("inventory/equipment/<int:equipment_id>/", inventory_admin_views.equipment_detail_view,
         name="equipment_detail"),
    path("inventory/equipment/<int:equipment_id>/label.pdf",
         inventory_admin_views.equipment_label_view, name="equipment_label"),
    path("borrowing/requests/", borrowing_admin_views.request_list_view,
         name="borrowing_request_list"),
    path("borrowing/requests/<int:request_id>/", borrowing_admin_views.request_detail_view,
         name="borrowing_request_detail"),
    path("borrowing/overdue-overrides/", borrowing_admin_views.overdue_override_list_view,
         name="overdue_override_list"),
]
