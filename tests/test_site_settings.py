"""A site's own environment variables and secrets, with a stand-in for the site's helper."""

import threading
import time
from pathlib import Path
from typing import Self

import pytest
import wrapture
from django.conf import settings
from django.db import connection
from django.test import Client
from muruhosting_helper import allowlist
from muruhosting_stubs.muru.admin.v1 import admin_pb2
from wrapture import Tape

from hub.accounts.models import User
from hub.hosting import archives, services, tokens
from hub.hosting.helper import HelperClient, HelperError, site_document
from hub.hosting.models import AuditEntry, Deploy, Site
from tests.conftest import Unreachable
from tests.test_api_operations import SITE, get, post

PAGE = "/sites/alice/blog/settings/"


@pytest.fixture
def token(member: User) -> str:
    """Make a personal token for the site's owner."""

    return tokens.make_personal(member, "laptop", 30)[1]


@pytest.fixture
def settled(site: Site, helper: HelperClient) -> Site:
    """Give the site a variable of its own, a secret with a value and one without."""

    helper.app.returns(  # type: ignore[attr-defined]
        admin_pb2.App(
            name="site",
            current_release="r1",
            settings=admin_pb2.AppSettings(
                env=[admin_pb2.EnvEntry(name="DATABASE_URL", value="postgres://db/shop")]
            ),
        )
    )
    helper.secrets.returns(  # type: ignore[attr-defined]
        [
            admin_pb2.Secret(
                store="site",
                key="site.stripe_key",
                has_value=True,
                set_unix_ms=1_796_000_000_000,
                uses=[
                    admin_pb2.SecretUse(app="site", secret="stripe_key", variables=["STRIPE_KEY"])
                ],
            ),
            admin_pb2.Secret(
                store="site",
                key="site.mail_password",
                has_value=False,
                uses=[
                    admin_pb2.SecretUse(
                        app="site", secret="mail_password", variables=["MAIL_PASSWORD"]
                    )
                ],
            ),
            admin_pb2.Secret(store="site", key="site.spare", has_value=True),
        ]
    )

    return site


def test_the_sites_document_states_its_data_directory_and_its_variables() -> None:
    assert site_document("/srv/site/", {}) == '[app.site]\ndata_dir = "/srv/site/data"\n'
    assert site_document("", {"B": 'say "hi"\n', "A": "caf\u00e9 \\ \x7f"}) == (
        '[app.site]\n\n[app.site.env]\nA = "caf\u00e9 \\\\ \\u007f"\nB = "say \\"hi\\"\\n"\n'
    )


def test_a_sites_settings_are_read_by_those_who_may_change_them(
    settled: Site, member: User, viewer: User
) -> None:
    found = services.settings_of(settled, member)

    assert found.env == {"DATABASE_URL": "postgres://db/shop"}
    assert [(secret.name, secret.variables, secret.has_value) for secret in found.secrets] == [
        ("mail_password", ["MAIL_PASSWORD"], False),
        ("spare", [], True),
        ("stripe_key", ["STRIPE_KEY"], True),
    ]
    assert found.secrets[2].set_at is not None
    assert found.muru_version == "0.1.0-test"

    with pytest.raises(services.NotPermitted, match="owner and members"):
        services.settings_of(settled, viewer)


def test_setting_a_variable_states_every_variable_and_records_names_alone(
    settled: Site, helper: HelperClient, member: User, tape: Tape
) -> None:
    said = services.set_env(settled, {"MAIL_HOST": "smtp.example"}, ["DATABASE_URL"], member)

    assert said.startswith("Set MAIL_HOST, and removed DATABASE_URL. A release made from now on")
    tape.where(label="HelperClient.set_env").with_args(
        site_dir="/srv/site", env={"MAIL_HOST": "smtp.example"}
    ).assert_once()

    entry = AuditEntry.objects.get(action="env")

    assert entry.detail == "MAIL_HOST -DATABASE_URL"
    assert entry.calls == [
        {
            "call": "muru.admin.v1.Admin/ApplyConfig",
            "arguments": {"site_dir": "/srv/site", "env": {"MAIL_HOST": "***"}},
        }
    ]
    assert "smtp.example" not in f"{entry.detail}{entry.message}{entry.calls}"

    # A variable the site keeps is stated again beside the new one.

    services.set_env(settled, {"B": "2", "A": "1"}, actor=member)

    tape.where(label="HelperClient.set_env").with_args(
        env={"A": "1", "B": "2", "DATABASE_URL": "postgres://db/shop"}
    ).assert_once()


