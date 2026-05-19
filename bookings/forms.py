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
from decimal import Decimal

ALLOWED_IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png']
ALLOWED_PROOF_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.pdf']
MAX_UPLOAD_SIZE_BYTES = 5 * 1024 * 1024  # 5MB


# --- SECTION: Amenity Form (Admin) ---
# Purpose: Admin creates or edits an amenity listing.

class AmenityForm(forms.ModelForm):
    """Form for admin to add or edit a bookable amenity."""

    class Meta:
        model = Amenity
        fields = [
            'name', 'location', 'description', 'capacity',
            'rate_member', 'rate_non_member', 'hourly_rate', 'security_deposit',
            'free_start_time', 'free_end_time', 'policies', 'is_active', 'photo'
        ]
        widgets = {
            'name':            forms.TextInput(attrs={'class': 'form-control'}),
            'location':        forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Phase 1, near the entrance'}),
            'description':     forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'capacity':        forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'rate_member':     forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01', 'placeholder': '0.00'}),
            'rate_non_member': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01', 'placeholder': '0.00'}),
            'hourly_rate':     forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01', 'placeholder': '0.00'}),
            'security_deposit': forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01', 'placeholder': '0.00'}),
            'free_start_time': forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
            'free_end_time':   forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
            'policies':        forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'e.g. No shoes, no food near court, clean as you go.'}),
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
        fields = ['booking_date', 'start_time', 'end_time', 'purpose', 'number_of_guests']
        widgets = {
            'booking_date':     forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'start_time':       forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
            'end_time':         forms.TimeInput(attrs={'class': 'form-control', 'type': 'time'}),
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
        start_time    = cleaned_data.get('start_time')
        end_time      = cleaned_data.get('end_time')
        num_guests    = cleaned_data.get('number_of_guests')

        if start_time and end_time and end_time <= start_time:
            raise forms.ValidationError("End time must be after start time.")

        if booking_date and start_time and end_time and self.amenity:
            # Check for overlapping approved bookings on the same facility/date.
            conflict = Booking.objects.filter(
                amenity=self.amenity,
                booking_date=booking_date,
                status=BookingStatus.APPROVED,
                start_time__lt=end_time,
                end_time__gt=start_time,
            ).exists()

            if conflict:
                raise forms.ValidationError(
                    "This amenity is already booked during that time range. "
                    "Please choose a time after the existing booking ends."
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
                'placeholder': 'Add a note for the member'
            })
        }


class BookingRejectForm(BookingReviewForm):
    admin_remarks = forms.CharField(
        required=True,
        label="Reason for Rejection",
        widget=forms.Textarea(attrs={
            'class': 'form-control',
            'rows': 3,
            'placeholder': 'Explain why this booking is rejected'
        })
    )


class DepositReturnForm(forms.ModelForm):
    """Form for recording how a refundable booking deposit was returned."""

    class Meta:
        model = Booking
        fields = [
            'deposit_return_method',
            'deposit_return_reference',
            'deposit_return_proof',
            'deposit_return_remarks',
        ]
        widgets = {
            'deposit_return_method': forms.Select(
                choices=[
                    ('', 'Select method'),
                    ('GCash', 'GCash'),
                    ('Bank Transfer', 'Bank Transfer'),
                    ('Cash', 'Cash'),
                    ('Other', 'Other'),
                ],
                attrs={'class': 'form-select form-select-sm'}
            ),
            'deposit_return_reference': forms.TextInput(attrs={
                'class': 'form-control form-control-sm',
                'placeholder': 'Reference / transaction ID',
            }),
            'deposit_return_proof': forms.ClearableFileInput(attrs={
                'class': 'form-control form-control-sm',
            }),
            'deposit_return_remarks': forms.Textarea(attrs={
                'class': 'form-control form-control-sm',
                'rows': 2,
                'placeholder': 'Return notes for the member',
            }),
        }
        labels = {
            'deposit_return_method': 'Return Method',
            'deposit_return_reference': 'Reference Number',
            'deposit_return_proof': 'Proof of Return',
            'deposit_return_remarks': 'Remarks',
        }

    def clean_deposit_return_method(self):
        method = self.cleaned_data.get('deposit_return_method')
        if not method:
            raise forms.ValidationError("Select how the deposit was returned.")
        return method

    def clean_deposit_return_proof(self):
        proof = self.cleaned_data.get('deposit_return_proof')
        if proof and hasattr(proof, 'name'):
            ext = os.path.splitext(proof.name)[1].lower()
            if ext not in ALLOWED_PROOF_EXTENSIONS:
                raise forms.ValidationError("Upload a JPG, PNG, or PDF proof file.")
            if proof.size > MAX_UPLOAD_SIZE_BYTES:
                raise forms.ValidationError("Proof file must be under 5MB.")
        return proof
