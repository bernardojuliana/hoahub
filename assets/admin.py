"""
FILE: assets/admin.py
WHAT IT IS: Django admin registration for the assets app
WHAT IT DOES: Makes Asset, BorrowRequest, and DamageReport visible in /admin/
WHY IT EXISTS: Admins can manage inventory directly from the Django admin panel
"""

from django.contrib import admin
from .models import Asset, BorrowRequest, DamageReport


@admin.register(Asset)
class AssetAdmin(admin.ModelAdmin):
    list_display  = ['name', 'category', 'quantity', 'quantity_available', 'status', 'date_added']
    list_filter   = ['category', 'status']
    search_fields = ['name', 'description']


@admin.register(BorrowRequest)
class BorrowRequestAdmin(admin.ModelAdmin):
    list_display  = ['member', 'asset', 'quantity_requested', 'borrow_date', 'return_date', 'status', 'inventory_deducted', 'date_requested']
    list_filter   = ['status']
    search_fields = ['member__username', 'asset__name']


@admin.register(DamageReport)
class DamageReportAdmin(admin.ModelAdmin):
    list_display  = ['borrow_request', 'date_filed']
    search_fields = ['borrow_request__asset__name']
