"""
FILE: bookings/reschedule_forms.py
WHAT IT IS: Forms for reschedule requests
WHAT IT DOES: Lets a member pick a new date/time and validates it with the
              same rules the admin approval uses
"""

from datetime import datetime

from django import forms
from django.utils import timezone

from .models import RescheduleRequest
from .reschedule import check_new_slot


def _hour_choices(amenity):
    """Hourly time choices limited to the amenity's available hours."""
    choices = [('', 'Select time')]

    if amenity and amenity.available_from and amenity.available_until:
        first_hour = amenity.available_from.hour
        if amenity.available_from.minute > 0:
            first_hour += 1
        last_hour = amenity.available_until.hour
        hours = range(first_hour, last_hour + 1)
    else:
        hours = range(24)

    for hour in hours:
        label_hour = hour % 12 or 12
        suffix = 'AM' if hour < 12 else 'PM'
        choices.append((f'{hour:02d}:00', f'{label_hour}:00 {suffix}'))

    return choices


def _to_time(value):
    if not value:
        return None
    return datetime.strptime(value, '%H:%M').time()


class RescheduleRequestForm(forms.ModelForm):
    """Member picks the new date and time for an existing booking."""

    class Meta:
        model = RescheduleRequest
        fields = [
            'requested_date',
            'requested_start_time',
            'requested_end_time',
            'reason',
        ]
        widgets = {
            'requested_date': forms.DateInput(
                attrs={'class': 'form-control', 'type': 'date'}
            ),
            'reason': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'Tell the admin why you need to reschedule',
                }
            ),
        }
        labels = {
            'requested_date': 'New date',
            'requested_start_time': 'New start time',
            'requested_end_time': 'New end time',
            'reason': 'Reason for rescheduling',
        }

    def __init__(self, *args, booking=None, **kwargs):
        self.booking = booking
        super().__init__(*args, **kwargs)

        self.fields['requested_date'].widget.attrs['min'] = (
            timezone.localdate().isoformat()
        )
        self.fields['reason'].required = True

        choices = _hour_choices(booking.amenity if booking else None)

        for name in ('requested_start_time', 'requested_end_time'):
            self.fields[name] = forms.TypedChoiceField(
                label=self.Meta.labels[name],
                choices=choices,
                coerce=_to_time,
                empty_value=None,
                required=True,
                widget=forms.Select(attrs={'class': 'form-select'}),
            )

    def clean(self):
        cleaned = super().clean()

        day = cleaned.get('requested_date')
        start = cleaned.get('requested_start_time')
        end = cleaned.get('requested_end_time')

        # Only run the full rule check when the basic fields are valid.
        if self.booking and day and start and end:
            error = check_new_slot(self.booking, day, start, end)
            if error:
                raise forms.ValidationError(error)

        return cleaned