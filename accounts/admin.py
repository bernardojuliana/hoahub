"""
FILE: accounts/admin.py
WHAT IT IS: Django admin registration for the accounts app
WHAT IT DOES: Makes the CustomUser model visible and manageable in Django's /admin/ panel
WHY IT EXISTS: Admins can use the Django admin panel as a backup tool for user management
"""

from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import CustomUser


# --- SECTION: CustomUser Admin ---
# Purpose: Register CustomUser with extra fields shown in the admin panel.
# We extend Django's built-in UserAdmin so we keep all the default features
# (password change, permissions) and just add our custom fields on top.

@admin.register(CustomUser)
class CustomUserAdmin(UserAdmin):
    """
    Admin configuration for the CustomUser model.
    Shows HOA-specific fields (role, address, is_approved) in the user list.
    """

    # Columns shown in the user list page
    list_display = [
        'username', 'get_full_name', 'email',
        'role', 'address', 'is_approved', 'is_active', 'date_joined'
    ]

    # Filters in the right sidebar
    list_filter = ['role', 'is_approved', 'is_active']

    # Fields you can search by
    search_fields = ['username', 'first_name', 'last_name', 'email', 'address']

    # Default sort order — newest registrations first
    ordering = ['-date_joined']

    # Add our custom fields to the user detail/edit page
    # This extends the default UserAdmin fieldsets
    fieldsets = UserAdmin.fieldsets + (
        ('HOA Information', {
            'fields': ('role', 'address', 'contact_number', 'is_approved', 'document')
        }),
    )

    # Fields shown when creating a new user from admin panel
    add_fieldsets = UserAdmin.add_fieldsets + (
        ('HOA Information', {
            'fields': ('role', 'address', 'contact_number', 'is_approved')
        }),
    )
