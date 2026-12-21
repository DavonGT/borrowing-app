"""Pagination envelope per API_SPECIFICATION.md §9.1."""

from django.core.paginator import EmptyPage, InvalidPage, Paginator
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.utils.urls import replace_query_param

from config.api_errors import ApiError


class StandardPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 50
    page_query_param = "page"

    def get_page_size(self, request):
        raw = request.query_params.get(self.page_size_query_param)
        if raw is None:
            return self.page_size
        try:
            size = int(raw)
        except (TypeError, ValueError):
            raise ApiError(
                code="INVALID_QUERY_PARAMETER",
                message="Query parameter is invalid.",
                details=[{
                    "field": "query.page_size",
                    "code": "INVALID_QUERY_PARAMETER",
                    "message": "Must be an integer between 1 and 50.",
                }],
            )
        if size < 1 or size > self.max_page_size:
            raise ApiError(
                code="INVALID_QUERY_PARAMETER",
                message="Query parameter is invalid.",
                details=[{
                    "field": "query.page_size",
                    "code": "INVALID_QUERY_PARAMETER",
                    "message": "Must be an integer between 1 and 50.",
                }],
            )
        return size

    def _page_number(self, request, num_pages):
        raw = request.query_params.get(self.page_query_param)
        if raw is None:
            return 1
        try:
            page_number = int(raw)
        except (TypeError, ValueError):
            page_number = 0
        if page_number < 1:
            raise ApiError(
                code="INVALID_QUERY_PARAMETER",
                message="Query parameter is invalid.",
                details=[{
                    "field": "query.page",
                    "code": "INVALID_QUERY_PARAMETER",
                    "message": "Must be an integer of at least 1.",
                }],
            )
        return page_number

    def paginate_queryset(self, queryset, request, view=None):
        self.request = request
        page_size = self.get_page_size(request)
        paginator = Paginator(queryset, page_size)
        page_number = self._page_number(request, paginator.num_pages)
        self._beyond_last = page_number > paginator.num_pages and paginator.num_pages > 0
        if self._beyond_last:
            self.page = None
            self._count = paginator.count
            return []
        try:
            self.page = paginator.page(page_number)
        except (EmptyPage, InvalidPage):
            if page_number == 1:
                self.page = None
                self._count = 0
                return []
            raise
        self._count = paginator.count
        return list(self.page.object_list)

    def _link(self, page_number):
        url = self.request.build_absolute_uri()
        return replace_query_param(
            replace_query_param(url, self.page_query_param, page_number),
            self.page_size_query_param,
            self.get_page_size(self.request),
        )

    def get_paginated_response(self, data):
        if self.page is not None:
            count = self.page.paginator.count
            has_next = self.page.has_next()
            has_previous = self.page.has_previous()
            next_page = self.page.next_page_number() if has_next else None
            previous_page = self.page.previous_page_number() if has_previous else None
        else:
            count = self._count
            next_page = None
            previous_page = None
        return Response({
            "count": count,
            "next": self._link(next_page) if next_page else None,
            "previous": self._link(previous_page) if previous_page else None,
            "results": data,
        })
