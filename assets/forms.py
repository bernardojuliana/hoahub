"""
FILE: assets/forms.py
WHAT IT IS: Django forms for the assets app
WHAT IT DOES: Defines forms for adding assets, submitting borrow requests,
              and filing damage reports
WHY IT EXISTS: Forms validate user input before it reaches the database.
"""

from django import forms
from .models import Asset, BorrowRequest, DamageReport
import os

# Allowed image types for asset photos and damage reports
ALLOWED_IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png']
ALLOWED_PROOF_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.pdf']
MAX_UPLOAD_SIZE_BYTES = 5 * 1024 * 1024  # 5MB


# --- SECTION: Asset Form (Admin) ---
# Purpose: Admin uses this to add or edit an asset in the inventory.

class AssetForm(forms.ModelForm):
    """Form for creating or editing an HOA asset."""

    class Meta:
        model = Asset
        fields = [
            'name', 'category', 'quantity', 'quantity_available',
            'condition', 'status', 'description', 'purchase_date',
            'expected_lifespan_months', 'maintenance_history',
            'disposal_status', 'photo',
            'rental_fee', 'security_deposit',
        ]
        widgets = {
            'name':               forms.TextInput(attrs={'class': 'form-control'}),
            'category':           forms.Select(attrs={'class': 'form-select'}),
            'quantity':           forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'quantity_available': forms.NumberInput(attrs={'class': 'form-control', 'min': 0}),
            'condition':          forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'e.g. Good, Fair, Needs repair'}),
            'status':             forms.Select(attrs={'class': 'form-select'}),
            'description':        forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'purchase_date':      forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
            'expected_lifespan_months': forms.NumberInput(attrs={'class': 'form-control', 'min': 1}),
            'maintenance_history': forms.Textarea(attrs={'class': 'form-control', 'rows': 3}),
            'disposal_status':    forms.Select(attrs={'class': 'form-select'}),
            'photo':              forms.ClearableFileInput(attrs={'class': 'form-control'}),
            'rental_fee':         forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01', 'placeholder': '0.00'}),
            'security_deposit':   forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01', 'placeholder': '0.00'}),
        }

    def clean_photo(self):
        """Validate photo file type and size."""
        photo = self.cleaned_data.get('photo')
        if photo and hasattr(photo, 'name'):
            ext = os.path.splitext(photo.name)[1].lower()
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                raise forms.ValidationError("Only JPG and PNG images are allowed.")
            if photo.size > MAX_UPLOAD_SIZE_BYTES:
                raise forms.ValidationError("Image must be under 5MB.")
        return photo

    def clean(self):
        """Make sure quantity_available does not exceed total quantity."""
        cleaned_data = super().clean()
        quantity = cleaned_data.get('quantity')
        quantity_available = cleaned_data.get('quantity_available')

        if quantity is not None and quantity_available is not None:
            if quantity_available > quantity:
                raise forms.ValidationError(
                    "Available quantity cannot be greater than total quantity."
                )
        return cleaned_data


class BorrowRequestForm(forms.ModelForm):
    """Form for members to submit a borrow request for an asset."""

    class Meta:
        model = BorrowRequest
        fields = ['quantity_requested', 'purpose', 'borrow_date']
        widgets = {
            'quantity_requested': forms.NumberInput(
                attrs={
                    'class': 'form-control',
                    'min': 1
                }
            ),
            'purpose': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'Why do you need this asset?'
                }
            ),
            'borrow_date': forms.DateInput(
                attrs={
                    'class': 'form-control',
                    'type': 'date'
                }
            ),
        }


# --- SECTION: Admin Remarks Form ---
# Purpose: Admin uses this to add remarks when approving or rejecting a request.

class AdminRemarksForm(forms.ModelForm):
    """Simple form for admin to add remarks when acting on a borrow request."""

    class Meta:
        model = BorrowRequest
        fields = ['admin_remarks']
        widgets = {
            'admin_remarks': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 3,
                'placeholder': 'Add a note for the member (optional)'
            })
        }
        
# --- SECTION: Admin Borrow Approval Form ---
# Purpose: Admin sets the return date when approving a borrow request.

class AdminBorrowApprovalForm(forms.ModelForm):
    """Form used by admins to set the return date and approve a request."""

    class Meta:
        model = BorrowRequest
        fields = ['return_date', 'admin_remarks']
        widgets = {
            'return_date': forms.DateInput(
                attrs={
                    'class': 'form-control',
                    'type': 'date'
                }
            ),
            'admin_remarks': forms.Textarea(
                attrs={
                    'class': 'form-control',
                    'rows': 3,
                    'placeholder': 'Add a note for the member (optional)'
                }
            ),
        }

    def clean_return_date(self):
        return_date = self.cleaned_data.get('return_date')

        if not return_date:
            raise forms.ValidationError(
                "Return date is required."
            )

        if self.instance.borrow_date and return_date < self.instance.borrow_date:
            raise forms.ValidationError(
                "Return date must be on or after the borrow date."
            )

        return return_date


class AdminRejectRemarksForm(AdminRemarksForm):
    admin_remarks = forms.CharField(
        required=True,
        label="Reason for Rejection",
        widget=forms.Textarea(attrs={
            'class': 'form-control',
            'rows': 3,
            'placeholder': 'Explain why this request is rejected'
        })
    )


# --- SECTION: Damage Report Form (Member) ---
# Purpose: Member files this when returning a damaged asset.

class DamageReportForm(forms.ModelForm):
    """Form for members to report damage on a borrowed asset."""

    class Meta:
        model = DamageReport
        fields = ['description', 'photo']
        widgets = {
            'description': forms.Textarea(attrs={'class': 'form-control', 'rows': 4, 'placeholder': 'Describe the damage in detail'}),
            'photo':       forms.ClearableFileInput(attrs={'class': 'form-control'}),
        }

    def clean_photo(self):
        """Validate damage photo file type and size."""
        photo = self.cleaned_data.get('photo')
        if photo and hasattr(photo, 'name'):
            ext = os.path.splitext(photo.name)[1].lower()
            if ext not in ALLOWED_IMAGE_EXTENSIONS:
                raise forms.ValidationError("Only JPG and PNG images are allowed.")
            if photo.size > MAX_UPLOAD_SIZE_BYTES:
                raise forms.ValidationError("Image must be under 5MB.")
        return photo


class DepositReturnForm(forms.ModelForm):
    """Form for recording how a refundable asset deposit was returned."""

    class Meta:
        model = BorrowRequest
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
