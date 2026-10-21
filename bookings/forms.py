"""
Django forms for the bookings app.

Defines forms for:
- Creating and editing amenities
- Submitting bookings
- Cancelling reservations
- Reviewing bookings
- Returning booking deposits
"""

from django import forms
from datetime import datetime
from django.utils import timezone

from .models import Amenity, Booking, BookingStatus, BlockedSchedule

import os


ALLOWED_IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png']
ALLOWED_PROOF_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.pdf']
MAX_UPLOAD_SIZE_BYTES = 5 * 1024 * 1024  # 5MB


# ============================================================
# AMENITY FORM
# ============================================================

class AmenityForm(forms.ModelForm):
    """
    Form for admin to add or edit a bookable amenity.
    """

    class Meta:
        model = Amenity

        fields = [
            'name',
            'location',
            'description',
            'rate_member',
            'rate_non_member',
            'hourly_rate',
            'security_deposit',
            'free_start_time',
            'free_end_time',
            'policies',
            'is_active',
            'photo',
            'available_from', 'available_until',
        ]

        widgets = {
            'name': forms.TextInput(
                attrs={
                    'class': 'form-control',
                }
            ),

            'location': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'e.g. Phase 1, near the entrance',
                }
            ),

            'description': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                }
            ),

            'rate_member': forms.NumberInput(
                attrs={
                    'class': 'form-control',
                    'min': 0,
                    'step': '0.01',
                    'placeholder': '0.00',
                }
            ),

            'rate_non_member': forms.NumberInput(
                attrs={
                    'class': 'form-control',
                    'min': 0,
                    'step': '0.01',
                    'placeholder': '0.00',
                }
            ),

            'hourly_rate': forms.NumberInput(
                attrs={
                    'class': 'form-control',
                    'min': 0,
                    'step': '0.01',
                    'placeholder': '0.00',
                }
            ),

            'security_deposit': forms.NumberInput(
                attrs={
                    'class': 'form-control',
                    'min': 0,
                    'step': '0.01',
                    'placeholder': '0.00',
                }
            ),
            

            
            'free_start_time': forms.Select(
                attrs={'class': 'form-select'}
            ),

            'free_end_time': forms.Select(
                attrs={'class': 'form-select'}
            ),

            'available_from': forms.Select(
                attrs={'class': 'form-select'}
            ),

            'available_until': forms.Select(
                attrs={'class': 'form-select'}
            ),
            
            'available_from': forms.Select(
                attrs={'class': 'form-select'}
            ),

            'available_until': forms.Select(
                attrs={'class': 'form-select'}
            ),
            
            'policies': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 4,
                    'placeholder': (
                        'e.g. No shoes, no food near court, clean as you go.'
                    ),
                }
            ),

            'is_active': forms.CheckboxInput(
                attrs={
                    'class': 'form-check-input',
                }
            ),

            'photo': forms.ClearableFileInput(
                attrs={
                    'class': 'form-control',
                }
            ),
        }
        
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        time_choices = [('', 'Select time')]

        for hour in range(6, 24):
            value = f'{hour:02d}:00'            
            if hour < 12:
                display_hour = hour
                period = 'AM'
            elif hour == 12:
                display_hour = 12
                period = 'PM'
            else:
                display_hour = hour - 12
                period = 'PM'

            time_choices.append(
                (value, f'{display_hour}:00 {period}')
            )

        # Add saved times if they are not in the normal choices
        existing_times = [
            self.instance.free_start_time,
            self.instance.free_end_time,
            self.instance.available_from,
            self.instance.available_until,
        ]

        for saved_time in existing_times:
            if saved_time:
                value = saved_time.strftime('%H:%M')

                if value not in [choice[0] for choice in time_choices]:
                    display_hour = saved_time.hour % 12 or 12
                    period = 'AM' if saved_time.hour < 12 else 'PM'

                    time_choices.append(
                        (
                            value,
                            f'{display_hour}:{saved_time.minute:02d} {period}'
                        )
                    )

        self.fields['free_start_time'].widget.choices = time_choices
        self.fields['free_end_time'].widget.choices = time_choices
        self.fields['available_from'].widget.choices = time_choices
        self.fields['available_until'].widget.choices = time_choices

        # Preserve saved values when editing
        if self.instance and self.instance.pk:

            if self.instance.free_start_time:
                self.fields['free_start_time'].initial = (
                    self.instance.free_start_time.strftime('%H:%M')
                )

            if self.instance.free_end_time:
                self.fields['free_end_time'].initial = (
                    self.instance.free_end_time.strftime('%H:%M')
                )

            if self.instance.available_from:
                self.fields['available_from'].initial = (
                    self.instance.available_from.strftime('%H:%M')
                )

            if self.instance.available_until:
                self.fields['available_until'].initial = (
                    self.instance.available_until.strftime('%H:%M')
                )     
                                 
    def clean_photo(self):
        photo = self.cleaned_data.get('photo')

        if photo and hasattr(photo, 'name'):
            ext = os.path.splitext(photo.name)[1].lower()

            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                raise forms.ValidationError(
                    "Only JPG and PNG images are allowed."
                )

            if photo.size > MAX_UPLOAD_SIZE_BYTES:
                raise forms.ValidationError(
                    "Image must be under 5MB."
                )

        return photo


