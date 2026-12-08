"""Signing in with the hub's own accounts, and what a hub set to GitHub says."""

import importlib
from collections.abc import Iterator

import pytest
from django.test import Client
from django.urls import clear_url_caches
from pytest_django.fixtures import Settings

import hub.urls
from hub.accounts.models import User


@pytest.mark.django_db
def test_a_page_sends_someone_not_signed_in_to_the_sign_in_page(client: Client) -> None:
    response = client.get("/")

    assert response.status_code == 302
    assert response["Location"] == "/sign-in/?next=/"


def test_a_local_account_signs_in_and_out(client: Client, member: User) -> None:
    response = client.post(
        "/sign-in/", {"username": "alice", "password": "correct horse", "next": "/"}
    )

    assert response.status_code == 302
    assert response["Location"] == "/"
    assert client.get("/").status_code == 200

    client.post("/sign-out/")

    assert client.get("/").status_code == 302


def test_a_wrong_password_is_refused(client: Client, member: User) -> None:
    response = client.post("/sign-in/", {"username": "alice", "password": "wrong"})

    assert response.status_code == 200
    assert "do not match an account" in response.text


def test_no_page_remarks_on_the_hub_having_accounts_of_its_own(
    client: Client, member: User
) -> None:
    assert "local accounts" not in client.get("/sign-in/").text

    client.force_login(member)

    assert "local accounts" not in client.get("/").text


def test_an_account_that_is_disabled_cannot_sign_in(client: Client, member: User) -> None:
    member.is_active = False
    member.save()

    response = client.post("/sign-in/", {"username": "alice", "password": "correct horse"})

    assert "do not match an account" in response.text


@pytest.mark.django_db
def test_the_admin_site_is_there_when_the_hub_is_set_to_have_it(client: Client) -> None:
    assert client.get("/admin/login/").status_code == 200


@pytest.fixture
def no_admin_site(settings: Settings) -> Iterator[None]:
    """Turn the Django admin site off, with the hub's URLs made again to match."""

    settings.HUB_ADMIN_SITE = False
    importlib.reload(hub.urls)
    clear_url_caches()

    yield None

    settings.HUB_ADMIN_SITE = True
    importlib.reload(hub.urls)
    clear_url_caches()


def test_the_admin_site_is_a_setting_apart_from_sign_in(
    client: Client, admin: User, no_admin_site: None
) -> None:
    assert client.get("/admin/login/").status_code == 404

    client.force_login(admin)

    assert "Admin site" not in client.get("/").text


@pytest.fixture
def development_run(settings: Settings) -> Iterator[None]:
    """Turn Django's debug mode on, with the hub's URLs made again to match."""

    settings.DEBUG = True
    importlib.reload(hub.urls)
    clear_url_caches()

    yield None

    settings.DEBUG = False
    importlib.reload(hub.urls)
    clear_url_caches()


def test_a_development_run_serves_the_stylesheet_to_someone_not_signed_in(
    client: Client, development_run: None
) -> None:
    response = client.get("/static/hub/hub.css")

    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/css")


def test_a_development_run_has_the_browser_check_a_static_file_on_each_use(
    client: Client, development_run: None
) -> None:
    # A page's script is not one the browser kept from before the page changed.

    response = client.get("/static/hub/site.js")

    assert response["Cache-Control"] == "no-cache"

    again = client.get(
        "/static/hub/site.js", headers={"If-Modified-Since": response["Last-Modified"]}
    )

    assert again.status_code == 304
    assert again["Cache-Control"] == "no-cache"


@pytest.fixture
def github_sign_in(settings: Settings) -> Iterator[None]:
    """Set the hub to sign people in with GitHub, which it cannot do."""

    settings.HUB_SIGN_IN = "github"

    yield None

    settings.HUB_SIGN_IN = "local"


@pytest.mark.django_db
def test_github_sign_in_says_nobody_can_sign_in(client: Client, github_sign_in: None) -> None:
    response = client.get("/sign-in/")

    assert response.status_code == 503
    assert "nobody can sign in" in response.text


def test_github_sign_in_takes_no_password(
    client: Client, member: User, github_sign_in: None
) -> None:
    response = client.post("/sign-in/", {"username": "alice", "password": "correct horse"})

    assert response.status_code == 503
    assert client.get("/").status_code == 302
