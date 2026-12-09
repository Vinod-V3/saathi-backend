from django.contrib import admin
from django.utils.translation import gettext_lazy as _

from chatbot.constants.constants import (
    ADMIN_DATE_OPTION_CLEAR, ADMIN_DATE_OPTION_LAST_30_DAYS, ADMIN_DATE_OPTION_LAST_7_DAYS,
    ADMIN_DATE_OPTION_LAST_MONTH, ADMIN_DATE_OPTION_LAST_WEEK, ADMIN_DATE_OPTION_ON_DATE,
    ADMIN_DATE_OPTION_SPECIFIC_DATES, ADMIN_DATE_OPTION_TODAY, ADMIN_DATE_OPTION_YESTERDAY,
)


class CustomAdvanceDateFilter(admin.SimpleListFilter):
    """
    The created-date dropdown (Today, Last 7 Days, a calendar, ...) on an admin list.
    chatbot/templates/admin/filter.html renders it for any filter that has `date_options`,
    and its script turns the picked option into created_at__* URL parameters, so this
    filter's queryset() changes nothing. lookups() returns one entry only so Django shows
    the filter.

    `placeholder` is the dropdown's first entry and `date_options` the (value, label) pairs
    listed under it. A subclass may offer fewer options (see mip_filters.MipCreatedDateFilter).
    """

    title = _('From Date')
    parameter_name = 'created_at_from'
    placeholder = _('Date')
    date_options = (
        (ADMIN_DATE_OPTION_CLEAR, _('Clear Date')),
        (ADMIN_DATE_OPTION_TODAY, _('Today')),
        (ADMIN_DATE_OPTION_YESTERDAY, _('Yesterday')),
        (ADMIN_DATE_OPTION_LAST_WEEK, _('Last Week')),
        (ADMIN_DATE_OPTION_LAST_7_DAYS, _('Last 7 Days')),
        (ADMIN_DATE_OPTION_LAST_30_DAYS, _('Last 30 Days')),
        (ADMIN_DATE_OPTION_LAST_MONTH, _('Last Month')),
        (ADMIN_DATE_OPTION_SPECIFIC_DATES, _('Specific Dates')),
        (ADMIN_DATE_OPTION_ON_DATE, _('On Date')),
    )

    def lookups(self, request, model_admin):
        return [
            ('Pick From Date', _('Pick From Date'))
        ]

    def queryset(self, request, queryset):
        return None
