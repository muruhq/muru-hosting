"""URLs for the hub's API, beneath `/api/v1/`."""

from django.urls import path

from hub.api import views

SITE = "sites/<str:owner>/<str:name>"

urlpatterns = [
    path("", views.describe, name="api"),
    path("device", views.device, name="api-device"),
    path("device/token", views.device_token, name="api-device-token"),
    path("whoami", views.whoami, name="api-whoami"),
    path("sites", views.sites, name="api-sites"),
    path(SITE, views.site, name="api-site"),
    path(f"{SITE}/deploys", views.deploys, name="api-deploys"),
    path(f"{SITE}/deploys/<int:deploy>", views.deploy, name="api-deploy"),
    path(f"{SITE}/deploys/<int:deploy>/log", views.deploy_log, name="api-deploy-log"),
    path(f"{SITE}/deploys/<int:deploy>/stream", views.deploy_stream, name="api-deploy-stream"),
    path(f"{SITE}/deploys/<int:deploy>/approve", views.deploy_approve, name="api-deploy-approve"),
    path(f"{SITE}/deploys/<int:deploy>/decline", views.deploy_decline, name="api-deploy-decline"),
    path(f"{SITE}/policy", views.policy, name="api-policy"),
    path(f"{SITE}/redeploy", views.redeploy, name="api-redeploy"),
    path(f"{SITE}/settings", views.site_settings, name="api-settings"),
    path(f"{SITE}/env", views.env, name="api-env"),
    path(f"{SITE}/secrets/<str:secret>", views.secret, name="api-secret"),
    path(f"{SITE}/secrets/<str:secret>/remove", views.secret_remove, name="api-secret-remove"),
    path(f"{SITE}/releases", views.releases, name="api-releases"),
    path(f"{SITE}/releases/<str:release>/promote", views.promote, name="api-promote"),
    path(f"{SITE}/preview", views.preview, name="api-preview"),
    path(f"{SITE}/rollback", views.rollback, name="api-rollback"),
    path(f"{SITE}/rollout", views.rollout, name="api-rollout"),
    path(f"{SITE}/rollout/<str:action>", views.rollout_control, name="api-rollout-control"),
    path(f"{SITE}/restart", views.restart, name="api-restart"),
    path(f"{SITE}/restart/cancel", views.restart_cancel, name="api-restart-cancel"),
    path(f"{SITE}/maintenance", views.maintenance, name="api-maintenance"),
    path(f"{SITE}/releases/prune", views.releases_prune, name="api-releases-prune"),
    path(f"{SITE}/commands", views.commands, name="api-commands"),
    path(f"{SITE}/commands/<str:command>/runs", views.command_runs, name="api-command-runs"),
    path(f"{SITE}/runs", views.runs, name="api-runs"),
    path(f"{SITE}/runs/<int:run>", views.run, name="api-run"),
    path(f"{SITE}/runs/<int:run>/stop", views.run_stop, name="api-run-stop"),
    path(f"{SITE}/runs/<int:run>/stream", views.run_stream, name="api-run-stream"),
    path(f"{SITE}/logs", views.logs, name="api-logs"),
    path(f"{SITE}/logs/stream", views.logs_stream, name="api-logs-stream"),
    path(f"{SITE}/events", views.events, name="api-events"),
    path(f"{SITE}/events/stream", views.events_stream, name="api-events-stream"),
]