# ============================================================
# BOOKING FORM
# ============================================================

class BookingForm(forms.ModelForm):
    """
    Form for members to submit a booking request.

    Includes conflict detection to prevent double-booking
    the same amenity, date, and time range.
    """

    class Meta:
        model = Booking

        fields = [
            'booking_date',
            'start_time',
            'end_time',
            'purpose',
        ]

        widgets = {
            'booking_date': forms.DateInput(
                attrs={
                    'class': 'form-control',
                    'type': 'date',
                }
            ),

            'start_time': forms.TimeInput(
                attrs={
                    'class': 'form-control',
                    'type': 'time',
                }
            ),

            'end_time': forms.TimeInput(
                attrs={
                    'class': 'form-control',
                    'type': 'time',
                }
            ),

            'purpose': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'e.g. Birthday party for 50 guests',
                }
            ),

        }

    def __init__(self, *args, amenity=None, **kwargs):
        self.amenity = amenity
        super().__init__(*args, **kwargs)
        today = timezone.localdate().isoformat()
        self.fields['booking_date'].widget.attrs['min'] = today

        choices = [('', 'Select time')]

        if (
            self.amenity
            and self.amenity.available_from
            and self.amenity.available_until
        ):
            first_hour = self.amenity.available_from.hour

            if self.amenity.available_from.minute > 0:
                first_hour += 1

            last_hour = self.amenity.available_until.hour

            for hour in range(first_hour, last_hour + 1):
                value = f'{hour:02d}:00'

                label_hour = hour % 12 or 12
                suffix = 'AM' if hour < 12 else 'PM'
                label = f'{label_hour}:00 {suffix}'

                choices.append((value, label))
        else:
            for hour in range(24):
                value = f'{hour:02d}:00'

                label_hour = hour % 12 or 12
                suffix = 'AM' if hour < 12 else 'PM'
                label = f'{label_hour}:00 {suffix}'

                choices.append((value, label))

        def to_time(value):
            if not value:
                return None
            return datetime.strptime(value, '%H:%M').time()

        self.fields['start_time'] = forms.TypedChoiceField(
            choices=choices,
            coerce=to_time,
            required=True,
            widget=forms.Select(
                attrs={'class': 'form-control'}
            )
        )

        self.fields['end_time'] = forms.TypedChoiceField(
            choices=choices,
            coerce=to_time,
            required=True,
            widget=forms.Select(
                attrs={'class': 'form-control'}
            )
        )
    def clean_booking_date(self):
        """
        Booking date must be today or in the future.
        """
        booking_date = self.cleaned_data.get('booking_date')

        if booking_date and booking_date < timezone.now().date():
            raise forms.ValidationError(
                "Booking date cannot be in the past."
            )

        return booking_date

    def clean(self):
        """
        Validate the booking and prevent overlapping approved bookings.
        """

        cleaned_data = super().clean()

        booking_date = cleaned_data.get('booking_date')
        start_time = cleaned_data.get('start_time')
        end_time = cleaned_data.get('end_time')

        # --------------------------------------------------------
        # Validate time range
        # --------------------------------------------------------

        if start_time and end_time and end_time <= start_time:
            raise forms.ValidationError(
                "End time must be after start time."
            )
        
        # --------------------------------------------------------
        # Check facility availability hours
        # --------------------------------------------------------

        if self.amenity and start_time and end_time:

            if (
                self.amenity.available_from
                and start_time < self.amenity.available_from
            ):
                raise forms.ValidationError(
                    f"Booking cannot start before "
                    f"{self.amenity.available_from.strftime('%I:%M %p')}."
                )

            if (
                self.amenity.available_until
                and end_time > self.amenity.available_until
            ):
                raise forms.ValidationError(
                    f"Booking cannot end after "
                    f"{self.amenity.available_until.strftime('%I:%M %p')}."
                )

        # --------------------------------------------------------
        # Check booking conflict
        # --------------------------------------------------------

        if (
            booking_date
            and start_time
            and end_time
            and self.amenity
        ):

            conflict = Booking.objects.filter(
                amenity=self.amenity,
                booking_date=booking_date,
                status=BookingStatus.APPROVED,
                start_time__lt=end_time,
                end_time__gt=start_time,
            ).exists()

            if conflict:
                raise forms.ValidationError(
                    "This facility is already booked during that time range. "
                    "Please choose a time after the existing booking ends."
                )
                
            # Check for blocked schedules on the selected date.
            blocked_schedules = BlockedSchedule.objects.filter(
                amenity=self.amenity,
                start_date__lte=booking_date,
                end_date__gte=booking_date,
            )

            for block in blocked_schedules:
                # Whole-day block
                if block.is_all_day:
                    raise forms.ValidationError(
                        "This facility is unavailable on the selected date."
                    )

                # Specific time block
                if (
                    block.start_time < end_time
                    and block.end_time > start_time
                ):
                    raise forms.ValidationError(
                        "The selected time overlaps with a blocked schedule. "
                        "Please choose another time."
                    )

        return cleaned_data


