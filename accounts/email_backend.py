"""Suppress opted-out account addresses at the final SMTP delivery boundary."""
from email.utils import parseaddr
from collections.abc import Iterable

from django.core.mail.backends.smtp import EmailBackend as SMTPBackend
from django.db.models.functions import Lower


def filter_subscribed_recipients(recipients: Iterable[str] | None) -> list[str]:
    from .models import User

    recipients = list(recipients or [])
    addresses = {parseaddr(value)[1].strip().lower() for value in recipients}
    if not addresses:
        return []
    blocked = set(
        User.objects.filter(email_subscription=False)
        .annotate(normalized_email=Lower("email"))
        .filter(normalized_email__in=addresses)
        .values_list("normalized_email", flat=True)
    )
    return [
        value for value in recipients
        if parseaddr(value)[1].strip().lower() not in blocked
    ]


class SubscriptionEmailBackend(SMTPBackend):
    def send_messages(self, email_messages) -> int:
        pending = []
        for message in email_messages or []:
            # Check at send time, including explicit recipients and copied addresses.
            recipients = message.to + message.cc + message.bcc
            allowed = set(filter_subscribed_recipients(recipients))
            message.to = [address for address in message.to if address in allowed]
            message.cc = [address for address in message.cc if address in allowed]
            message.bcc = [address for address in message.bcc if address in allowed]
            if message.recipients():
                pending.append(message)
        if not pending:
            return 0
        return super().send_messages(pending)
