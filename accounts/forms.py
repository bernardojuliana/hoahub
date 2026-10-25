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
from .models import CustomUser, UserRole, PendingRegistration, Property

import os 
import re


DOCUMENT_SIGNATURES = {
    '.jpg': (b'\xff\xd8\xff',),
    '.jpeg': (b'\xff\xd8\xff',),
    '.png': (b'\x89PNG\r\n\x1a\n',),
    '.pdf': (b'%PDF-',),
}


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


def _get_file_extension(uploaded_file):
    """Return a normalized file extension from an uploaded file name."""
    return os.path.splitext(uploaded_file.name)[1].lower()


def _validate_upload(uploaded_file, *, allowed_extensions, max_size, size_label, file_type_label):
    """Validate an uploaded file by extension, size, and simple file signature."""
    file_extension = _get_file_extension(uploaded_file)
    if file_extension not in allowed_extensions:
        raise forms.ValidationError(
            f"Invalid file type. Only {file_type_label} files are allowed."
        )

    if uploaded_file.size > max_size:
        raise forms.ValidationError(
            f"File is too large. Maximum allowed size is {size_label}."
        )

    signatures = DOCUMENT_SIGNATURES.get(file_extension)
    if signatures:
        position = uploaded_file.tell()
        uploaded_file.seek(0)
        header = uploaded_file.read(16)
        uploaded_file.seek(position)
        if not any(header.startswith(signature) for signature in signatures):
            raise forms.ValidationError(
                "The uploaded file content does not match its file type."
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
            'pattern': "[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ '\-]*",
            'title': "Use letters, spaces, hyphens, or apostrophes only.",
        })
    )

    last_name = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Last Name',
            'pattern': "[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ '\-]*",
            'title': "Use letters, spaces, hyphens, or apostrophes only.",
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
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g. Block 3, Lot 12, Phase 2',
        })
    )

    block = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Block'})
    )

    lot = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Lot'})
    )

    STREET_CHOICES = [
        ('', 'Select Street'),
        ('Fuchsia St', 'Fuchsia St'),
        ('Lobella St', 'Lobella St'),
        ('Aster St', 'Aster St'),
        ('Lupinos St', 'Lupinos St'),
        ('Primulas St', 'Primulas St'),
        ('Celosia St.', 'Celosia St.'),
        ('Cactus St.', 'Cactus St.'),
        ('Passiflora St.', 'Passiflora St.'),
        ('Linaria St.', 'Linaria St.'),
    ]

    street = forms.ChoiceField(
        choices=STREET_CHOICES,
        required=True,
        widget=forms.Select(attrs={'class': 'form-select'})
    )

    lot_size_sqm = forms.DecimalField(
        max_digits=6,
        decimal_places=2,
        required=True,
        widget=forms.NumberInput(attrs={
            'class': 'form-control',
            'placeholder': 'Lot size sqm',
            'min': '0.01',
            'step': '0.01',
            'required': 'required',
        })
    )

    linked_homeowner = forms.ModelChoiceField(
        queryset=CustomUser.objects.none(),
        required=False,
        widget=forms.Select(attrs={'class': 'form-select'}),
        help_text="For tenants: choose the homeowner account if it already exists."
    )

    landlord_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control', 'placeholder': 'Landlord/Homeowner Name'})
    )

    landlord_contact_number = forms.CharField(
        max_length=11,
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g. 09171234567',
            'inputmode': 'numeric',
            'pattern': '09[0-9]{9}',
            'minlength': '11',
            'maxlength': '11',
            'oninput': "this.value=this.value.replace(/[^0-9]/g,'').slice(0,11)",
        })
    )

    landlord_address = forms.CharField(
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'Landlord/Homeowner Address',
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
            'minlength': '11',
            'maxlength': '11',
            'oninput': "this.value=this.value.replace(/[^0-9]/g,'').slice(0,11)",
            'onkeydown': "return /[0-9]|Backspace|Delete|ArrowLeft|ArrowRight|Tab|Home|End/.test(event.key)",
        })
    )

    # Document upload — required proof of residency/authority for registration.
    document = forms.FileField(
        required=True,
        widget=forms.ClearableFileInput(attrs={
            'class': 'form-control',
            'required': 'required',
        }),
        help_text="Required: Upload a valid ID, proof of residency, lease contract, or authorization letter (JPG, PNG, PDF — max 5MB)",
        error_messages={'required': 'Proof of residency or authorization document is required.'}
    )

    terms_accepted = forms.BooleanField(
        required=True,
        widget=forms.CheckboxInput(attrs={'class': 'form-check-input'}),
        error_messages={'required': 'You must accept the terms and conditions to register.'}
    )

    class Meta:
        model = CustomUser
        fields = [
            'username', 'first_name', 'last_name', 'email',
            'role', 'block', 'lot', 'street', 'lot_size_sqm', 'address', 'contact_number',
            'linked_homeowner', 'landlord_name', 'landlord_contact_number', 'landlord_address',
            'password1', 'password2',
            'document', 'terms_accepted',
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
        self.fields['linked_homeowner'].queryset = CustomUser.objects.filter(
            role=UserRole.HOMEOWNER,
            is_approved=True,
            is_active=True,
        ).order_by('last_name', 'first_name', 'username')

    def clean(self):
        cleaned_data = super().clean()
        role = cleaned_data.get('role')
        block = cleaned_data.get('block', '').strip()
        lot = cleaned_data.get('lot', '').strip()
        street = cleaned_data.get('street', '').strip()

        if (
            role == UserRole.HOMEOWNER
            and block
            and lot
            and street
        ):
            existing_homeowner = CustomUser.objects.filter(
                role=UserRole.HOMEOWNER,
                block__iexact=block,
                lot__iexact=lot,
                street__iexact=street,
                is_deleted=False,
            ).exists()

            pending_homeowner = PendingRegistration.objects.filter(
                role=UserRole.HOMEOWNER,
                block__iexact=block,
                lot__iexact=lot,
                street__iexact=street,
            ).exists()

            existing_property = Property.objects.filter(
                block__iexact=block,
                lot__iexact=lot,
                street__iexact=street,
                is_active=True,
            ).exists()

            if existing_homeowner or pending_homeowner or existing_property:
                self.add_error(
                    'lot',
                    'A homeowner account already exists or is '
                    'pending registration for this address.'
                )
        
        if role == UserRole.TENANT:
            linked_homeowner = cleaned_data.get('linked_homeowner')

            if not linked_homeowner:
                self.add_error(
                    'linked_homeowner',
                    'Please select an existing homeowner.'
                )
            else:
                homeowner_block = (
                    linked_homeowner.block or ''
                ).strip().casefold()

                homeowner_lot = (
                    linked_homeowner.lot or ''
                ).strip().casefold()

                homeowner_street = (
                    linked_homeowner.street or ''
                ).strip().casefold()

                if (
                    block.casefold() != homeowner_block
                    or lot.casefold() != homeowner_lot
                    or street.casefold() != homeowner_street
                ):
                    self.add_error(
                        'lot',
                        'Your Block, Lot, and Street must match '
                        'the selected homeowner account.'
                    )


        landlord_contact = cleaned_data.get('landlord_contact_number', '').strip()
        if landlord_contact and not re.fullmatch(r'09\d{9}', landlord_contact):
            self.add_error(
                'landlord_contact_number',
                "Enter a valid 11-digit Philippine mobile number starting with 09."
            )

        return cleaned_data

    def clean_lot_size_sqm(self):
        lot_size = self.cleaned_data.get('lot_size_sqm')
        if lot_size is not None and lot_size <= 0:
            raise forms.ValidationError("Lot size must be greater than 0 square meters.")
        return lot_size

    def clean_first_name(self):
        name = self.cleaned_data.get('first_name', '').strip()
        if not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:[ '\-][A-Za-zÀ-ÖØ-öø-ÿ]+)*", name):
            raise forms.ValidationError(
                "Enter a valid first name using letters only (spaces, hyphens, and apostrophes are allowed)."
            )
        return name

    def clean_last_name(self):
        name = self.cleaned_data.get('last_name', '').strip()
        if not re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:[ '\-][A-Za-zÀ-ÖØ-öø-ÿ]+)*", name):
            raise forms.ValidationError(
                "Enter a valid last name using letters only (spaces, hyphens, and apostrophes are allowed)."
            )
        return name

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
            _validate_upload(
                document,
                allowed_extensions=ALLOWED_DOCUMENT_EXTENSIONS,
                max_size=MAX_UPLOAD_SIZE_BYTES,
                size_label="5MB",
                file_type_label="JPG, PNG, and PDF",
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
        """Prevent duplicate usernames among non-deleted accounts."""
        username = self.cleaned_data.get('username')

        if username and CustomUser.objects.filter(
            username__iexact=username,
            is_deleted=False,
        ).exists():
            raise forms.ValidationError(
                "This username is already taken. "
                "Please choose a different one."
            )

        return username


    def clean_email(self):
        """Prevent duplicate email among non-deleted accounts."""
        email = self.cleaned_data.get('email', '').strip().lower()

        if not re.fullmatch(
            r"[^\s@]+@[^\s@]+\.com",
            email,
            flags=re.IGNORECASE,
        ):
            raise forms.ValidationError(
                "Enter a valid email address ending in .com "
                "(for example, name@example.com)."
            )

        if CustomUser.objects.filter(
            email__iexact=email,
            is_deleted=False,
        ).exists():
            raise forms.ValidationError(
                "This email address is already registered. "
                "Please use a different one."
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
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    block = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    lot = forms.CharField(
        max_length=50,
        required=True,
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    street = forms.ChoiceField(
        choices=RegistrationForm.STREET_CHOICES,
        required=True,
        widget=forms.Select(attrs={'class': 'form-select'})
    )

    lot_size_sqm = forms.DecimalField(
        max_digits=6,
        decimal_places=2,
        required=False,
        widget=forms.NumberInput(attrs={'class': 'form-control', 'min': '0', 'step': '0.01'})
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

    landlord_address = forms.CharField(
        max_length=255,
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    landlord_name = forms.CharField(
        max_length=150,
        required=False,
        widget=forms.TextInput(attrs={'class': 'form-control'})
    )

    landlord_contact_number = forms.CharField(
        max_length=11,
        required=False,
        widget=forms.TextInput(attrs={
            'class': 'form-control',
            'placeholder': 'e.g. 09171234567',
            'inputmode': 'numeric',
            'maxlength': '11',
        })
    )

    class Meta:
        model = CustomUser
        fields = [
            'first_name', 'last_name', 'email',
            'block', 'lot', 'street', 'lot_size_sqm', 'address',
            'contact_number', 'landlord_name', 'landlord_contact_number',
            'landlord_address', 'profile_picture', 'document'
        ]

    def clean(self):
        cleaned_data = super().clean()
        block = cleaned_data.get('block', '').strip()
        lot = cleaned_data.get('lot', '').strip()
        street = cleaned_data.get('street', '').strip()
        if block and lot and street:
            cleaned_data['address'] = f"Block {block}, Lot {lot}, {street}"
        landlord_contact = cleaned_data.get('landlord_contact_number', '').strip()
        if landlord_contact and not re.fullmatch(r'09\d{9}', landlord_contact):
            self.add_error(
                'landlord_contact_number',
                "Enter a valid 11-digit Philippine mobile number starting with 09."
            )
        return cleaned_data

    def clean_contact_number(self):
        """Validate Philippine mobile number: exactly 11 digits starting with 09."""
        number = self.cleaned_data.get('contact_number', '')
        if not re.fullmatch(r'09\d{9}', number):
            raise forms.ValidationError(
                "Enter a valid 11-digit Philippine mobile number starting with 09 (e.g. 09171234567)."
            )
        return number

    def clean_email(self):
        """Make sure the email address belongs only to this profile."""
        email = self.cleaned_data.get('email', '').strip().lower()
        existing_users = CustomUser.objects.filter(email__iexact=email)

        if self.instance and self.instance.pk:
            existing_users = existing_users.exclude(pk=self.instance.pk)

        if email and existing_users.exists():
            raise forms.ValidationError(
                "This email address is already registered. Please use a different one."
            )

        return email

    def clean_profile_picture(self):
        """Validate profile picture: JPG/PNG only, max 2MB."""
        picture = self.cleaned_data.get('profile_picture')

        if picture and picture is not False:
            _validate_upload(
                picture,
                allowed_extensions=ALLOWED_IMAGE_EXTENSIONS,
                max_size=MAX_PROFILE_PICTURE_SIZE_BYTES,
                size_label="2MB",
                file_type_label="JPG and PNG image",
            )

        return picture

    def clean_document(self):
        """Same file validation as the registration form."""
        document = self.cleaned_data.get('document')

        if document:
            _validate_upload(
                document,
                allowed_extensions=ALLOWED_DOCUMENT_EXTENSIONS,
                max_size=MAX_UPLOAD_SIZE_BYTES,
                size_label="5MB",
                file_type_label="JPG, PNG, and PDF",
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
