from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from .forms import ProfileEditForm, RegistrationForm, StrongSetPasswordForm
from .models import CustomUser, UserRole


class RegistrationFormTests(TestCase):
    def _form_data(self, **overrides):
        data = {
            'username': 'newmember',
            'first_name': 'New',
            'last_name': 'Member',
            'email': 'new@example.com',
            'role': UserRole.HOMEOWNER,
            'block': '3',
            'lot': '12',
            'street': 'Phase 2',
            'contact_number': '09171234567',
            'password1': 'StrongPass1!',
            'password2': 'StrongPass1!',
            'terms_accepted': 'on',
        }
        data.update(overrides)
        return data

    def test_rejects_weak_password(self):
        form = RegistrationForm(data=self._form_data(
            password1='password',
            password2='password',
        ))

        self.assertFalse(form.is_valid())
        self.assertIn('password1', form.errors)

    def test_rejects_duplicate_email_case_insensitive(self):
        CustomUser.objects.create_user(
            username='existing',
            email='Owner@Example.com',
            password='StrongPass1!',
        )

        form = RegistrationForm(data=self._form_data(email='owner@example.com'))

        self.assertFalse(form.is_valid())
        self.assertIn('email', form.errors)

    def test_document_is_required(self):
        form = RegistrationForm(data=self._form_data())

        self.assertFalse(form.is_valid())
        self.assertIn('document', form.errors)
        self.assertIn('Proof of residency or authorization document is required.', form.errors['document'])

    def test_rejects_document_with_mismatched_file_signature(self):
        upload = SimpleUploadedFile(
            'proof.pdf',
            b'this is not really a pdf',
            content_type='application/pdf',
        )

        form = RegistrationForm(data=self._form_data(), files={'document': upload})

        self.assertFalse(form.is_valid())
        self.assertIn('document', form.errors)

    def test_accepts_valid_pdf_document_signature(self):
        upload = SimpleUploadedFile(
            'proof.pdf',
            b'%PDF-1.4\n% test file',
            content_type='application/pdf',
        )

        form = RegistrationForm(data=self._form_data(), files={'document': upload})

        self.assertTrue(form.is_valid(), form.errors)


class ProfileEditFormTests(TestCase):
    def test_rejects_duplicate_email_but_allows_current_users_email(self):
        user = CustomUser.objects.create_user(
            username='member',
            email='member@example.com',
            password='StrongPass1!',
        )
        CustomUser.objects.create_user(
            username='other',
            email='other@example.com',
            password='StrongPass1!',
        )

        allowed_form = ProfileEditForm(data={
            'first_name': 'Member',
            'last_name': 'User',
            'email': 'MEMBER@example.com',
            'block': '1',
            'lot': '2',
            'street': 'Main Street',
            'contact_number': '09171234567',
        }, instance=user)
        duplicate_form = ProfileEditForm(data={
            'first_name': 'Member',
            'last_name': 'User',
            'email': 'other@example.com',
            'block': '1',
            'lot': '2',
            'street': 'Main Street',
            'contact_number': '09171234567',
        }, instance=user)

        self.assertTrue(allowed_form.is_valid(), allowed_form.errors)
        self.assertFalse(duplicate_form.is_valid())
        self.assertIn('email', duplicate_form.errors)


class StrongSetPasswordFormTests(TestCase):
    def test_admin_reset_form_uses_strong_password_rules(self):
        user = CustomUser.objects.create_user(
            username='member',
            email='member@example.com',
            password='StrongPass1!',
        )
        form = StrongSetPasswordForm(user, data={
            'new_password1': 'password',
            'new_password2': 'password',
        })

        self.assertFalse(form.is_valid())
        self.assertIn('new_password1', form.errors)
