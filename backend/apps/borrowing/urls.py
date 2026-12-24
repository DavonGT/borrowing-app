from django.urls import path

from apps.borrowing import views

urlpatterns = [
    path("me/eligibility/", views.EligibilityView.as_view(), name="me_eligibility"),
    path("borrowing-requests/", views.BorrowingRequestListView.as_view(),
         name="borrowing_request_list"),
    path("borrowing-requests/<int:request_id>/", views.BorrowingRequestDetailView.as_view(),
         name="borrowing_request_detail"),
    path("borrowing-requests/<int:request_id>/cancel/",
         views.BorrowingRequestCancelView.as_view(), name="borrowing_request_cancel"),
    path("borrowing-requests/<int:request_id>/approve/",
         views.BorrowingRequestApproveView.as_view(), name="borrowing_request_approve"),
    path("borrowing-requests/<int:request_id>/reject/",
         views.BorrowingRequestRejectView.as_view(), name="borrowing_request_reject"),
    path("borrowing-requests/<int:request_id>/cancel-reservation/",
         views.BorrowingRequestCancelReservationView.as_view(),
         name="borrowing_request_cancel_reservation"),
    path("borrowing-requests/<int:request_id>/pickup/",
         views.BorrowingRequestPickupView.as_view(), name="borrowing_request_pickup"),
    path("loans/", views.LoanListView.as_view(), name="loan_list"),
    path("loans/<int:loan_id>/", views.LoanDetailView.as_view(), name="loan_detail"),
]
