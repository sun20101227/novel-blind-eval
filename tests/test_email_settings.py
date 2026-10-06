"""Mail policy, template rendering and Drive persistence; no real emails."""
import re
import unittest
from unittest.mock import patch

import test_auth as account_fixture
import test_cloud as cloud_fixture
from novel_blind_eval import auth, cloud, config, db, integrations, mail_templates


class EmailSettingsTest(unittest.TestCase):
    def setUp(self):
        policy = patch.object(config, "EMAIL_VERIFICATION_REQUIRED", True)
        policy.start(); self.addCleanup(policy.stop)
        self.send_mail = auth.send_mail
        self.fixture = account_fixture.AccountTest()
        self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        self.admin = self.fixture.client
        self.admin.login()
        self.reader = account_fixture.Client(self.fixture.base)

    def save(self, **values):
        result = self.admin.call("PUT", "/api/admin/settings", values)
        self.assertEqual(result[0], 200, result)

    def register(self):
        return self.reader.call("POST", "/api/auth/register", dict(username="mail-reader", email="reader@example.test", password="test-password"))

    def test_opt_out_skips_mail_but_does_not_claim_verified_email(self):
        self.save(EMAIL_VERIFICATION_REQUIRED="0", SMTP_HOST="", SMTP_FROM="")
        status, result = self.register()
        self.assertEqual(status, 200, result)
        self.assertFalse(result["verification_required"])
        self.assertEqual(self.fixture.mail, [])
        self.assertFalse(self.reader.call("GET", "/api/config")[1]["email_verification_required"])
        status, login = self.reader.login("mail-reader", "test-password")
        self.assertEqual(status, 200, login)
        self.assertFalse(login["user"]["verified"])
        self.assertEqual(self.reader.call("GET", "/api/me")[0], 200)
        with db.connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM email_codes").fetchone()[0], 0)

    def test_reenable_requires_real_verification_for_existing_sessions(self):
        self.save(EMAIL_VERIFICATION_REQUIRED="0")
        self.register(); self.reader.login("mail-reader", "test-password")
        self.save(EMAIL_VERIFICATION_REQUIRED="1")
        self.assertEqual(self.reader.call("GET", "/api/me")[0], 401)
        self.assertEqual(self.reader.login("mail-reader", "test-password")[0], 403)
        self.assertEqual(self.reader.call("POST", "/api/auth/resend", {"email":"reader@example.test"})[0], 200)
        code = re.search(r"\d{6}", self.fixture.mail[-1][1])[0]
        self.assertEqual(self.reader.call("POST", "/api/auth/verify", {"email":"reader@example.test", "code":code})[0], 200)
        self.assertEqual(self.reader.login("mail-reader", "test-password")[0], 200)

    def test_unverified_mail_cannot_reset_password_and_binding_confirms_it(self):
        self.save(EMAIL_VERIFICATION_REQUIRED="0")
        self.register(); self.reader.login("mail-reader", "test-password")
        self.reader.call("POST", "/api/auth/forgot", {"email":"reader@example.test"})
        self.assertEqual(self.fixture.mail, [])
        body = dict(email="reader@example.test", current="test-password")
        self.assertEqual(self.reader.call("POST", "/api/auth/email-start", body)[0], 200)
        code = re.search(r"\d{6}", self.fixture.mail[-1][1])[0]
        self.assertEqual(self.reader.call("POST", "/api/auth/email-confirm", {**body,"code":code})[0], 200)
        self.assertTrue(self.reader.call("GET", "/api/auth/me")[1]["user"]["verified"])
        self.assertEqual(self.reader.call("POST", "/api/auth/forgot", {"email":body["email"]})[0], 200)
        self.assertIn("找回密码", self.fixture.mail[-1][1])

    def test_templates_preview_is_read_only_and_settings_are_admin_only(self):
        change = dict(EMAIL_TEMPLATE_FORMAT="html", EMAIL_TEMPLATE_SUBJECT="{purpose} / {site_name}",
                      EMAIL_TEMPLATE_BODY='<h1>{username}</h1>\n<p>验证码 {code}，{minutes} 分钟</p>')
        self.assertEqual(self.reader.call("PUT", "/api/admin/settings", change)[0], 401)
        self.assertEqual(self.reader.call("POST", "/api/admin/settings/mail-preview", change)[0], 401)
        before = self.admin.call("GET", "/api/admin/settings")[1]
        status, preview = self.admin.call("POST", "/api/admin/settings/mail-preview", change)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["format"], "html")
        self.assertIn("123456", preview["body"])
        self.assertEqual(self.admin.call("GET", "/api/admin/settings")[1], before)
        self.assertEqual(self.fixture.mail, [])
        self.save(**change)
        self.assertEqual(self.register()[0], 200)
        self.assertIn("<h1>mail-reader</h1>", self.fixture.mail[-1][1])

    def test_invalid_template_never_persists(self):
        for change in (dict(EMAIL_VERIFICATION_REQUIRED="yes"), dict(EMAIL_TEMPLATE_SUBJECT="Hi\nBcc: somebody"),
                       dict(EMAIL_TEMPLATE_BODY="No code"), dict(EMAIL_TEMPLATE_BODY="{code} {unknown}"),
                       dict(EMAIL_TEMPLATE_FORMAT="javascript"), dict(EMAIL_TEMPLATE_BODY="{code}" + "x" * 20000)):
            with self.subTest(change=list(change)):
                before = self.admin.call("GET", "/api/admin/settings")[1]
                self.assertEqual(self.admin.call("PUT", "/api/admin/settings", change)[0], 400)
                self.assertEqual(self.admin.call("GET", "/api/admin/settings")[1], before)

    def test_html_variables_are_escaped_and_plaintext_alternative_contains_code(self):
        values = dict(integrations.DEFAULTS, SMTP_HOST="fake", SMTP_FROM="sender@example.test", EMAIL_TEMPLATE_FORMAT="html",
                      SITE_NAME="<Example>", EMAIL_TEMPLATE_BODY='<p>{site_name}</p><p>{username}</p><b>{code}</b>')
        subject, body = mail_templates.render(values, '<img src=x> {code}', "654321", "注册验证")
        self.assertIn("&lt;Example&gt;", body)
        self.assertIn("&lt;img src=x&gt; {code}", body)
        # Account fixture mocks send_mail; exercise the real function through the saved original.
        with patch("smtplib.SMTP") as smtp:
            self.send_mail(values, "reader@example.test", subject, body)
            message = smtp.return_value.send_message.call_args.args[0]
            self.assertEqual(message.get_content_type(), "multipart/alternative")
            self.assertIn("654321", message.get_body(preferencelist=("plain",)).get_content())
            self.assertIn("&lt;img", message.get_body(preferencelist=("html",)).get_content())


class CloudMailSettingsTest(unittest.TestCase):
    def test_policy_and_multiline_template_survive_drive_reconnect(self):
        fixture = cloud_fixture.CloudTest()
        fixture.setUp(); self.addCleanup(fixture.tearDown)
        policy = patch.object(config, "EMAIL_VERIFICATION_REQUIRED", True)
        policy.start(); self.addCleanup(policy.stop)
        fixture.attach()
        with db.connect() as c:
            integrations.save(c, dict(EMAIL_VERIFICATION_REQUIRED="0", EMAIL_TEMPLATE_BODY="第一行\n验证码：{code}"))
        fixture.store.attach(cloud_fixture.FakeDrive(fixture.remote))
        with db.connect() as c:
            values = integrations.settings(c)
            self.assertEqual(values["EMAIL_TEMPLATE_BODY"], "第一行\n验证码：{code}")
            self.assertFalse(auth.verification_required(c))
        self.assertFalse(config.EMAIL_VERIFICATION_REQUIRED)
        self.assertFalse(config.DATA_DIR.exists())
