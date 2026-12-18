import secrets
from datetime import timedelta

import pyotp
from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from .models import Device, Event, Grant


@override_settings(ALLOW_TEAM=True, SECURE_SSL_REDIRECT=False,
                   PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class SecurityTests(TestCase):
    def setUp(self):
        self.password = secrets.token_urlsafe()
        self.owner = User.objects.create_superuser("owner", password=self.password)
        self.reviewer = User.objects.create_user("reviewer", password=self.password)
        self.reviewer.groups.add(Group.objects.create(name="审核员"))
        Grant.objects.create(user=self.reviewer, category="cases")

    def start(self, user):
        response = self.client.post("/login/", {"username": user.username, "password": self.password})
        self.assertRedirects(response, "/verify/", fetch_redirect_response=False)
        return self.client.session

    def enroll(self, user):
        session = self.start(user)
        self.assertContains(self.client.get("/verify/"), "data:image/png")
        self.assertEqual(self.client.get("/admin/").status_code, 302)
        otp = pyotp.TOTP(settings.CIPHER.decrypt(session["seed"].encode()).decode())
        self.assertRedirects(self.client.post("/verify/", {"code": otp.now()}), "/")
        return otp

    def test_owner(self):
        otp = self.enroll(self.owner)
        self.assertEqual(self.client.get("/admin/").status_code, 200)
        self.assertContains(self.client.get("/audit/"), "绑定并登录")
        self.client.post("/logout/")
        self.start(self.owner)
        self.assertNotContains(self.client.get("/verify/"), "data:image/png")
        step = Device.objects.get(user=self.owner).last_step
        for code in ["abc", otp.generate_otp(step), otp.generate_otp(step-2)]:
            self.assertContains(self.client.post("/verify/", {"code": code}), "动态码无效")
            self.assertEqual(self.client.get("/").status_code, 302)
        Device.objects.update(last_step=step-1)
        self.assertRedirects(self.client.post("/verify/", {"code": otp.now()}), "/")

    def test_scopes(self):
        self.enroll(self.reviewer)
        self.assertContains(self.client.post("/review/cases/"), "模拟审核通过")
        for url in ["/review/guides/", "/admin/", "/admin/users/", "/audit/"]:
            self.assertEqual(self.client.post(url).status_code, 403)
        self.assertEqual(self.client.post("/api/v1/backups/").status_code, 404)
        Grant.objects.all().delete()
        self.assertEqual(self.client.post("/review/cases/").status_code, 403)

    def test_recovery(self):
        self.enroll(self.owner)
        call_command("reset_device", "owner")
        self.assertEqual(self.client.get("/").status_code, 302)
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.has_usable_password())
        self.owner.set_password(self.password)
        self.owner.save()
        self.enroll(self.owner)

    @override_settings(ALLOW_TEAM=False)
    def test_dev_lock(self):
        self.assertContains(self.client.post("/admin/login/", {
            "username": "reviewer", "password": self.password}), "访问权限有误")
        self.assertNotIn("pending", self.client.session)

    def test_limits_and_csrf(self):
        self.assertEqual(Client(enforce_csrf_checks=True).post("/login/").status_code, 403)
        self.start(self.owner)
        for _ in range(8):
            self.client.post("/verify/", {"code": "x"})
        self.assertEqual(self.client.post("/verify/").status_code, 429)

    def test_expired_challenge(self):
        session = self.start(self.owner)
        session["expires"] = 1
        session.save()
        self.assertRedirects(self.client.get("/verify/"), "/login/")

    def test_retention(self):
        Event.objects.create(action="old")
        Event.objects.update(created=timezone.now()-timedelta(days=31))
        Event.objects.create(action="current")
        call_command("prune_security")
        self.assertEqual(Event.objects.get().action, "current")
