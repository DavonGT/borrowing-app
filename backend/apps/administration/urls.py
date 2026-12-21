from django.urls import path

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
]
