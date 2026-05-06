from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from .forms import PaymentSubmitForm


class PaymentSubmitFormTests(TestCase):
    def _form_data(self, **overrides):
        data = {
            'amount_paid': '500.00',
            'reference_number': 'GCASH-123456',
        }
        data.update(overrides)
        return data

    def test_proof_of_payment_is_required(self):
        form = PaymentSubmitForm(data=self._form_data())

        self.assertFalse(form.is_valid())
        self.assertIn('proof_image', form.errors)
        self.assertIn('Proof of payment is required.', form.errors['proof_image'])

    def test_rejects_mismatched_proof_file_signature(self):
        upload = SimpleUploadedFile(
            'receipt.pdf',
            b'this is not a real pdf',
            content_type='application/pdf',
        )

        form = PaymentSubmitForm(data=self._form_data(), files={'proof_image': upload})

        self.assertFalse(form.is_valid())
        self.assertIn('proof_image', form.errors)

    def test_accepts_valid_pdf_proof(self):
        upload = SimpleUploadedFile(
            'receipt.pdf',
            b'%PDF-1.4\n% payment receipt',
            content_type='application/pdf',
        )

        form = PaymentSubmitForm(data=self._form_data(), files={'proof_image': upload})

        self.assertTrue(form.is_valid(), form.errors)
