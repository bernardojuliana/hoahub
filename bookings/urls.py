"""
FILE: bookings/urls.py
WHAT IT IS: URL routes for the bookings app
WHAT IT DOES: Maps URL paths to booking and amenity views
WHY IT EXISTS: Keeps all booking-related URLs organized in one place

Routes defined here:
  Member:
    /bookings/                        → browse amenities
    /bookings/book/<amenity_id>/      → submit a booking request
    /bookings/my-bookings/            → view my booking history
    /bookings/cancel/<booking_id>/    → cancel a booking
    /bookings/reschedule/<booking_id>/ → request a reschedule
    /bookings/my-reschedules/         → my reschedule history

  Admin:
    /bookings/admin/amenities/              → manage amenities
    /bookings/admin/amenities/add/          → add amenity
    /bookings/admin/amenities/edit/<id>/    → edit amenity
    /bookings/admin/amenities/delete/<id>/  → delete amenity
    /bookings/admin/requests/               → all booking requests
    /bookings/admin/approve/<id>/           → approve a booking
    /bookings/admin/reject/<id>/            → reject a booking
    /bookings/admin/reschedules/            → reschedule requests
    /bookings/admin/reschedules/approve/<id>/ → approve a reschedule
    /bookings/admin/reschedules/reject/<id>/  → reject a reschedule
"""

from django.urls import path
from . import views
from . import reschedule_views

app_name = 'bookings'

urlpatterns = [
    # --- Member URLs ---
    path('',                              views.amenity_list,         name='amenity_list'),
    path('book/<int:amenity_id>/',        views.booking_submit,       name='booking_submit'),
    path('book/<int:amenity_id>/booked-slots/', views.booked_slots,   name='booked_slots'),
    path('my-bookings/',                  views.my_bookings,          name='my_bookings'),
    
    path('cancel/<int:booking_id>/',      views.booking_cancel,       name='booking_cancel'),

    # --- Reschedule (member) ---
    path('reschedule/<int:booking_id>/',        reschedule_views.reschedule_request,     name='reschedule_request'),
    path('reschedule/cancel/<int:request_id>/', reschedule_views.reschedule_cancel,      name='reschedule_cancel'),
    path('my-reschedules/',                     reschedule_views.my_reschedule_requests, name='my_reschedule_requests'),

    # --- Admin URLs ---
    path('admin/amenities/',                          views.admin_amenity_list,   name='admin_amenity_list'),
    path('admin/amenities/add/',                      views.admin_amenity_add,    name='admin_amenity_add'),
    path('admin/amenities/edit/<int:amenity_id>/',    views.admin_amenity_edit,   name='admin_amenity_edit'),
    path('admin/amenities/edit/<int:amenity_id>/blocked/add/',  views.admin_block_schedule_add,   name='admin_block_schedule_add',),
    path('admin/amenities/edit/<int:amenity_id>/blocked/<int:block_id>/delete/',    views.admin_block_schedule_delete,    name='admin_block_schedule_delete',),
    path('admin/amenities/delete/<int:amenity_id>/',  views.admin_amenity_delete, name='admin_amenity_delete'),
    path('admin/requests/',                           views.admin_bookings_list,  name='admin_bookings_list'),
    path('admin/approve/<int:booking_id>/',           views.admin_approve_booking,name='admin_approve_booking'),
    path('admin/reject/<int:booking_id>/',            views.admin_reject_booking, name='admin_reject_booking'),
    path('admin/return-deposit/<int:booking_id>/',     views.admin_return_deposit, name='admin_return_deposit'),

    # --- Reschedule (admin) ---
    path('admin/reschedules/',                              reschedule_views.admin_reschedule_requests, name='admin_reschedule_requests'),
    path('admin/reschedules/approve/<int:request_id>/',     reschedule_views.admin_reschedule_approve,  name='admin_reschedule_approve'),
    path('admin/reschedules/reject/<int:request_id>/',      reschedule_views.admin_reschedule_reject,   name='admin_reschedule_reject'),
]