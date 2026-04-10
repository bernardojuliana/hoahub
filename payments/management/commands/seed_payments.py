"""
FILE: payments/management/commands/seed_payments.py
WHAT IT IS: Django management command — python manage.py seed_payments
WHAT IT DOES: Creates realistic test dues and payment submissions for all
              non-admin test users so you can exercise the full payment
              workflow (create due → submit proof → verify/reject) without
              manual data entry.

USAGE:
  python manage.py seed_payments            # add test data (skips if already exists)
  python manage.py seed_payments --reset    # wipe existing seed data, then recreate
"""

import io
import os
from datetime import date, timedelta
from decimal import Decimal

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model
from django.utils import timezone

from payments.models import Due, DueType, Payment, PaymentStatus

User = get_user_model()

# ── Helpers ────────────────────────────────────────────────────────────────────

def _make_proof_png(label: str, color: tuple) -> ContentFile:
    """
    Generate a tiny 120×60 PNG receipt stub using Pillow.
    This satisfies Django's ImageField without needing a real screenshot.
    """
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new('RGB', (120, 60), color=color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, 119, 59], outline=(0, 0, 0), width=1)
    # Draw label text (use default font — no external font needed)
    draw.text((6, 8),  'GCash Receipt',  fill=(255, 255, 255))
    draw.text((6, 24), label[:18],        fill=(255, 255, 255))
    draw.text((6, 40), 'SEED DATA',       fill=(200, 200, 200))

    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    return ContentFile(buf.read())


today = date.today()

# ── Seed data definition ───────────────────────────────────────────────────────
# Each entry: (username, due_type, amount, due_date_offset, description,
#              payment_status | None, amount_paid | None, reference_number)
#
# due_date_offset: days from today (negative = past/overdue)
# payment_status None  → due has no payment submission yet (stays unpaid)
# payment_status value → a Payment record is created with that status

SEED_DATA = [
    # ── homeowner1 (Juan Dela Cruz) ──────────────────────────────────────────
    # Verified monthly due (fully paid)
    ('homeowner1', DueType.MONTHLY,  Decimal('500.00'), -30,
     'Monthly dues for March 2026',
     PaymentStatus.VERIFIED, Decimal('500.00'), 'GC-202603150001'),

    # Verified monthly due (fully paid)
    ('homeowner1', DueType.MONTHLY,  Decimal('500.00'), -60,
     'Monthly dues for February 2026',
     PaymentStatus.VERIFIED, Decimal('500.00'), 'GC-202602100002'),

    # Pending payment — submitted, waiting for admin
    ('homeowner1', DueType.MONTHLY,  Decimal('500.00'),  5,
     'Monthly dues for April 2026',
     PaymentStatus.PENDING,  Decimal('500.00'), 'GC-202604050003'),

    # Rejected payment — member needs to resubmit
    ('homeowner1', DueType.AMENITY,  Decimal('1500.00'), -10,
     'Clubhouse booking fee — March party',
     PaymentStatus.REJECTED, Decimal('1500.00'), 'GC-202603200004'),

    # Overdue — no payment submitted yet
    ('homeowner1', DueType.PARKING,  Decimal('300.00'), -15,
     'Parking fee for Q1 2026',
     None, None, None),

    # Upcoming — not yet paid
    ('homeowner1', DueType.MONTHLY,  Decimal('500.00'),  30,
     'Monthly dues for May 2026',
     None, None, None),

    # ── homeowner2 (Maria Santos) ────────────────────────────────────────────
    # Verified monthly dues (3 months history)
    ('homeowner2', DueType.MONTHLY,  Decimal('500.00'), -60,
     'Monthly dues for February 2026',
     PaymentStatus.VERIFIED, Decimal('500.00'), 'GC-202602080010'),

    ('homeowner2', DueType.MONTHLY,  Decimal('500.00'), -30,
     'Monthly dues for March 2026',
     PaymentStatus.VERIFIED, Decimal('500.00'), 'GC-202603060011'),

    # Current month — pending
    ('homeowner2', DueType.MONTHLY,  Decimal('500.00'),  5,
     'Monthly dues for April 2026',
     PaymentStatus.PENDING,  Decimal('500.00'), 'GC-202604030012'),

    # Special assessment — unpaid (overdue)
    ('homeowner2', DueType.SPECIAL,  Decimal('2000.00'), -20,
     'Special assessment: road repair fund',
     None, None, None),

    # ── tenant1 (Carlo Reyes) ────────────────────────────────────────────────
    # One verified payment
    ('tenant1', DueType.MONTHLY,  Decimal('350.00'), -30,
     'Monthly dues for March 2026',
     PaymentStatus.VERIFIED, Decimal('350.00'), 'GC-202603120020'),

    # Pending payment this month
    ('tenant1', DueType.MONTHLY,  Decimal('350.00'),  5,
     'Monthly dues for April 2026',
     PaymentStatus.PENDING,  Decimal('350.00'), 'GC-202604070021'),

    # Overdue — no payment
    ('tenant1', DueType.OTHER,    Decimal('200.00'), -45,
     'Visitor pass fee — January 2026',
     None, None, None),

    # ── tenant2 (Ana Flores) ─────────────────────────────────────────────────
    # Rejected then resubmitted as pending
    ('tenant2', DueType.MONTHLY,  Decimal('350.00'), -30,
     'Monthly dues for March 2026',
     PaymentStatus.REJECTED, Decimal('300.00'), ''),   # wrong amount — rejected

    ('tenant2', DueType.MONTHLY,  Decimal('350.00'),  5,
     'Monthly dues for April 2026',
     PaymentStatus.PENDING,  Decimal('350.00'), 'GC-202604020030'),

    # Clean upcoming due
    ('tenant2', DueType.MONTHLY,  Decimal('350.00'),  35,
     'Monthly dues for May 2026',
     None, None, None),
]