@pytest.mark.parametrize(
    ("env", "unset", "why"),
    [
        ({"1ST": "x"}, [], "not a variable's name"),
        ({"A B": "x"}, [], "not a variable's name"),
        ({"": "x"}, [], "An empty name"),
        ({"A": "x\x00"}, [], "Give A a value"),
        ({}, ["a-b"], "not a variable's name"),
        ({"DATABASE_URL": "x"}, ["DATABASE_URL"], "both set and removed"),
        ({}, ["NOWHERE"], "no variable NOWHERE"),
        ({}, [], "Name a variable"),
    ],
)
def test_a_change_of_variables_that_is_wrong_is_refused(
    settled: Site,
    helper: HelperClient,
    member: User,
    env: dict[str, str],
    unset: list[str],
    why: str,
    tape: Tape,
) -> None:
    with pytest.raises(services.ActionRefused, match=why):
        services.set_env(settled, env, unset, member)

    tape.where(label="HelperClient.set_env").assert_never()


def test_what_the_daemon_refuses_of_the_document_is_said(
    settled: Site, helper: HelperClient, member: User
) -> None:
    helper.set_env.returns(admin_pb2.ConfigReport(errors=["MURU_X is the daemon's to set"]))  # type: ignore[attr-defined]

    with pytest.raises(services.ActionRefused, match="MURU_X is the daemon's to set"):
        services.set_env(settled, {"MURU_X": "1"}, actor=member)


def test_a_secrets_value_is_set_and_never_recorded(
    settled: Site, helper: HelperClient, member: User, tape: Tape
) -> None:
    said = services.set_secret(settled, "stripe_key", "sk_live_hunter2\r\n", member)

    assert said.startswith("The secret stripe_key is set.")
    tape.where(label="HelperClient.set_secret").with_args(
        name="stripe_key", value="sk_live_hunter2"
    ).assert_once()

    entry = AuditEntry.objects.get(action="secret-set")

    assert entry.detail == "stripe_key"
    assert entry.calls == [
        {
            "call": "muru.admin.v1.Admin/SetSecret",
            "arguments": {"name": "stripe_key", "value": "***"},
        }
    ]
    assert "hunter2" not in f"{entry.detail}{entry.message}{entry.calls}"

    assert "has no value now" in services.remove_secret(settled, "stripe_key", member)
    assert AuditEntry.objects.get(action="secret-remove").calls == [
        {"call": "muru.admin.v1.Admin/RemoveSecret", "arguments": {"name": "stripe_key"}}
    ]


@pytest.mark.parametrize("name", ["", "Stripe", "stripe-key", "1st", "a.b", "../x"])
def test_a_name_no_project_gives_a_secret_is_refused(
    settled: Site, helper: HelperClient, member: User, name: str, tape: Tape
) -> None:
    with pytest.raises(services.ActionRefused, match="not a secret's name"):
        services.set_secret(settled, name, "value", member)

    with pytest.raises(services.ActionRefused, match="not a secret's name"):
        services.remove_secret(settled, name, member)

    tape.where(label="HelperClient.set_secret").assert_never()
    tape.where(label="HelperClient.remove_secret").assert_never()


def test_a_secret_needs_a_value(settled: Site, member: User) -> None:
    for value in ("", "\n", "a\x00b", "x" * (services.MAX_SECRET_VALUE + 1)):
        with pytest.raises(services.ActionRefused, match="Give the secret a value"):
            services.set_secret(settled, "stripe_key", value, member)


def test_a_viewer_changes_no_setting(settled: Site, viewer: User) -> None:
    with pytest.raises(services.NotPermitted):
        services.set_env(settled, {"A": "1"}, actor=viewer)

    with pytest.raises(services.NotPermitted):
        services.set_secret(settled, "stripe_key", "x", viewer)

    with pytest.raises(services.NotPermitted):
        services.remove_secret(settled, "stripe_key", viewer)

    with pytest.raises(services.NotPermitted):
        services.redeploy(settled, viewer)


