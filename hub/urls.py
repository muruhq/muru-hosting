"""The hub's URLs."""

from django.conf import settings
from django.contrib import admin
from django.contrib.auth.decorators import login_not_required
from django.contrib.staticfiles import views as staticfiles_views
from django.http import HttpRequest, HttpResponseBase
from django.urls import URLPattern, URLResolver, include, path, re_path

urlpatterns: list[URLPattern | URLResolver] = [
    path("", include("hub.accounts.urls")),
    path("", include("hub.hosting.urls")),
    path("api/v1/", include("hub.api.urls")),
]

# The Django admin site is a setting of its own (specification section 5.8).

if settings.HUB_ADMIN_SITE:
    urlpatterns.append(path("admin/", admin.site.urls))


def static_file(request: HttpRequest, path: str) -> HttpResponseBase:
    """Serve a static file in a development run, to be checked on each use.

    A static file's address does not change with its contents, and a
    browser given no word on caching keeps one for a share of its age, so
    a page could run a script older than the page was written for. The
    browser is told to ask each time, and is answered that the file has
    not changed when it has not.
    """

    response: HttpResponseBase = staticfiles_views.serve(request, path)
    response.headers["Cache-Control"] = "no-cache"

    return response


# A development run serves static files from each application, to someone
# not signed in too, since the sign-in page has a stylesheet.

if settings.DEBUG:
    urlpatterns.append(
        re_path(
            rf"^{settings.STATIC_URL.strip('/')}/(?P<path>.*)$",
            login_not_required(static_file),
        )
    )
