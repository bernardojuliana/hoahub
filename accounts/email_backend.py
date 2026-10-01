import requests

from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend


class ResendEmailBackend(BaseEmailBackend):

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        sent_count = 0

        for message in email_messages:
            if self._send(message):
                sent_count += 1

        return sent_count

    def _send(self, message):
        if not settings.RESEND_API_KEY:
            if not self.fail_silently:
                raise ValueError("RESEND_API_KEY is not configured.")
            return False

        if not message.to:
            return False

        try:
            payload = {
                "from": "HOA Hub <no-reply@delnaciavillage.com>",
                "to": message.to,
                "subject": message.subject,
                "text": message.body,
            }

            if message.alternatives:
                for content, mimetype in message.alternatives:
                    if mimetype == "text/html":
                        payload["html"] = content
                        break

            response = requests.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {settings.RESEND_API_KEY}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=15,
            )

            response.raise_for_status()
            return True

        except requests.RequestException:
            if not self.fail_silently:
                raise
            return False