def test_the_serving_releases_source_is_deployed_again(
    settled: Site,
    helper: HelperClient,
    member: User,
    tape: Tape,
    django_capture_on_commit_callbacks: object,
) -> None:
    hello = settled.deploys.get()
    helper.plan_deploy.returns(admin_pb2.DeployPlan(release="r2"))  # type: ignore[attr-defined]
    helper.wait_release.returns(admin_pb2.Release(id="r2", state="ready", serving=True))  # type: ignore[attr-defined]

    with django_capture_on_commit_callbacks(execute=True):  # type: ignore[operator]
        again = services.redeploy(settled, member)

    again.refresh_from_db()

    assert (again.sha256, again.env, again.description) == (
        hello.sha256,
        hello.env,
        "Release r1 again",
    )
    assert (again.state, again.release) == (Deploy.State.SERVING, "r2")

    # The source is the one the site's daemon holds for the serving release:
    # the hub's own copy went once it was sent, and nothing is sent again.

    assert not archives.path_of(Path(settings.DATA_DIR) / "archives", hello.sha256).exists()
    assert again.stored_source == hello.stored_source
    tape.where(label="HelperClient.store_source").assert_never()
    tape.where(label="HelperClient.plan_deploy").with_args(
        stored_source=hello.stored_source
    ).assert_once()
    assert AuditEntry.objects.filter(action="deploy", deploy=again).get().detail == (
        "Release r1 again"
    )

    # A release the hub did not deploy, or whose source the site no longer
    # holds, is not deployed again.

    helper.app.returns(admin_pb2.App(name="site", current_release="r9"))  # type: ignore[attr-defined]

    with pytest.raises(services.ActionRefused, match="No release the hub deployed is serving"):
        services.redeploy(settled, member)

    helper.app.returns(admin_pb2.App(name="site", current_release="r2"))  # type: ignore[attr-defined]
    helper.stored_sources.returns(admin_pb2.ListStoredSourcesResponse())  # type: ignore[attr-defined]

    with pytest.raises(services.ActionRefused, match="no longer holds the source of release r2"):
        services.redeploy(settled, member)


def test_settings_through_the_api(
    client: Client, settled: Site, helper: HelperClient, token: str, tape: Tape
) -> None:
    assert get(client, token, "/settings").json() == {
        "env": {"DATABASE_URL": "postgres://db/shop"},
        "secrets": [
            {"name": "mail_password", "variables": ["MAIL_PASSWORD"], "set": False, "set_at": None},
            {"name": "spare", "variables": [], "set": True, "set_at": None},
            {
                "name": "stripe_key",
                "variables": ["STRIPE_KEY"],
                "set": True,
                "set_at": "2026-11-30T00:53:20+00:00",
            },
        ],
        "muru": "0.1.0-test",
    }

    changed = post(client, token, "/env", {"set": {"A": "1"}, "unset": ["DATABASE_URL"]})

    assert changed.json()["message"].startswith("Set A, and removed DATABASE_URL.")
    tape.where(label="HelperClient.set_env").with_args(env={"A": "1"}).assert_once()

    for wrong in ({"set": ["A"]}, {"set": {"A": 1}}, {"unset": "A"}, {"unset": [1]}, {}):
        assert post(client, token, "/env", wrong).status_code == 400, wrong

    assert (
        post(client, token, "/secrets/stripe_key", {"value": "sk_1"})
        .json()["message"]
        .startswith("The secret stripe_key is set.")
    )
    tape.where(label="HelperClient.set_secret").with_args(value="sk_1").assert_once()
    assert post(client, token, "/secrets/stripe_key", {"value": 1}).status_code == 400
    assert post(client, token, "/secrets/stripe_key", {}).status_code == 400
    assert post(client, token, "/secrets/Stripe", {"value": "x"}).status_code == 400
    assert post(client, token, "/secrets/stripe_key/remove").status_code == 200
    tape.where(label="HelperClient.remove_secret").with_args(name="stripe_key").assert_once()


