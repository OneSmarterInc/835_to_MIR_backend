import json
from unittest.mock import patch

from django.core.mail import EmailMultiAlternatives
from django.test import RequestFactory, TestCase, override_settings

from accounts.models import Client, User
from accounts.email_backend import SubscriptionEmailBackend, filter_subscribed_recipients
from accounts.views import api_admin_update_user as legacy_update, api_admin_reset_password
from admin_panel.views import api_admin_update_user, api_admin_access_info
from admin_panel.email_service import get_client_users, send_client_email


@override_settings(MFA_ENFORCEMENT_ENABLED=False)
class EmailSubscriptionTests(TestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.tenant = Client.objects.create(name="Example A", client_code="EMAIL-A", email="a@example.test")
        self.other = Client.objects.create(name="Example B", client_code="EMAIL-B", email="b@example.test")
        self.admin = User.objects.create_superuser(email="root@example.test", name="Root",
            mobile="+14155550101", password="Example-Long-Password-123!")
        self.user = User.objects.create_user(email="person@example.test", name="Person",
            mobile="+14155550102", password="Example-Long-Password-123!", client=self.tenant)

    def request(self, data=None, actor=None):
        request = self.factory.post("/", json.dumps(data or {}), content_type="application/json")
        request.user = actor or self.admin
        return request

    def test_all_editable_fields_and_subscription_persist_through_both_apis(self):
        for index, view in enumerate((api_admin_update_user, legacy_update)):
            response = view(self.request({"name": f"Updated {index}", "email": f"updated{index}@example.test",
                "mobile": f"+1415555020{index}", "role": "Demo", "client_id": str(self.other.pk),
                "password": "Updated-Long-Password-987!", "email_subscription": False}), self.user.pk)
            self.assertEqual(response.status_code, 200, response.content)
            self.user.refresh_from_db()
            self.assertEqual(self.user.name, f"Updated {index}")
            self.assertEqual(self.user.email, f"updated{index}@example.test")
            self.assertEqual(self.user.mobile, f"+1415555020{index}")
            self.assertEqual(self.user.client_role, "DEMO")
            self.assertEqual(self.user.client_id, self.other.pk)
            self.assertFalse(self.user.email_subscription)
            self.assertTrue(self.user.check_password("Updated-Long-Password-987!"))
            self.assertEqual(view(self.request({"email_subscription": True}), self.user.pk).status_code, 200)
            self.user.refresh_from_db()
            self.assertTrue(self.user.email_subscription)

    def test_invalid_updates_are_rejected_without_partial_save(self):
        for view in (api_admin_update_user, legacy_update):
            for changes in ({"email_subscription": "false"}, {"email_subscription": None},
                            {"name": ""}, {"email": "invalid"}, {"email": "ROOT@example.test"},
                            {"mobile": "bad"}, {"role": "Invalid"}, {"client_id": "bad"}):
                with self.subTest(view=view.__module__, changes=changes):
                    response = view(self.request({"email_subscription": False, **changes}), self.user.pk)
                    self.assertEqual(response.status_code, 400, response.content)
                    self.user.refresh_from_db()
                    self.assertTrue(self.user.email_subscription)

    def test_standard_admin_cannot_change_admin_account_or_promote_user(self):
        actor = User.objects.create_user(email="admin@example.test", name="Admin", mobile="+14155550300",
            password="Example-Long-Password-123!", is_staff=True)
        for view in (api_admin_update_user, legacy_update):
            self.assertEqual(view(self.request({"email_subscription": False}, actor), self.admin.pk).status_code, 403)
            self.assertEqual(view(self.request({"role": "Super Admin"}, actor), self.user.pk).status_code, 403)
        self.assertEqual(api_admin_reset_password(self.request(actor=actor), self.admin.pk).status_code, 403)

    def test_access_matrix_reports_subscription_and_defaults_existing_accounts_to_on(self):
        self.assertTrue(self.user.email_subscription)
        self.user.email_subscription = False
        self.user.save(update_fields=["email_subscription"])
        response = api_admin_access_info(self.request())
        rows = json.loads(response.content)["staff"]
        self.assertFalse(next(row for row in rows if row["id"] == self.user.pk)["email_subscription"])
        self.assertTrue(next(row for row in rows if row["id"] == self.admin.pk)["email_subscription"])

    def unsubscribe(self):
        self.user.email_subscription = False
        self.user.save(update_fields=["email_subscription"])

    def test_all_recipient_fields_filtered_case_insensitively_at_smtp_boundary(self):
        self.unsubscribe()
        message = EmailMultiAlternatives("Synthetic", "Body", "sender@example.test",
            ["Person <PERSON@example.test>", self.admin.email],
            cc=[self.user.email, "outside@example.test"], bcc=[self.user.email])
        with patch("django.core.mail.backends.smtp.EmailBackend.send_messages", return_value=1) as delivery:
            self.assertEqual(SubscriptionEmailBackend().send_messages([message]), 1)
            sent = delivery.call_args.args[0][0]
            self.assertEqual(sent.to, [self.admin.email])
            self.assertEqual(sent.cc, ["outside@example.test"])
            self.assertEqual(sent.bcc, [])
        self.assertEqual(filter_subscribed_recipients([self.user.email]), [])
        self.assertNotIn(self.user.email, get_client_users(self.tenant))

    def test_subscription_checked_when_queued_message_is_actually_sent(self):
        message = EmailMultiAlternatives("Synthetic", "Body", "sender@example.test", [self.user.email])
        self.unsubscribe()
        with patch("django.core.mail.backends.smtp.EmailBackend.send_messages") as delivery:
            self.assertEqual(SubscriptionEmailBackend().send_messages([message]), 0)
            delivery.assert_not_called()

    def test_explicit_and_default_recipients_cannot_bypass_unsubscribe(self):
        self.unsubscribe()
        with patch("admin_panel.email_service.get_client_email_backend") as backend:
            self.assertFalse(send_client_email(self.tenant, "Test", "<p>Body</p>", [self.user.email]))
            self.assertFalse(send_client_email(self.tenant, "Test", "<p>Body</p>"))
            self.assertFalse(send_client_email(None, "Test", "<p>Body</p>", [self.user.email]))
            backend.assert_not_called()

    def test_email_reset_off_does_not_change_password_or_send(self):
        self.unsubscribe()
        previous = self.user.password
        with patch("admin_panel.email_service.send_client_email") as send:
            response = api_admin_reset_password(self.request(), self.user.pk)
            self.assertEqual(response.status_code, 409)
            send.assert_not_called()
        self.user.refresh_from_db()
        self.assertEqual(self.user.password, previous)

    def test_reenabled_recipient_can_receive_email(self):
        self.unsubscribe()
        api_admin_update_user(self.request({"email_subscription": True}), self.user.pk)
        message = EmailMultiAlternatives("Synthetic", "Body", "sender@example.test", [self.user.email])
        with patch("django.core.mail.backends.smtp.EmailBackend.send_messages", return_value=1) as send:
            self.assertEqual(SubscriptionEmailBackend().send_messages([message]), 1)
            send.assert_called_once()

    def test_omitting_subscription_preserves_preference_and_admin_role_edits_work(self):
        self.unsubscribe()
        for view in (api_admin_update_user, legacy_update):
            for role in ("Admin", "Super Admin"):
                response = view(self.request({"name": "Updated Admin", "role": role,
                    "mobile": "+14155550102", "client_id": None}), self.user.pk)
                self.assertEqual(response.status_code, 200, response.content)
                self.user.refresh_from_db()
                self.assertFalse(self.user.email_subscription)
                self.assertTrue(self.user.is_staff)
                self.assertEqual(self.user.is_superuser, role == "Super Admin")

    def test_empty_recipient_list_does_not_fall_back_to_client_users(self):
        with patch("admin_panel.email_service.get_client_email_backend") as backend:
            self.assertFalse(send_client_email(self.tenant, "Test", "<p>Body</p>", []))
            backend.assert_not_called()
