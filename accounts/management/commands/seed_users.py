"""
FILE: accounts/management/commands/seed_users.py
WHAT IT IS: Django management command — python manage.py seed_users
WHAT IT DOES: Creates ready-to-use test accounts for all three roles so you
              can log in and test every part of the HOA Hub without registering
              through the UI and waiting for admin approval.

USAGE:
  python manage.py seed_users            # create all test users
  python manage.py seed_users --reset    # delete existing test accounts first, then recreate
"""

from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model

User = get_user_model()

# ── Test accounts ──────────────────────────────────────────────────────────────
# Each dict maps directly to CustomUser fields.
# All accounts are pre-approved so you can log in immediately.

TEST_USERS = [
    {
        'username':       'admin',
        'password':       'admin123',
        'first_name':     'HOA',
        'last_name':      'Admin',
        'email':          'admin@hoahub.test',
        'role':           'ADMIN',
        'address':        'HOA Office, Main Gate',
        'contact_number': '09171000001',
        'is_approved':    True,
        'is_staff':       True,
        'is_superuser':   True,
    },
    {
        'username':       'homeowner1',
        'password':       'homeowner123',
        'first_name':     'Juan',
        'last_name':      'Dela Cruz',
        'email':          'juan@hoahub.test',
        'role':           'HOMEOWNER',
        'address':        'Blk 2 Lot 8, Sampaguita St., Villa Verde',
        'contact_number': '09181000002',
        'is_approved':    True,
    },
    {
        'username':       'homeowner2',
        'password':       'homeowner123',
        'first_name':     'Maria',
        'last_name':      'Santos',
        'email':          'maria@hoahub.test',
        'role':           'HOMEOWNER',
        'address':        'Blk 5 Lot 3, Orchid St., Villa Verde',
        'contact_number': '09191000003',
        'is_approved':    True,
    },
    {
        'username':       'tenant1',
        'password':       'tenant123',
        'first_name':     'Carlo',
        'last_name':      'Reyes',
        'email':          'carlo@hoahub.test',
        'role':           'TENANT',
        'address':        'Blk 7 Lot 12, Rosal St., Villa Verde',
        'contact_number': '09551000004',
        'is_approved':    True,
    },
    {
        'username':       'tenant2',
        'password':       'tenant123',
        'first_name':     'Ana',
        'last_name':      'Flores',
        'email':          'ana@hoahub.test',
        'role':           'TENANT',
        'address':        'Blk 1 Lot 6, Ilang-Ilang St., Villa Verde',
        'contact_number': '09651000005',
        'is_approved':    True,
    },
    {
        'username':       'pending1',
        'password':       'pending123',
        'first_name':     'Pedro',
        'last_name':      'Garcia',
        'email':          'pedro@hoahub.test',
        'role':           'HOMEOWNER',
        'address':        'Blk 9 Lot 1, Dahlia St., Villa Verde',
        'contact_number': '09751000006',
        'is_approved':    False,   # ← still waiting for admin approval
    },
]


class Command(BaseCommand):
    help = 'Seed the database with test accounts for all HOA Hub roles.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--reset',
            action='store_true',
            help='Delete existing test accounts before recreating them.',
        )

    def handle(self, *args, **options):
        if options['reset']:
            usernames = [u['username'] for u in TEST_USERS]
            deleted, _ = User.objects.filter(username__in=usernames).delete()
            self.stdout.write(self.style.WARNING(f'  Deleted {deleted} existing test account(s).'))

        self.stdout.write('')
        self.stdout.write(self.style.HTTP_INFO('  HOA Hub — Test Account Seeder'))
        self.stdout.write('  ' + '-' * 52)

        created_count = 0
        skipped_count = 0

        for data in TEST_USERS:
            username = data['username']
            password = data.pop('password')

            user, created = User.objects.get_or_create(
                username=username,
                defaults=data,
            )

            if created:
                user.set_password(password)
                user.save()
                status = self.style.SUCCESS('  CREATED ')
                created_count += 1
            else:
                status = self.style.WARNING('  EXISTS  ')
                skipped_count += 1
                # Re-add password to data dict for display (was popped)

            role_label = user.role.capitalize()
            approved   = 'approved' if user.is_approved else 'PENDING approval'
            self.stdout.write(
                f'{status} [{role_label:9}]  {username:12}  /  {password}  ({approved})'
            )

            # Restore for next potential --reset run in same session
            data['password'] = password

        self.stdout.write('  ' + '-' * 52)
        self.stdout.write(
            self.style.SUCCESS(f'  Done. {created_count} created, {skipped_count} already existed.')
        )
        self.stdout.write('')
        self.stdout.write('  LOGIN CREDENTIALS:')
        self.stdout.write('  ' + '-' * 52)
        self.stdout.write('  Username     | Password     | Role')
        self.stdout.write('  ' + '-' * 52)
        self.stdout.write('  admin        | admin123     | Admin (staff)')
        self.stdout.write('  homeowner1   | homeowner123 | Homeowner')
        self.stdout.write('  homeowner2   | homeowner123 | Homeowner')
        self.stdout.write('  tenant1      | tenant123    | Tenant')
        self.stdout.write('  tenant2      | tenant123    | Tenant')
        self.stdout.write('  pending1     | pending123   | Homeowner (pending approval)')
        self.stdout.write('  ' + '-' * 52)
        self.stdout.write('')
