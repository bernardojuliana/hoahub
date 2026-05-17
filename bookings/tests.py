from datetime import date, time
from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from accounts.models import CustomUser, UserRole
from payments.models import PaymentSettings

from .models import Amenity, Booking, BookingStatus


class MyBookingsPaymentQrTests(TestCase):
    def setUp(self):
        self.user = CustomUser.objects.create_user(
            username='member',
            password='StrongPass1!',
            role=UserRole.HOMEOWNER,
            is_approved=True,
        )
        self.amenity = Amenity.objects.create(
            name='Chair',
            rate_member=Decimal('100.00'),
            is_active=True,
        )
        PaymentSettings.objects.create(
            gcash_name='HOA Collections',
            gcash_number='09171234567',
        )

    def test_payment_qr_panel_shows_for_recent_paid_booking(self):
        booking = Booking.objects.create(
            member=self.user,
            amenity=self.amenity,
            booking_date=date(2026, 5, 17),
            start_time=time(18, 0),
            end_time=time(19, 0),
            purpose='play',
            number_of_guests=50,
            status=BookingStatus.PENDING,
        )

        self.client.force_login(self.user)
        response = self.client.get(
            reverse('bookings:my_bookings'),
            {'payment_for': booking.id},
        )

        self.assertContains(response, 'Payment QR for Chair')
        self.assertContains(response, 'PHP 100.00')
        self.assertContains(response, '09171234567')
