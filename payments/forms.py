"""
FILE: payments/forms.py
WHAT IT IS: Django forms for the payments app
WHAT IT DOES: Defines forms for creating dues (admin) and submitting payments (member)
WHY IT EXISTS: Forms validate and sanitize all user input before saving to the database.
"""

from django import forms
from .models import Due, DueType, Payment, PaymentSettings
import os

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
            'placeholder': 'Leave blank to compute monthly dues by lot size',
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
            if settings.monthly_due_rate_per_sqm and member.lot_size_sqm:
                cleaned_data['amount'] = member.lot_size_sqm * settings.monthly_due_rate_per_sqm
            else:
                raise forms.ValidationError(
                    "Enter an amount, or set the member lot size and monthly due rate per sqm first."
                )
        elif not amount:
            self.add_error('amount', "Amount is required for this due type.")

        return cleaned_data


# --- SECTION: Payment Submission Form (Member) ---
# Purpose: Member submits this to upload proof of payment for a due.

class PaymentSubmitForm(forms.ModelForm):
    """Form for members to submit payment proof for one of their dues."""

    proof_image = forms.FileField(
        required=True,
        widget=forms.ClearableFileInput(attrs={
            'class': 'form-control',
            'required': 'required',
        }),
        error_messages={
            'required': 'Proof of payment is required.',
        },
    )

    class Meta:
        model = Payment
        fields = ['amount_paid', 'proof_image', 'reference_number']
        widgets = {
            'amount_paid':      forms.NumberInput(attrs={'class': 'form-control', 'placeholder': '0.00', 'min': '0.01', 'step': '0.01'}),
            'reference_number': forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. GCash ref# 12345678'}),
        }

    def clean_proof_image(self):
        """
        Validate the uploaded proof image.
        IMPORTANT: We check file extension AND size — never trust user uploads blindly.
        """
        proof = self.cleaned_data.get('proof_image')

        if not proof:
            raise forms.ValidationError("Proof of payment is required.")

        ext = os.path.splitext(proof.name)[1].lower()
        if ext not in ALLOWED_PROOF_EXTENSIONS:
            raise forms.ValidationError(
                "Invalid file type. Please upload a JPG, PNG, or PDF file."
            )
        if proof.size > MAX_UPLOAD_SIZE_BYTES:
            raise forms.ValidationError(
                "File is too large. Maximum allowed size is 5MB."
            )

        signatures = PROOF_SIGNATURES.get(ext)
        if signatures:
            position = proof.tell()
            proof.seek(0)
            header = proof.read(16)
            proof.seek(position)
            if not any(header.startswith(signature) for signature in signatures):
                raise forms.ValidationError(
                    "The uploaded proof does not match its file type."
                )

        return proof


# --- SECTION: Admin Verification Form ---
# Purpose: Admin uses this to add remarks when verifying or rejecting a payment.

class PaymentReviewForm(forms.ModelForm):
    """Form for admin to add remarks when reviewing a payment submission."""

    class Meta:
        model = Payment
        fields = ['admin_remarks']
        widgets = {
            'admin_remarks': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Optional note to the member about this payment'
            })
        }


class PaymentRejectForm(PaymentReviewForm):
    admin_remarks = forms.CharField(
        required=True,
        label="Reason for Rejection",
        widget=forms.Textarea(attrs={
            'class': 'form-control',
            'rows': 3,
            'placeholder': 'Explain why this payment is rejected'
        })
    )


# --- SECTION: Payment Settings Form (Admin) ---
# Purpose: Admin configures the GCash/bank account details shown to members.

class PaymentSettingsForm(forms.ModelForm):
    class Meta:
        model = PaymentSettings
        fields = [
            'gcash_name', 'gcash_number', 'gcash_qr_image',
            'bank_name', 'bank_account_name', 'bank_account_number',
            'monthly_due_rate_per_sqm',
            'monthly_due_day',
            'additional_instructions',
        ]
        widgets = {
            'gcash_name':               forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. HOA Hub Collections'}),
            'gcash_number':             forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 09171234567'}),
            'gcash_qr_image':           forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'bank_name':                forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. BDO, BPI, Metrobank'}),
            'bank_account_name':        forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. HOA Hub Inc.'}),
            'bank_account_number':      forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. 1234-5678-9012'}),
            'monthly_due_rate_per_sqm': forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01', 'placeholder': 'e.g. 5.00'}),
            'monthly_due_day': forms.NumberInput(attrs={
                'class': 'form-control',
                'min': '1',
                'max': '28',
                'placeholder': 'e.g. 5'
            }),
            'additional_instructions':  forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Any additional payment instructions for members...'}),
        }
