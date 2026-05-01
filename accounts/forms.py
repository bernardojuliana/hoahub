"""
FILE: accounts/forms.py
WHAT IT IS: Django forms for the accounts app
WHAT IT DOES: Defines forms for user registration, login, and profile editing
WHY IT EXISTS: Forms handle data validation and sanitization — they make sure
               users submit correct, safe data before it touches the database.

Forms defined here:
  - RegistrationForm  → new user sign-up (name, email, password, role, address)
  - ProfileEditForm   → edit your own profile info
"""

from django import forms
from django.contrib.auth.forms import UserCreationForm, PasswordChangeForm, SetPasswordForm
from .models import CustomUser, UserRole

import os
import re


def _validate_strong_password(password):
    """Raise ValidationError if password does not meet strength requirements."""
    errors = []
    if len(password) < 8:
        errors.append("at least 8 characters")
    if not re.search(r'[A-Z]', password):
        errors.append("at least one uppercase letter")
    if not re.search(r'[a-z]', password):
        errors.append("at least one lowercase letter")
    if not re.search(r'\d', password):
        errors.append("at least one number (0–9)")
    if not re.search(r'[!@#$%^&*()\-_=+\[\]{};:\'",.<>?/\\|`~]', password):
        errors.append("at least one special character (!@#$%... etc.)")
    if errors:
        raise forms.ValidationError(
            "Password must contain: " + ", ".join(errors) + "."
        )


# --- SECTION: Allowed File Types ---
# Purpose: Restrict uploaded documents to safe file types only.
# IMPORTANT: Never allow .exe, .php, .js uploads — security risk!
ALLOWED_DOCUMENT_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.pdf']
MAX_UPLOAD_SIZE_BYTES = 5 * 1024 * 1024  # 5 MB limit

ALLOWED_IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png']
MAX_PROFILE_PICTURE_SIZE_BYTES = 2 * 1024 * 1024  # 2 MB limit


# --- SECTION: Registration Form ---
# Purpose: The sign-up form for new HOA members.
# New accounts are set to inactive (is_approved=False) until admin approves them.

class RegistrationForm(UserCreationForm):
    """
    Form for new user registration.
    Extends Django's built-in UserCreationForm which already handles
    password fields and password confirmation matching.
    """

    # First and last name — required for HOA records
    first_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'First Name',
        })
    )

    last_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Last Name',
        })
    )

    # Email — required for notifications
    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={
            'class': 'form-control',
            'placeholder': 'Email Address',
        })
    )

    # Role — Homeowner or Tenant only (Admin accounts are created separately)
    role = forms.ChoiceField(
        # NOTE: We exclude ADMIN from self-registration — admins are created manually
        choices=[
            (UserRole.HOMEOWNER, 'Homeowner'),
            (UserRole.TENANT,    'Tenant'),
        ],
        widget=forms.Select(attrs={'class': 'form-select'})
    )

    # Address — unit/house number in the subdivision
    address = forms.CharField(
        max_length=255,
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g. Block 3, Lot 12, Phase 2',
        })
    )

    # Contact number
    contact_number = forms.CharField(
        max_length=11,
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g. 09171234567',
            'inputmode': 'numeric',
            'pattern': '09[0-9]{9}',
            'maxlength': '11',
            'oninput': "this.value=this.value.replace(/[^0-9]/g,'')",
            'onkeydown': "return /[0-9]|Backspace|Delete|ArrowLeft|ArrowRight|Tab|Home|End/.test(event.key)",
        })
    )

    # Document upload — optional at registration, can be added later on profile
    document = forms.FileField(
        required=False,
        widget=forms.ClearableFileInput(attrs={'class': 'form-control'}),
        help_text="Optional: Upload a valid ID or proof of residency (JPG, PNG, PDF — max 5MB)"
    )

    class Meta:
        model = CustomUser
        fields = [
            'username', 'first_name', 'last_name', 'email',
            'role', 'address', 'contact_number',
            'password1', 'password2',
            'document',
        ]

    def __init__(self, *args, **kwargs):
        """Add Bootstrap CSS classes to the username and password fields."""
        super().__init__(*args, **kwargs)

        # Apply Bootstrap styling to the inherited fields from UserCreationForm
        self.fields['username'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'Choose a username',
        })
        self.fields['password1'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'Create a password',
        })
        self.fields['password2'].widget.attrs.update({
            'class': 'form-control',
            'placeholder': 'Confirm your password',
        })

    def clean_password1(self):
        password = self.cleaned_data.get('password1')
        if password:
            _validate_strong_password(password)
        return password

    def clean_document(self):
        """
        Validate the uploaded document:
        - Must be JPG, PNG, or PDF only
        - Must be under 5MB

        IMPORTANT: This is a security check — we never trust file extensions
                   from the user without validating them.
        """
        document = self.cleaned_data.get('document')

        if document:
            # Check file extension
            file_extension = os.path.splitext(document.name)[1].lower()
            if file_extension not in ALLOWED_DOCUMENT_EXTENSIONS:
                raise forms.ValidationError(
                    "Invalid file type. Only JPG, PNG, and PDF files are allowed."
                )

            # Check file size
            if document.size > MAX_UPLOAD_SIZE_BYTES:
                raise forms.ValidationError(
                    "File is too large. Maximum allowed size is 5MB."
                )

        return document

    def clean_contact_number(self):
        """Validate Philippine mobile number: exactly 11 digits starting with 09."""
        number = self.cleaned_data.get('contact_number', '')
        if not re.fullmatch(r'09\d{9}', number):
            raise forms.ValidationError(
                "Enter a valid 11-digit Philippine mobile number starting with 09 (e.g. 09171234567)."
            )
        return number

    def clean_username(self):
        """Make sure the username is not already taken (case-insensitive)."""
        username = self.cleaned_data.get('username')
        if username and CustomUser.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(
                "This username is already taken. Please choose a different one."
            )
        return username

    def clean_email(self):
        """Make sure the email address is not already registered."""
        email = self.cleaned_data.get('email')
        if CustomUser.objects.filter(email=email).exists():
            raise forms.ValidationError(
                "This email address is already registered. Please use a different one."
            )
        return email


