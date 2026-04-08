"""
FILE: payments/admin.py
WHAT IT IS: Django admin registration for the payments app
WHAT IT DOES: Makes Due and Payment models visible in /admin/
WHY IT EXISTS: Allows superusers to manage dues and payments directly
"""

from django.contrib import admin
from .models import Due, Payment


@admin.register(Due)
class DueAdmin(admin.ModelAdmin):
    list_display  = ['member', 'due_type', 'amount', 'due_date', 'is_paid', 'date_created']
    list_filter   = ['due_type', 'is_paid']
    search_fields = ['member__username', 'member__first_name', 'member__last_name']


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display  = ['member', 'due', 'amount_paid', 'status', 'date_submitted', 'date_reviewed']
    list_filter   = ['status']
    search_fields = ['member__username', 'reference_number']
