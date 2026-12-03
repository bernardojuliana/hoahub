"""
FILE: community/urls.py
WHAT IT IS: URL routes for the community app
WHAT IT DOES: Maps URL paths to announcement, complaint, request, donation, and notification views
WHY IT EXISTS: Keeps all community-related URLs organized in one place

Routes defined here:
  Announcements:
    /community/announcements/              → list (members: published only)
    /community/announcements/<id>/         → detail view
    /community/announcements/create/       → admin: create
    /community/announcements/edit/<id>/    → admin: edit
    /community/announcements/delete/<id>/  → admin: delete

  Complaints:
    /community/complaints/mine/            → member: my complaints
    /community/complaints/submit/          → member: submit complaint
    /community/complaints/admin/           → admin: all complaints (filter with ?kind=, ?status=)
    /community/complaints/admin/<id>/      → admin: update status and notes

  Service Requests:
    /community/requests/mine/              → member: my service requests
    /community/requests/submit/            → member: submit service request

  Donations:
    /community/donations/                  → public donation log
    /community/donations/create/           → admin: log donation
    /community/donations/delete/<id>/      → admin: delete donation

  Notifications:
    /community/notifications/              → list of notifications
    /community/notifications/<id>/         → open a notification and mark it read
"""

from django.urls import path
from . import views

app_name = 'community'

urlpatterns = [
    # --- Announcements ---
    path('announcements/',                              views.announcements_list,          name='announcements_list'),
    path('announcements/<int:announcement_id>/',        views.announcement_detail,         name='announcement_detail'),
    path('announcements/create/',                       views.admin_announcement_create,   name='admin_announcement_create'),
    path('announcements/edit/<int:announcement_id>/',   views.admin_announcement_edit,     name='admin_announcement_edit'),
    path('announcements/delete/<int:announcement_id>/', views.admin_announcement_delete,   name='admin_announcement_delete'),

    # --- Complaints ---
    path('complaints/mine/',                            views.my_complaints,               name='my_complaints'),
    path('complaints/submit/',                          views.complaint_submit,            name='complaint_submit'),
    path('complaints/admin/',                           views.admin_complaints_list,       name='admin_complaints_list'),
    path('requests/admin/',                             views.admin_service_requests_list, name='admin_service_requests_list'),
    path('complaints/admin/<int:complaint_id>/',        views.admin_complaint_update,      name='admin_complaint_update'),

    # --- Service Requests ---
    path('requests/mine/',                              views.my_requests,                 name='my_requests'),
    path('requests/submit/',                            views.request_submit,              name='request_submit'),

    # --- Donations ---
    path('donations/',                                  views.donations_list,              name='donations_list'),
    path('donations/create/',                           views.admin_donation_create,       name='admin_donation_create'),
    path('donations/delete/<int:donation_id>/',         views.admin_donation_delete,       name='admin_donation_delete'),

    # --- Notifications ---
    path('notifications/',                              views.notifications_list,          name='notifications_list'),
    path('notifications/<int:notification_id>/',        views.notification_click,          name='notification_click'),
]