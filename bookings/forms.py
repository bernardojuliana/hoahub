"""
FILE: bookings/forms.py
WHAT IT IS: Django forms for the bookings app
WHAT IT DOES: Defines forms for creating amenities, submitting bookings,
              and cancelling reservations
WHY IT EXISTS: Forms validate all user input and enforce business rules
               (like conflict detection) before saving to the database.
"""

from django import forms
from django.utils import timezone
from .models import Amenity, Booking, BookingStatus
import os

ALLOWED_IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png']
MAX_UPLOAD_SIZE_BYTES = 5 * 1024 * 1024  # 5MB


# --- SECTION: Amenity Form (Admin) ---
# Purpose: Admin creates or edits an amenity listing.

class AmenityForm(forms.ModelForm):
    """Form for admin to add or edit a bookable amenity."""

    class Meta:
        model = Amenity
        fields = [
            'name', 'location', 'description', 'capacity',
            'rate_member', 'rate_non_member', 'is_active', 'photo'
        ]
        widgets = {
            'name':            forms.TextInput(attrs={'class': 'form-control'}),
            'location':        forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Phase 1, near the entrance'}),
            'description':     forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'capacity':        forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'rate_member':     forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01', 'placeholder': '0.00'}),
            'rate_non_member': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01', 'placeholder': '0.00'}),
            'is_active':       forms.CheckboxInput(attrs={'class': 'form-check-input'}),
            'photo':           forms.ClearableFileInput(attrs={'class': 'form-control'}),
        }

    def clean_photo(self):
        photo = self.cleaned_data.get('photo')
        if photo and hasattr(photo, 'name'):
            ext = os.path.splitext(photo.name)[1].lower()
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                raise forms.ValidationError("Only JPG and PNG images are allowed.")
            if photo.size > MAX_UPLOAD_SIZE_BYTES:
                raise forms.ValidationError("Image must be under 5MB.")
        return photo


# --- SECTION: Booking Form (Member) ---
# Purpose: Member fills this to request a reservation.

class BookingForm(forms.ModelForm):
    """
    Form for members to submit a booking request.
    Includes conflict detection — blocks double-booking the same amenity/date/slot.
    """

    class Meta:
        model = Booking
        fields = ['booking_date', 'time_slot', 'purpose', 'number_of_guests']
        widgets = {
            'booking_date':     forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'time_slot':        forms.Select(attrs={'class': 'form-select'}),
            'purpose':          forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'e.g. Birthday party for 50 guests'}),
            'number_of_guests': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
        }

    def __init__(self, *args, amenity=None, **kwargs):
        """Store the amenity so we can validate against it in clean()."""
        self.amenity = amenity
        super().__init__(*args, **kwargs)

    def clean_booking_date(self):
        """Booking date must be today or in the future."""
        booking_date = self.cleaned_data.get('booking_date')
        if booking_date and booking_date < timezone.now().date():
            raise forms.ValidationError("Booking date cannot be in the past.")
        return booking_date

    def clean(self):
        """
        Conflict detection: Check if the amenity is already booked (APPROVED)
        for the same date and time slot.

        IMPORTANT: We only block against APPROVED bookings.
        PENDING or REJECTED bookings do not occupy the slot.
        """
        cleaned_data  = super().clean()
        booking_date  = cleaned_data.get('booking_date')
        time_slot     = cleaned_data.get('time_slot')
        num_guests    = cleaned_data.get('number_of_guests')

        if booking_date and time_slot and self.amenity:
            # Check for conflicting approved bookings
            conflict = Booking.objects.filter(
                amenity=self.amenity,
                booking_date=booking_date,
                time_slot=time_slot,
                status=BookingStatus.APPROVED
            ).exists()

            if conflict:
                raise forms.ValidationError(
                    f"This amenity is already booked for {booking_date} during the "
                    f"{time_slot.lower()} slot. Please choose a different date or time slot."
                )

            # Check guest count against capacity
            if num_guests and self.amenity.capacity and num_guests > self.amenity.capacity:
                raise forms.ValidationError(
                    f"Number of guests ({num_guests}) exceeds the amenity's capacity "
                    f"of {self.amenity.capacity} people."
                )

        return cleaned_data


# --- SECTION: Cancellation Form (Member) ---
# Purpose: Member provides a reason when cancelling their booking.

class CancellationForm(forms.ModelForm):
    """Form for members to cancel their own booking with a reason."""

    class Meta:
        model = Booking
        fields = ['cancellation_reason']
        widgets = {
            'cancellation_reason': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Please provide a reason for cancellation'
            })
        }
        labels = {
            'cancellation_reason': 'Reason for Cancellation'
        }


# --- SECTION: Admin Remarks Form ---
# Purpose: Admin adds remarks when approving or rejecting a booking.

class BookingReviewForm(forms.ModelForm):
    """Form for admin to add remarks when acting on a booking."""

    class Meta:
        model = Booking
        fields = ['admin_remarks']
        widgets = {
            'admin_remarks': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Optional note to the member'
            })
        }
