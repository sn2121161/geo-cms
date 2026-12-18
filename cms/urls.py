from django.urls import include, path
from wagtail.admin import urls as admin_urls

from . import views

urlpatterns = [
    path("", views.home),
    path("login/", views.signin),
    path("verify/", views.verify),
    path("logout/", views.signout),
    path("review/<slug:category>/", views.review),
    path("audit/", views.audit),
    path("admin/login/", views.signin),
    path("admin/", include(admin_urls)),
]