def test_a_redeploy_through_the_api_is_a_deploy_to_follow(
    client: Client, settled: Site, token: str
) -> None:
    made = post(client, token, "/redeploy")

    assert made.status_code == 202
    assert made.json()["description"] == "Release r1 again"
    assert made["Location"].endswith(f"{SITE}/deploys/{made.json()['id']}")


def test_only_who_may_change_a_site_reaches_its_settings_through_the_api(
    client: Client, settled: Site, member: User, viewer: User
) -> None:
    looking = tokens.make_personal(viewer, "vera", 30)[1]
    reading = tokens.make_personal(member, "reader", 30, read_only=True)[1]
    deploying = tokens.make_deploy(settled, "ci", None, member)[1]

    # A read-only token of a member reads the settings and changes none.

    assert get(client, reading, "/settings").status_code == 200

    for secret in (looking, deploying):
        assert get(client, secret, "/settings").status_code == 403

    for secret in (looking, reading, deploying):
        assert post(client, secret, "/env", {"set": {"A": "1"}}).status_code == 403
        assert post(client, secret, "/secrets/stripe_key", {"value": "x"}).status_code == 403
        assert post(client, secret, "/secrets/stripe_key/remove").status_code == 403
        assert post(client, secret, "/redeploy").status_code == 403


def test_a_daemon_that_does_not_answer_is_a_502(
    client: Client, settled: Site, helper: HelperClient, token: str
) -> None:
    helper.secrets.raises(HelperError("listing the site's secrets", Unreachable()))  # type: ignore[attr-defined]
    helper.set_secret.raises(HelperError("setting the secret stripe_key", Unreachable()))  # type: ignore[attr-defined]

    assert get(client, token, "/settings").status_code == 502
    assert post(client, token, "/secrets/stripe_key", {"value": "x"}).status_code == 502
    assert not AuditEntry.objects.get(action="secret-set").succeeded


def test_the_settings_page_shows_names_and_never_a_secrets_value(
    client: Client, settled: Site, member: User
) -> None:
    client.force_login(member)

    assert f'href="{PAGE}"' in client.get("/sites/alice/blog/").text

    page = client.get(PAGE).text

    assert "<code>DATABASE_URL</code>" in page
    assert "postgres://db/shop" in page
    assert "<code>stripe_key</code>" in page
    assert "<code>STRIPE_KEY</code>" in page
    assert "Not set" in page
    assert "No release names it" in page
    assert f'action="{PAGE}secrets/stripe_key/remove/"' in page
    assert f'action="{PAGE}secrets/mail_password/remove/"' not in page
    assert 'action="/sites/alice/blog/redeploy/"' in page


def test_settings_are_changed_from_the_page(
    client: Client, settled: Site, helper: HelperClient, member: User, tape: Tape
) -> None:
    client.force_login(member)

    set_ = client.post(f"{PAGE}env/", {"name": " MAIL_HOST ", "value": "smtp.example"}, follow=True)

    assert "Set MAIL_HOST." in set_.text
    assert set_.redirect_chain[-1][0] == PAGE

    removed = client.post(f"{PAGE}env/DATABASE_URL/remove/", follow=True)

    assert "Removed DATABASE_URL." in removed.text

    kept = client.post(f"{PAGE}secrets/", {"name": "stripe_key", "value": "sk_2"}, follow=True)

    assert "The secret stripe_key is set." in kept.text
    assert "sk_2" not in kept.text
    tape.where(label="HelperClient.set_secret").with_args(value="sk_2").assert_once()

    gone = client.post(f"{PAGE}secrets/stripe_key/remove/", follow=True)

    assert "The secret stripe_key has no value now." in gone.text

    refused = client.post(f"{PAGE}secrets/", {"name": "Stripe", "value": "x"}, follow=True)

    assert "not a secret&#x27;s name" in refused.text

    again = client.post("/sites/alice/blog/redeploy/", follow=True)

    assert "of the serving release&#x27;s source again." in again.text
    assert settled.deploys.count() == 2


