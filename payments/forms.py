"""
FILE: payments/forms.py
WHAT IT IS: Django forms for the payments app
WHAT IT DOES: Defines forms for creating dues and configuring monthly dues settings
WHY IT EXISTS: Forms validate and sanitize all user input before saving to the database.
"""

from django import forms
from .models import Due, DueType, PaymentSettings

# IMPORTANT: Only allow image files for payment proof uploads
ALLOWED_PROOF_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.pdf']
MAX_UPLOAD_SIZE_BYTES = 5 * 1024 * 1024  # 5MB limit
PROOF_SIGNATURES = {
    '.jpg': (b'\xff\xd8\xff',),
    '.jpeg': (b'\xff\xd8\xff',),
    '.png': (b'\x89PNG\r\n\x1a\n',),
    '.pdf': (b'%PDF-',),
}


# --- SECTION: Due Form (Admin) ---
# Purpose: Admin uses this to create a new due for a member.

class DueForm(forms.ModelForm):
    """Form for the admin to create a billing due for a member."""

    amount = forms.DecimalField(
        required=False,
        max_digits=10,
        decimal_places=2,
        widget=forms.NumberInput(attrs={
            'class': 'form-control',
            'placeholder': 'Leave blank to use the admin-set fixed monthly dues amount',
            'min': '0.01',
            'step': '0.01',
        })
    )

    class Meta:
        model = Due
        fields = ['member', 'due_type', 'amount', 'due_date', 'description']
        widgets = {
            'member':      forms.Select(attrs={'class': 'form-select'}),
            'due_type':    forms.Select(attrs={'class': 'form-select'}),
            'due_date':    forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'e.g. Monthly dues for April 2026'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['due_type'].choices = [
            (DueType.MONTHLY, DueType.MONTHLY.label),
            (DueType.SPECIAL, DueType.SPECIAL.label),
        ]
        # Only show approved, active members in the dropdown
        from accounts.models import CustomUser
        self.fields['member'].queryset = CustomUser.objects.filter(
            is_approved=True,
            is_active=True
        ).order_by('last_name', 'first_name')

    def clean(self):
        cleaned_data = super().clean()
        member = cleaned_data.get('member')
        due_type = cleaned_data.get('due_type')
        amount = cleaned_data.get('amount')

        if not amount and due_type == DueType.MONTHLY and member:
            settings = PaymentSettings.get()
            if settings.monthly_due_amount and settings.monthly_due_amount > 0:
                cleaned_data['amount'] = settings.monthly_due_amount
            else:
                raise forms.ValidationError(
                    "Enter an amount, or set the fixed monthly dues amount in Monthly Due Settings first."
                )
        elif not amount:
            self.add_error('amount', "Amount is required for this due type.")

        return cleaned_data


# --- SECTION: Payment Settings Form (Admin) ---
# Purpose: Admin configures monthly dues settings.

class PaymentSettingsForm(forms.ModelForm):
    class Meta:
        model = PaymentSettings
        fields = [
            'monthly_due_amount',
            'monthly_due_day',
        ]
        widgets = {
            'monthly_due_amount': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '0.01',
                'step': '0.01',
                'placeholder': 'e.g. 500.00',
            }),
            'monthly_due_day': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '1',
                'max': '28',
                'placeholder': 'e.g. 5',
            }),
        }
