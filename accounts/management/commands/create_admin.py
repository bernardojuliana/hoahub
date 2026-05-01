from django.core.management.base import BaseCommand, CommandError
from django.contrib.auth import get_user_model

User = get_user_model()


class Command(BaseCommand):
    help = 'Create an HOA Admin account (sets role=ADMIN, is_staff, is_superuser, is_approved).'

    def add_arguments(self, parser):
        parser.add_argument('--username', help='Admin username')
        parser.add_argument('--email',    help='Admin email address')
        parser.add_argument('--password', help='Admin password (prompted if omitted)')

    def handle(self, *args, **options):
        username = options['username'] or input('Username: ').strip()
        email    = options['email']    or input('Email: ').strip()
        password = options['password']

        if not username:
            raise CommandError('Username is required.')

        if User.objects.filter(username=username).exists():
            raise CommandError(f'A user with username "{username}" already exists.')

        if not password:
            import getpass
            password  = getpass.getpass('Password: ')
            password2 = getpass.getpass('Password (again): ')
            if password != password2:
                raise CommandError('Passwords do not match.')

        user = User.objects.create_user(
            username=username,
            email=email,
            password=password,
        )
        user.role          = 'ADMIN'
        user.is_staff      = True
        user.is_superuser  = True
        user.is_approved   = True
        user.email_verified = True
        user.save()

        self.stdout.write(self.style.SUCCESS(
            f'Admin account "{username}" created successfully.'
        ))
