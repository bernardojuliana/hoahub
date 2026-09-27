from django.core.management.base import BaseCommand

from community.services import notify_asset_return_due


class Command(BaseCommand):
    help = "Send notifications for asset returns that are due or overdue."

    def handle(self, *args, **options):
        notify_asset_return_due()

        self.stdout.write(
            self.style.SUCCESS(
                "Asset return due notifications checked."
            )
        )