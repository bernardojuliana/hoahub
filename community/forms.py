"""
FILE: community/forms.py
WHAT IT IS: Django forms for the community app
WHAT IT DOES: Defines forms for announcements, complaints, service requests, and donations
"""

from django import forms
from .models import Announcement, Complaint, Donation


# --- SECTION: Announcement Form (Admin) ---

class AnnouncementForm(forms.ModelForm):
    class Meta:
        model = Announcement
        fields = ['title', 'content', 'event_date', 'status']
        widgets = {
            'title':      forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Announcement title'}),
            'content':    forms.Textarea(attrs={'class': 'form-control', 'rows': 6}),
            'event_date': forms.DateTimeInput(attrs={'class': 'form-control', 'type': 'datetime-local'}),
            'status':     forms.Select(attrs={'class': 'form-select'}),
        }


# --- SECTION: Shared validation for complaints and requests ---

class _SubjectDescriptionMixin:
    def clean_subject(self):
        subject = (self.cleaned_data.get('subject') or '').strip()
        if not subject:
            raise forms.ValidationError('Please enter a subject.')
        return subject

    def clean_description(self):
        description = (self.cleaned_data.get('description') or '').strip()
        if not description:
            raise forms.ValidationError('Please enter a description.')
        return description


# --- SECTION: Complaint Form (Member) ---

class ComplaintForm(_SubjectDescriptionMixin, forms.ModelForm):
    """Complaint form. Category is required."""

    class Meta:
        model = Complaint
        fields = ['category', 'subject', 'description']
        widgets = {
            'category': forms.Select(attrs={'class': 'form-select'}),
            'subject': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Brief subject of your concern',
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 5,
                'placeholder': 'Describe your complaint in detail',
            }),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['category'].required = True


# --- SECTION: Service Request Form (Member) ---

class RequestForm(_SubjectDescriptionMixin, forms.ModelForm):
    """Service request form. No category."""

    class Meta:
        model = Complaint
        fields = ['subject', 'description']
        widgets = {
            'subject': forms.TextInput(attrs={
                'class': 'form-control',
                'placeholder': 'Brief subject of your request',
            }),
            'description': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 5,
                'placeholder': 'Describe what you need from the HOA',
            }),
        }


# --- SECTION: Complaint Status Update Form (Admin) ---

class ComplaintUpdateForm(forms.ModelForm):
    class Meta:
        model = Complaint
        fields = ['status', 'admin_notes']
        widgets = {
            'status':      forms.Select(attrs={'class': 'form-select'}),
            'admin_notes': forms.Textarea(attrs={
                'class': 'form-control',
                'rows': 4,
                'placeholder': 'Add a note about how this is being handled',
            }),
        }


# --- SECTION: Donation Form (Admin) ---

class DonationForm(forms.ModelForm):
    class Meta:
        model = Donation
        fields = ['donor_name', 'donation_type', 'amount', 'item_description', 'fund_allocation', 'date_received']
        widgets = {
            'donor_name':       forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Full name of the donor'}),
            'donation_type':    forms.Select(attrs={'class': 'form-select'}),
            'amount':           forms.NumberInput(attrs={'class': 'form-control', 'min': 0, 'step': '0.01', 'placeholder': '0.00'}),
            'item_description': forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'Describe what was donated'}),
            'fund_allocation':  forms.Textarea(attrs={'class': 'form-control', 'rows': 3, 'placeholder': 'How will this donation be used?'}),
            'date_received':    forms.DateInput(attrs={'class': 'form-control', 'type': 'date'}),
        }

    def clean(self):
        cleaned_data = super().clean()
        donation_type = cleaned_data.get('donation_type')
        amount = cleaned_data.get('amount')
        item_description = cleaned_data.get('item_description')

        if donation_type == 'MONETARY' and not amount:
            raise forms.ValidationError("Please enter the amount for a monetary donation.")

        if donation_type == 'PHYSICAL' and not item_description:
            raise forms.ValidationError("Please describe the physical item donated.")

        return cleaned_data