"""URLs for the hub's API, beneath `/api/v1/`."""

from django.urls import path

from hub.api import views

SITE = "sites/<str:owner>/<str:name>"

urlpatterns = [
    path("", views.describe, name="api"),
    path("whoami", views.whoami, name="api-whoami"),
    path("sites", views.sites, name="api-sites"),
    path(SITE, views.site, name="api-site"),
    path(f"{SITE}/deploys", views.deploys, name="api-deploys"),
    path(f"{SITE}/deploys/<int:deploy>", views.deploy, name="api-deploy"),
    path(f"{SITE}/deploys/<int:deploy>/stream", views.deploy_stream, name="api-deploy-stream"),
]
