"""
FILE: bookings/admin.py
WHAT IT IS: Django admin registration for the bookings app
WHAT IT DOES: Makes Amenity and Booking visible in /admin/
WHY IT EXISTS: Allows superusers to manage amenities and bookings directly
"""

from django.contrib import admin
from .models import Amenity, Booking


@admin.register(Amenity)
class AmenityAdmin(admin.ModelAdmin):
    list_display  = ['name', 'location', 'rate_member', 'rate_non_member', 'lights_fee', 'is_active']
    list_filter   = ['is_active']
    search_fields = ['name', 'location']


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display  = ['member', 'amenity', 'booking_date', 'time_slot', 'status', 'date_requested']
    list_filter   = ['status', 'time_slot']
    search_fields = ['member__username', 'amenity__name']
