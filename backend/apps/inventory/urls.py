"""API routes for categories and equipment identification."""

from django.urls import path

from apps.inventory import views

urlpatterns = [
    path("categories/", views.CategoryListView.as_view(), name="category-list"),
    path("equipment/", views.EquipmentListView.as_view(), name="equipment-list"),
    path("equipment/resolve/", views.EquipmentResolveView.as_view(), name="equipment-resolve"),
    path("equipment/<int:equipment_id>/", views.EquipmentDetailView.as_view(),
         name="equipment-detail"),
    path("equipment/<int:equipment_id>/state-transitions/",
         views.EquipmentStateTransitionListView.as_view(), name="equipment-state-transitions"),
]
