"""
FILE: community/urls.py
WHAT IT IS: URL routes for the community app
WHAT IT DOES: Maps URL paths to announcement, complaint, and donation views
WHY IT EXISTS: Keeps all community-related URLs organized in one place

Routes defined here:
  Announcements:
    /community/announcements/              → list (members: published only)
    /community/announcements/<id>/         → detail view
    /community/announcements/create/       → admin: create
    /community/announcements/edit/<id>/    → admin: edit
    /community/announcements/delete/<id>/  → admin: delete

  Complaints:
    /community/complaints/submit/          → member: submit complaint
    /community/complaints/mine/            → member: my complaints
    /community/complaints/admin/           → admin: all complaints
    /community/complaints/admin/<id>/      → admin: update status

  Donations:
    /community/donations/                  → public donation log
    /community/donations/create/           → admin: log donation
    /community/donations/delete/<id>/      → admin: delete donation
"""

from django.urls import path
from . import views

app_name = 'community'

urlpatterns = [
    # --- Announcements ---
    path('announcements/',                             views.announcements_list,          name='announcements_list'),
    path('announcements/<int:announcement_id>/',       views.announcement_detail,         name='announcement_detail'),
    path('announcements/create/',                      views.admin_announcement_create,   name='admin_announcement_create'),
    path('announcements/edit/<int:announcement_id>/',  views.admin_announcement_edit,     name='admin_announcement_edit'),
    path('announcements/delete/<int:announcement_id>/',views.admin_announcement_delete,   name='admin_announcement_delete'),

    # --- Complaints & Requests ---
    path('complaints/submit/',                         views.complaint_submit,            name='complaint_submit'),
    path('complaints/mine/',                           views.my_complaints,               name='my_complaints'),
    path('complaints/admin/',                          views.admin_complaints_list,       name='admin_complaints_list'),
    path('complaints/admin/<int:complaint_id>/',       views.admin_complaint_update,      name='admin_complaint_update'),

    # --- Donations ---
    path('donations/',                                 views.donations_list,              name='donations_list'),
    path('donations/create/',                          views.admin_donation_create,       name='admin_donation_create'),
    path('donations/delete/<int:donation_id>/',        views.admin_donation_delete,       name='admin_donation_delete'),

    # --- Notifications ---
    path('notifications/',                             views.notifications_list,          name='notifications_list'),

    path('notifications/<int:notification_id>/',       views.notification_click,          name='notification_click'),
]