# ============================================================
# CANCELLATION FORM
# ============================================================

class CancellationForm(forms.ModelForm):
    """
    Form for members to cancel their own booking with a reason.
    """

    class Meta:
        model = Booking

        fields = [
            'cancellation_reason',
        ]

        widgets = {
            'cancellation_reason': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': (
                        'Please provide a reason for cancellation'
                    ),
                }
            ),
        }

        labels = {
            'cancellation_reason': 'Reason for Cancellation',
        }


# ============================================================
# ADMIN REMARKS FORM
# ============================================================

class BookingReviewForm(forms.ModelForm):
    """
    Form for admin to add remarks when acting on a booking.
    """

    class Meta:
        model = Booking

        fields = [
            'admin_remarks',
        ]

        widgets = {
            'admin_remarks': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'Add a note for the member',
                }
            ),
        }


# ============================================================
# BOOKING REJECTION FORM
# ============================================================

class BookingRejectForm(BookingReviewForm):
    """
    Form used when an admin rejects a booking.
    A rejection reason is required.
    """

    admin_remarks = forms.CharField(
        required=True,
        label="Reason for Rejection",
        widget=forms.Textarea(
            attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Explain why this booking is rejected',
            }
        ),
    )


# ============================================================
# DEPOSIT RETURN FORM
# ============================================================

class DepositReturnForm(forms.ModelForm):
    """
    Form for recording how a refundable booking deposit was returned.
    """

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
                attrs={
                    'class': 'form-select form-select-sm',
                }
            ),

            'deposit_return_reference': forms.TextInput(
                attrs={
                    'class': 'form-control form-control-sm',
                    'placeholder': 'Reference / transaction ID',
                }
            ),

            'deposit_return_proof': forms.ClearableFileInput(
                attrs={
                    'class': 'form-control form-control-sm',
                }
            ),

            'deposit_return_remarks': forms.Textarea(
                attrs={
                    'class': 'form-control form-control-sm',
                    'rows': 2,
                    'placeholder': 'Return notes for the member',
                }
            ),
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
            raise forms.ValidationError(
                "Select how the deposit was returned."
            )

        return method

    def clean_deposit_return_proof(self):
        proof = self.cleaned_data.get('deposit_return_proof')

        if proof and hasattr(proof, 'name'):
            ext = os.path.splitext(proof.name)[1].lower()

            if ext not in ALLOWED_PROOF_EXTENSIONS:
                raise forms.ValidationError(
                    "Upload a JPG, PNG, or PDF proof file."
                )

            if proof.size > MAX_UPLOAD_SIZE_BYTES:
                raise forms.ValidationError(
                    "Proof file must be under 5MB."
                )

        return proof
    
class BlockedScheduleForm(forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        today = timezone.localdate().isoformat()

        self.fields['start_date'].widget.attrs['min'] = today
        self.fields['end_date'].widget.attrs['min'] = today
        
    class Meta:
        model = BlockedSchedule
        fields = [
            'start_date',
            'end_date',
            'start_time',
            'end_time',
            'reason',
        ]
        widgets = {
            'start_date': forms.DateInput(
                attrs={'class': 'form-control', 'type': 'date'}
            ),
            'end_date': forms.DateInput(
                attrs={'class': 'form-control', 'type': 'date'}
            ),
            'start_time': forms.TimeInput(
                attrs={'class': 'form-control', 'type': 'time'}
            ),
            'end_time': forms.TimeInput(
                attrs={'class': 'form-control', 'type': 'time'}
            ),
            'reason': forms.TextInput(
                attrs={
                    'class': 'form-control',
                    'placeholder': 'Reason for blocking the schedule',
                }
            ),
        }

    def clean(self):
        cleaned_data = super().clean()
        
        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        today = timezone.localdate()

        if start_date and start_date < today:
            self.add_error(
                'start_date',
                'Start date cannot be in the past.'
            )

        if end_date and end_date < today:
            self.add_error(
                'end_date',
                'End date cannot be in the past.'
            )

        start_date = cleaned_data.get('start_date')
        end_date = cleaned_data.get('end_date')
        start_time = cleaned_data.get('start_time')
        end_time = cleaned_data.get('end_time')

        if start_date and end_date and end_date < start_date:
            raise forms.ValidationError(
                'End date must be on or after the start date.'
            )

        if bool(start_time) != bool(end_time):
            raise forms.ValidationError(
                'Provide both start time and end time, or leave both blank '
                'to block the entire day.'
            )

        if start_time and end_time and end_time <= start_time:
            raise forms.ValidationError(
                'End time must be after start time.'
            )

        return cleaned_data