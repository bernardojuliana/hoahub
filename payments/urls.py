"""
FILE: payments/urls.py
WHAT IT IS: URL routes for the payments app
WHAT IT DOES: Maps URL paths to payment views
WHY IT EXISTS: Keeps all payment-related URLs organized in one place

Routes defined here:
  Member:
    /payments/                    → my dues and payment history
    /payments/pay/<due_id>/       → start PayMongo checkout for a due
    /payments/pay-advance/        → start PayMongo checkout for multiple dues

  Admin:
    /payments/admin/dues/           → all dues list
    /payments/admin/dues/create/    → create a new due
    /payments/admin/dues/delete/1/  → delete a due
    /payments/admin/submissions/    → payment history and eligible refunds
"""

from django.urls import path
from . import views

app_name = 'payments'

urlpatterns = [
    # --- Member URLs ---
    path('',                          views.my_payments,     name='my_payments'),
    
    path(
        'archive/',
        views.archive_paid_due,
        name='archive_paid_due'
    ),
    path(
        'restore/',
        views.restore_paid_due,
        name='restore_paid_due'
    ),

    path(
        'monthly-dues/',
        views.monthly_dues_reminder,
        name='monthly_dues_reminder'
    ),
    path('pay/<int:due_id>/', views.paymongo_checkout, name='paymongo_checkout'),
    path(
        'pay-advance/',
        views.paymongo_advance_checkout,
        name='paymongo_advance_checkout',
    ),

    #--- PayMongo Callback URLs ---
    path('payment/success/', views.paymongo_success, name='paymongo_success'),
    path('payment/cancel/', views.paymongo_cancel, name='paymongo_cancel'),
    path('webhook/paymongo/', views.paymongo_webhook, name='paymongo_webhook'),
    # --- Additional HOA Fees (separate from monthly dues, bookings, and assets) ---
    path('admin/other-fees/', views.admin_additional_fees, name='admin_additional_fees'),
    path('admin/other-fees/create/', views.admin_additional_fee_create, name='admin_additional_fee_create'),

    # --- Admin URLs ---
    path('admin/dues/',                         views.admin_dues_list,      name='admin_dues_list'),
    path('admin/dues/generate-monthly/',        views.admin_generate_monthly_dues, name='admin_generate_monthly_dues'),
    path('admin/dues/create/',                  views.admin_due_create,     name='admin_due_create'),
    path('admin/dues/<int:due_id>/archive/',   views.admin_due_archive,    name='admin_due_archive'),
    path('admin/dues/<int:due_id>/restore/',    views.admin_due_restore,    name='admin_due_restore',),
    path('admin/submissions/archive/',          views.archive_payment_submissions,      name='archive_payment_submissions',),
    path(
        'admin/submissions/restore/',
        views.restore_payment_submissions,
        name='restore_payment_submissions',
    ),
    path('admin/dues/archive/',
        views.admin_due_bulk_archive,
        name='admin_dues_bulk_archive',
    ),
    path(
        'admin/dues/restore/',
        views.admin_due_bulk_restore,
        name='admin_dues_bulk_restore',
    ),

    path(
        'admin/dues/<int:due_id>/cash-payment/',
        views.admin_cash_payment,
        name='admin_cash_payment',
    ),

    path('admin/dues/delete/<int:due_id>/',     views.admin_due_delete,     name='admin_due_delete'),
    path('admin/submissions/',                  views.admin_payments_list,  name='admin_payments_list'),
    path('admin/refund/<int:payment_id>/',      views.admin_refund_payment,  name='admin_refund_payment'),
    path('admin/settings/',                     views.admin_payment_settings, name='admin_payment_settings'),
]
