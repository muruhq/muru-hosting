"""URLs for the hub's site pages."""

from django.urls import path

from hub.hosting import views

SITE = "sites/<str:owner>/<str:name>/"

urlpatterns = [
    path("", views.home, name="home"),
    path(SITE, views.site, name="site"),
    path(f"{SITE}live/", views.site_live, name="site-live"),
    path(f"{SITE}stream/", views.site_stream, name="site-stream"),
    path(f"{SITE}deploy/", views.deploy, name="site-deploy"),
    path(f"{SITE}policy/", views.policy, name="site-policy"),
    path(f"{SITE}deploys/<int:deploy>/approve/", views.approve, name="site-approve"),
    path(f"{SITE}deploys/<int:deploy>/decline/", views.decline, name="site-decline"),
    path(f"{SITE}roll-back/", views.roll_back, name="site-roll-back"),
    path(f"{SITE}restart/", views.restart, name="site-restart"),
    path(f"{SITE}restart/cancel/", views.cancel_restart, name="site-cancel-restart"),
    path(f"{SITE}maintenance/", views.maintenance, name="site-maintenance"),
    path(f"{SITE}prune/", views.prune, name="site-prune"),
    path(f"{SITE}releases/<str:release>/promote/", views.promote, name="site-promote"),
    path(f"{SITE}releases/<str:release>/canary/", views.canary, name="site-canary"),
    path(f"{SITE}rollout/<str:action>/", views.rollout, name="site-rollout"),
    path(f"{SITE}commands/<str:command>/", views.command, name="site-command"),
    path(f"{SITE}runs/<int:run>/", views.run, name="site-run"),
    path(f"{SITE}runs/<int:run>/stream/", views.run_stream, name="site-run-stream"),
    path(f"{SITE}runs/<int:run>/stop/", views.run_stop, name="site-run-stop"),
    path(f"{SITE}redeploy/", views.redeploy, name="site-redeploy"),
    path(f"{SITE}settings/", views.site_settings, name="site-settings"),
    path(f"{SITE}settings/env/", views.env_set, name="site-env-set"),
    path(f"{SITE}settings/env/<str:variable>/remove/", views.env_remove, name="site-env-remove"),
    path(f"{SITE}settings/secrets/", views.secret_set, name="site-secret-set"),
    path(
        f"{SITE}settings/secrets/<str:secret>/remove/",
        views.secret_remove,
        name="site-secret-remove",
    ),
    path(f"{SITE}tokens/", views.site_tokens, name="site-tokens"),
    path(f"{SITE}access/", views.access, name="site-access"),
    path(f"{SITE}access/set/", views.access_set, name="site-access-set"),
    path(f"{SITE}access/group/", views.access_group, name="site-access-group"),
    path(f"{SITE}access/<str:username>/remove/", views.access_remove, name="site-access-remove"),
]
