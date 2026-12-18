import json
from io import StringIO

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.test import TestCase, override_settings

from .models import Device, SiteState, SiteVersion
from .site_config import DOMAIN, defaults, snapshot


@override_settings(ALLOW_TEAM=True)
class LayoutTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser("layout")
        self.config = defaults(True)
        self.login(self.user)

    def login(self, user):
        Device.objects.create(user=user, last_step=1)
        self.client.force_login(user)
        session = self.client.session
        session["verified"] = 0
        session.save()

    def post(self, action="apply", base=0):
        return self.client.post("/site/", {"config": self.config, "base": base, "action": action},
                                content_type="application/json")

    def test_authorization(self):
        user = User.objects.create_user("reviewer")
        user.groups.add(Group.objects.create(name="审核员"))
        self.login(user)
        self.assertEqual(self.client.get("/site/").status_code, 403)
        self.assertEqual(self.post().status_code, 403)
        self.assertFalse(SiteVersion.objects.exists())

    def test_versions(self):
        self.assertContains(self.client.get("/site/"), "首页与站点导航")
        self.assertEqual(self.post("preview").status_code, 200)
        self.assertFalse(SiteVersion.objects.exists())
        initial = self.post().json()["version"]
        self.config["home"].reverse()
        self.config["nav"].reverse()
        draft = self.post("save", initial).json()["version"]
        state = SiteState.objects.get()
        self.assertEqual(state.preview_id, initial)
        self.assertEqual(state.current_id, draft)
        self.assertEqual(self.post("apply", initial).status_code, 409)
        self.assertEqual(self.post("apply", draft).status_code, 200)
        output = StringIO()
        call_command("site_snapshot", stdout=output)
        public = json.loads(output.getvalue())
        self.assertEqual(public["nav"][0]["href"], "/about/")
        self.assertEqual(public["home"][0]["kind"], "articles")
        self.assertNotIn("author", public)
        self.assertNotIn("laws", output.getvalue())
        self.assertContains(self.client.get(f"/site/?version={initial}"), "历史版本")

    def test_hidden(self):
        self.config["tools"][0]["visible"] = False
        self.config["nav"].append(dict(label="核对", href=DOMAIN+"check/", visible=True))
        self.config["home"][1]["pins"] = ["check", "record"]
        result = snapshot(self.config)
        self.assertEqual(result["topics"][0]["tools"], [])
        self.assertEqual(result["home"][1]["pins"], ["record"])
        self.assertNotIn(DOMAIN+"check/", json.dumps(result))
        self.config["tools"][1]["visible"] = False
        self.assertNotIn("/tools/", [n["href"] for n in snapshot(self.config)["nav"]])

    def test_reject_extra_and_redirects(self):
        for url in ("//example.org", "javascript:alert(1)", DOMAIN+"../", DOMAIN+"?url=x",
                    DOMAIN+"a/%2F", DOMAIN+"check/#x", DOMAIN.replace("https:", "http:")+"go",
                    "https://tools.oversea-observe.online.example.org/go"):
            self.config["tools"][0]["url"] = url
            self.assertEqual(self.post().status_code, 400)
        self.config = defaults(True)
        self.config["topics"][0]["note"] = "internal"
        self.assertEqual(self.post().status_code, 400)
        self.assertFalse(SiteVersion.objects.exists())

    def test_counts_duplicates_and_ids(self):
        for field, invalid in [("limit", True), ("limit", 0), ("limit", 101),
                               ("pins", ["../x"]), ("pins", ["a", "a"])]:
            self.config = defaults(True)
            self.config["home"][0][field] = invalid
            self.assertEqual(self.post().status_code, 400)
        self.config = defaults(True)
        self.config["topics"][0]["id"] = "files"
        self.assertEqual(self.post().status_code, 400)
