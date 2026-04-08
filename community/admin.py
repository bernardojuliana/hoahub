"""
FILE: community/admin.py
WHAT IT IS: Django admin registration for the community app
WHAT IT DOES: Makes Announcement, Complaint, and Donation visible in /admin/
WHY IT EXISTS: Allows superusers to manage community content directly
"""

from django.contrib import admin
from .models import Announcement, Complaint, Donation


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    list_display  = ['title', 'status', 'posted_by', 'date_created']
    list_filter   = ['status']
    search_fields = ['title', 'content']


@admin.register(Complaint)
class ComplaintAdmin(admin.ModelAdmin):
    list_display  = ['subject', 'submitted_by', 'category', 'status', 'date_submitted']
    list_filter   = ['status', 'category']
    search_fields = ['subject', 'submitted_by__username']


@admin.register(Donation)
class DonationAdmin(admin.ModelAdmin):
    list_display  = ['donor_name', 'donation_type', 'amount', 'date_received', 'logged_by']
    list_filter   = ['donation_type']
    search_fields = ['donor_name']