def test_the_settings_page_is_for_those_who_may_change_the_site(
    client: Client, settled: Site, helper: HelperClient, member: User, viewer: User
) -> None:
    client.force_login(viewer)

    assert f'href="{PAGE}"' not in client.get("/sites/alice/blog/").text
    assert client.get(PAGE).status_code == 403
    assert client.post(f"{PAGE}env/", {"name": "A", "value": "1"}).status_code == 403
    assert client.post(f"{PAGE}secrets/", {"name": "a", "value": "1"}).status_code == 403

    # A daemon that cannot be asked is said so in place of the lists.

    helper.secrets.raises(HelperError("listing the site's secrets", Unreachable()))  # type: ignore[attr-defined]
    client.force_login(member)

    page = client.get(PAGE).text

    assert "Listing the site&#x27;s secrets" in page
    assert "Set the variable" not in page


def test_the_helper_takes_a_secret_by_its_name_alone() -> None:
    named = admin_pb2.NamedSecret(app="site", secret="stripe_key")
    stored = admin_pb2.SecretRef(store="site", key="site.stripe_key")

    def sent(message: object) -> bytes:
        return bytes(message.SerializeToString())  # type: ignore[attr-defined]

    assert allowlist.refusal("SetSecret", sent(admin_pb2.SetSecretRequest(named=named))) is None
    assert (
        allowlist.refusal("RemoveSecret", sent(admin_pb2.RemoveSecretRequest(named=named))) is None
    )
    assert allowlist.refusal("ListSecrets", sent(admin_pb2.ListSecretsRequest(app="site"))) is None

    assert allowlist.refusal("SetSecret", sent(admin_pb2.SetSecretRequest(stored=stored)))
    assert allowlist.refusal("RemoveSecret", sent(admin_pb2.RemoveSecretRequest(stored=stored)))
    assert allowlist.refusal("ListSecrets", sent(admin_pb2.ListSecretsRequest(store="site")))
    assert allowlist.refusal("SetSecret", b"")
    assert allowlist.refusal("SetAppSettings", b"") is not None


class KeepingDaemon:
    """Stand in for the helper of a site whose daemon keeps the variables it is given.

    Reading the application takes `pause` seconds, in which a second change
    that did not wait would read the same variables.
    """

    def __init__(self, pause: float = 0.0) -> None:
        self.env: dict[str, str] = {}
        self.pause = pause
        self.in_transaction: list[bool] = []

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def app(self) -> admin_pb2.App:
        """Answer with the variables kept, after the pause."""

        self.in_transaction.append(connection.in_atomic_block)
        entries = [admin_pb2.EnvEntry(name=name, value=value) for name, value in self.env.items()]
        time.sleep(self.pause)

        return admin_pb2.App(name="site", settings=admin_pb2.AppSettings(env=entries))

    def set_env(self, site_dir: str, env: dict[str, str]) -> admin_pb2.ConfigReport:
        """Keep the variables stated, in place of those kept before."""

        self.in_transaction.append(connection.in_atomic_block)
        self.env = dict(env)

        return admin_pb2.ConfigReport(applied=True)


@pytest.mark.django_db(transaction=True)
def test_a_change_of_variables_holds_the_site_from_its_read_to_its_apply(
    site: Site, member: User
) -> None:
    daemon = KeepingDaemon()

    with wrapture.binding(services, attr="HelperClient").overrides(lambda address, token: daemon):
        services.set_env(site, {"A": "1"}, actor=member)
        services.set_env(site, {"B": "2"}, actor=member)

    assert daemon.env == {"A": "1", "B": "2"}
    assert daemon.in_transaction == [True, True, True, True]
    assert not connection.in_atomic_block
    assert AuditEntry.objects.filter(action="env", succeeded=True).count() == 2


@pytest.mark.postgres
@pytest.mark.django_db(transaction=True)
def test_two_changes_of_variables_made_at_once_are_both_kept(site: Site, member: User) -> None:
    daemon = KeepingDaemon(pause=0.5)
    failed: list[BaseException] = []

    def change(name: str) -> None:
        try:
            services.set_env(site, {name: "1"}, actor=member)
        except BaseException as error:
            failed.append(error)
        finally:
            connection.close()

    with wrapture.binding(services, attr="HelperClient").overrides(lambda address, token: daemon):
        changes = [threading.Thread(target=change, args=(name,)) for name in ("A", "B")]

        for thread in changes:
            thread.start()

        for thread in changes:
            thread.join(30)

    assert not failed
    assert daemon.env == {"A": "1", "B": "1"}
