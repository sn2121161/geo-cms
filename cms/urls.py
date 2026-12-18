from django.urls import include, path
from wagtail.admin import urls as admin_urls

from .machines import machine
from .center import center
from .operations import dashboard, inbox
from . import editor, views, site_config, laws

urlpatterns = [
    path("", editor.desk),
    path("ai/", center),
    path("operations/", dashboard),
    path("inbox/", inbox),
    path("ai/<int:pk>/", center),
    *[path("api/v1/" + route, machine, {"action": route.split("/")[-1]}) for route in (
        "pair", "status", "offline", "jobs/claim", "jobs/<int:pk>/heartbeat", "jobs/<int:pk>/result",
        "backups", "backups/ready", "backups/estimate", "backups/<int:pk>/stream", "backups/<int:pk>/finish",
    )],
    path("laws/", laws.index),
    path("laws/<int:pk>/", laws.detail, name="law"),
    path("laws/<int:pk>/action/", laws.action),
    path("laws/<int:pk>/check/", laws.check),
    path("api/v1/laws/<int:pk>/check", laws.check),
    path("laws/evidence/<int:pk>/", laws.download),
    path("site/", site_config.site),
    path("calendar/", editor.calendar),
    path("topic/<int:pk>/", editor.follow_up),
    path("new/", editor.edit),
    path("article/<int:pk>/", editor.edit, name="edit"),
    path("article/<int:pk>/decision/", editor.decision),
    path("schedule/", editor.schedule),
    path("batch/<int:pk>/", editor.update),
    path("format/", editor.formatted),
    path("upload/", editor.upload),
    path("images/<str:name>", editor.image),
    path("login/", views.signin),
    path("verify/", views.verify),
    path("logout/", views.signout),
    path("review/<slug:category>/", views.review),
    path("audit/", views.audit),
    path("admin/login/", views.signin),
    path("admin/", include(admin_urls)),
]