class Command(BaseCommand):
    help = 'Seed test dues and payment records for all HOA Hub member accounts.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--reset',
            action='store_true',
            help='Delete all existing seeded dues/payments before recreating.',
        )

    def handle(self, *args, **options):
        # ── Optional reset ─────────────────────────────────────────────────
        if options['reset']:
            usernames = ['homeowner1', 'homeowner2', 'tenant1', 'tenant2']
            users = User.objects.filter(username__in=usernames)
            deleted_payments, _ = Payment.objects.filter(member__in=users).delete()
            deleted_dues,     _ = Due.objects.filter(member__in=users).delete()
            self.stdout.write(self.style.WARNING(
                f'  Reset: deleted {deleted_payments} payment(s) and {deleted_dues} due(s).'
            ))

        self.stdout.write('')
        self.stdout.write(self.style.HTTP_INFO('  HOA Hub — Payment Data Seeder'))
        self.stdout.write('  ' + '-' * 60)

        dues_created     = 0
        payments_created = 0
        skipped          = 0

        for (username, due_type, amount, offset,
             description, pay_status, amount_paid, ref_num) in SEED_DATA:

            # Resolve member
            try:
                member = User.objects.get(username=username)
            except User.DoesNotExist:
                self.stdout.write(self.style.ERROR(
                    f'  SKIP  User "{username}" not found — run seed_users first.'
                ))
                skipped += 1
                continue

            due_date = today + timedelta(days=offset)

            # Create the Due
            due, due_created = Due.objects.get_or_create(
                member=member,
                due_type=due_type,
                amount=amount,
                due_date=due_date,
                defaults={'description': description, 'is_paid': False},
            )

            if due_created:
                dues_created += 1
            else:
                skipped += 1
                continue   # already seeded — skip its payment too

            # Create the Payment if a status was specified
            if pay_status is not None:
                # Generate a tiny proof image
                color_map = {
                    PaymentStatus.VERIFIED: (39, 174, 96),   # green
                    PaymentStatus.PENDING:  (52, 152, 219),  # blue
                    PaymentStatus.REJECTED: (231, 76, 60),   # red
                }
                color = color_map.get(pay_status, (100, 100, 100))
                img_content = _make_proof_png(f'PHP {amount_paid}', color)
                filename = f'seed_{username}_{due_type.lower()}_{due_date}.png'

                payment = Payment(
                    due=due,
                    member=member,
                    amount_paid=amount_paid,
                    reference_number=ref_num or '',
                    status=pay_status,
                    date_submitted=timezone.now(),
                )

                # Set admin remarks and review date for non-pending statuses
                if pay_status == PaymentStatus.VERIFIED:
                    due.is_paid = True
                    due.save()
                    payment.admin_remarks = 'Payment confirmed. Thank you!'
                    payment.date_reviewed = timezone.now()
                elif pay_status == PaymentStatus.REJECTED:
                    payment.admin_remarks = (
                        'Payment proof unclear or amount does not match. '
                        'Please resubmit with a clearer screenshot.'
                    )
                    payment.date_reviewed = timezone.now()

                payment.proof_image.save(filename, img_content, save=False)
                payment.save()
                payments_created += 1

            status_icon  = self.style.SUCCESS('  DUE+PAY') if pay_status else self.style.HTTP_INFO('  DUE ONLY')
            pay_label    = f' [{pay_status}]' if pay_status else ''
            self.stdout.write(
                f'{status_icon}  {username:12}  {due_type:8}  PHP {amount:>8}  '
                f'due {due_date}{pay_label}'
            )

        self.stdout.write('  ' + '-' * 60)
        self.stdout.write(self.style.SUCCESS(
            f'  Done. {dues_created} due(s) created, '
            f'{payments_created} payment(s) created, '
            f'{skipped} skipped.'
        ))
        self.stdout.write('')
        self.stdout.write('  PAYMENT STATUS SUMMARY:')
        self.stdout.write('  ' + '-' * 60)
        self.stdout.write('  homeowner1  3 dues paid/verified, 1 pending, 1 rejected, 2 unpaid')
        self.stdout.write('  homeowner2  2 dues paid/verified, 1 pending, 1 overdue unpaid')
        self.stdout.write('  tenant1     1 due paid/verified, 1 pending, 1 overdue unpaid')
        self.stdout.write('  tenant2     1 rejected, 1 pending, 1 upcoming unpaid')
        self.stdout.write('  ' + '-' * 60)
        self.stdout.write('')