# --- SECTION: Profile Edit Form ---
# Purpose: Let members update their own profile information.
# NOTE: Password changes are handled separately through Django's built-in views.

class ProfileEditForm(forms.ModelForm):
    """
    Form for editing an existing user's profile.
    Members can update their name, contact number, address, and document upload.
    They cannot change their role or username here.
    """

    first_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    last_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    email = forms.EmailField(
        required=True,
        widget=forms.EmailInput(attrs={'class': 'form-control'})
    )

    address = forms.CharField(
        max_length=255,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    contact_number = forms.CharField(
        max_length=11,
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g. 09171234567',
            'inputmode': 'numeric',
            'pattern': '09[0-9]{9}',
            'maxlength': '11',
            'oninput': "this.value=this.value.replace(/[^0-9]/g,'')",
            'onkeydown': "return /[0-9]|Backspace|Delete|ArrowLeft|ArrowRight|Tab|Home|End/.test(event.key)",
        })
    )

    profile_picture = forms.ImageField(
        required=False,
        widget=forms.ClearableFileInput(attrs={'class': 'form-control'}),
        help_text="Upload a profile picture (JPG, PNG — max 2MB)"
    )

    document = forms.FileField(
        required=False,
        widget=forms.ClearableFileInput(attrs={'class': 'form-control'}),
        help_text="Replace your document (JPG, PNG, PDF — max 5MB)"
    )

    class Meta:
        model = CustomUser
        fields = ['first_name', 'last_name', 'email', 'address', 'contact_number', 'profile_picture', 'document']

    def clean_contact_number(self):
        """Validate Philippine mobile number: exactly 11 digits starting with 09."""
        number = self.cleaned_data.get('contact_number', '')
        if not re.fullmatch(r'09\d{9}', number):
            raise forms.ValidationError(
                "Enter a valid 11-digit Philippine mobile number starting with 09 (e.g. 09171234567)."
            )
        return number

    def clean_profile_picture(self):
        """Validate profile picture: JPG/PNG only, max 2MB."""
        picture = self.cleaned_data.get('profile_picture')

        if picture and picture is not False:
            file_extension = os.path.splitext(picture.name)[1].lower()
            if file_extension not in ALLOWED_IMAGE_EXTENSIONS:
                raise forms.ValidationError(
                    "Invalid file type. Only JPG and PNG images are allowed."
                )
            if picture.size > MAX_PROFILE_PICTURE_SIZE_BYTES:
                raise forms.ValidationError(
                    "Image is too large. Maximum allowed size is 2MB."
                )

        return picture

    def clean_document(self):
        """Same file validation as the registration form."""
        document = self.cleaned_data.get('document')

        if document:
            file_extension = os.path.splitext(document.name)[1].lower()
            if file_extension not in ALLOWED_DOCUMENT_EXTENSIONS:
                raise forms.ValidationError(
                    "Invalid file type. Only JPG, PNG, and PDF files are allowed."
                )
            if document.size > MAX_UPLOAD_SIZE_BYTES:
                raise forms.ValidationError(
                    "File is too large. Maximum allowed size is 5MB."
                )

        return document


# --- SECTION: Strong Password Forms ---

class StrongPasswordChangeForm(PasswordChangeForm):
    def clean_new_password1(self):
        password = self.cleaned_data.get('new_password1')
        if password:
            _validate_strong_password(password)
        return password


class StrongSetPasswordForm(SetPasswordForm):
    def clean_new_password1(self):
        password = self.cleaned_data.get('new_password1')
        if password:
            _validate_strong_password(password)
        return password
