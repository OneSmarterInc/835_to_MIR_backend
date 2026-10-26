# Account email subscription

Access Matrix → Edit Account can save name, email, mobile, role, client, a manual
password reset, and Emails subscription. Existing administrative role restrictions
remain enforced. The table displays the saved subscription as Active or Inactive.

`User.email_subscription` defaults to true for existing and new accounts. Apply
accounts migration `0027_user_email_subscription` before restarting the web and
batch-worker services. Deploy the matching frontend after the backend migration.

When false, all application email to the account's current email address is
suppressed, including notifications, explicit recipients, copied recipients, and
password emails. Matching ignores case and recognizes display-name addresses.
Filtering happens both in the shared email helper and immediately before SMTP
delivery. Unregistered contact addresses are unaffected. Mail already handed to
an SMTP server cannot be recalled.

Generate & Email Temporary Password is rejected before changing the password
when subscription is inactive. Administrators can still set a password manually.
The UI requires account edits to be saved before using the emailed-password
action. Re-enabling subscription allows future email; it does not replay skipped
messages. No email is sent merely by toggling the preference.

Verification uses synthetic data and mocked SMTP: account updates through both
administrative endpoints, authorization, validation, persisted preference,
recipient filtering, send-time suppression and password-reset protection.
Frontend test: `npm run test:email-subscription`; backend tests:
`accounts.test_email_subscription` through the isolated regression runner.
