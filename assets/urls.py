"""
FILE: assets/urls.py
WHAT IT IS: URL routes for the assets app
WHAT IT DOES: Maps URL paths to asset inventory and borrowing views
WHY IT EXISTS: Keeps all asset-related URLs organized in one place

Routes defined here:
  Member routes:
    /assets/                          → browse all assets
    /assets/borrow/<id>/              → submit a borrow request
    /assets/my-requests/              → view my borrow requests
    /assets/damage-report/<id>/       → file a damage report

  Admin routes:
    /assets/admin/                    → full inventory management
    /assets/admin/add/                → add a new asset
    /assets/admin/edit/<id>/          → edit an asset
    /assets/admin/delete/<id>/        → delete an asset
    /assets/admin/borrow-requests/    → all borrow requests
    /assets/admin/approve/<id>/       → approve a borrow request
    /assets/admin/reject/<id>/        → reject a borrow request
    /assets/admin/returned/<id>/      → mark asset as returned
"""

from django.urls import path
from . import views

app_name = 'assets'

urlpatterns = [
    # --- Member URLs ---
    path('',                           views.asset_list,            name='asset_list'),
    path('borrow/<int:asset_id>/',     views.borrow_request_submit, name='borrow_request_submit'),
    path('my-requests/',               views.my_borrow_requests,    name='my_borrow_requests'),
    path('damage-report/<int:borrow_request_id>/', views.damage_report_submit, name='damage_report_submit'),

    # --- Admin URLs ---
    path('admin/',                                views.admin_asset_list,       name='admin_asset_list'),
    path('admin/add/',                            views.admin_asset_add,        name='admin_asset_add'),
    path('admin/edit/<int:asset_id>/',            views.admin_asset_edit,       name='admin_asset_edit'),
    path('admin/delete/<int:asset_id>/',          views.admin_asset_delete,     name='admin_asset_delete'),
    path('admin/borrow-requests/',                views.admin_borrow_requests,  name='admin_borrow_requests'),
    path('admin/approve/<int:request_id>/',       views.admin_approve_request,  name='admin_approve_request'),
    path('admin/reject/<int:request_id>/',        views.admin_reject_request,   name='admin_reject_request'),
    path('admin/picked-up/<int:request_id>/',    views.admin_mark_picked_up,   name='admin_mark_picked_up'),
    path('admin/returned/<int:request_id>/',      views.admin_mark_returned,    name='admin_mark_returned'),
    path('admin/fee-paid/<int:request_id>/',      views.admin_mark_fee_paid,    name='admin_mark_fee_paid'),
    path('admin/refund-deposit/<int:request_id>/', views.admin_refund_deposit,  name='admin_refund_deposit'),
]
