"""URLs for signing in and out, a person's account, and the pages for admins and leads."""

from django.contrib.auth import views as auth_views
from django.urls import path

from hub.accounts import views

ACCOUNT = "accounts/<str:username>/"
GROUP = "groups/<str:name>/"

urlpatterns = [
    path("sign-in/", views.SignInView.as_view(), name="sign-in"),
    path("sign-out/", auth_views.LogoutView.as_view(), name="sign-out"),
    path("account/", views.account, name="account"),
    path("account/password/", views.PasswordView.as_view(), name="account-password"),
    path("account/tokens/", views.account_token, name="account-token"),
    path("device/", views.device, name="device"),
    path("tokens/<int:token>/revoke/", views.token_revoke, name="token-revoke"),
    path("accounts/", views.accounts, name="accounts"),
    path(ACCOUNT, views.account_admin, name="account-admin"),
    path(f"{ACCOUNT}active/", views.account_active, name="account-active"),
    path(f"{ACCOUNT}platform-admin/", views.account_platform_admin, name="account-platform-admin"),
    path(f"{ACCOUNT}password/", views.account_password, name="account-reset-password"),
    path(f"{ACCOUNT}entitlements/", views.account_entitlements, name="account-entitlements"),
    path("groups/", views.groups, name="groups"),
    path(GROUP, views.group, name="group"),
    path(f"{GROUP}members/", views.group_member, name="group-member"),
    path(
        f"{GROUP}members/<str:username>/remove/",
        views.group_member_remove,
        name="group-member-remove",
    ),
    path(f"{GROUP}entitlements/", views.group_entitlements, name="group-entitlements"),
    path(f"{GROUP}remove/", views.group_remove, name="group-remove"),
    path("audit/", views.audit_log, name="audit"),
]
