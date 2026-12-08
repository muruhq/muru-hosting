"""The sites the hub manages, the deploys it has made to them, and the tokens that reach it."""

from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

# A site's name becomes part of a hostname and of a Kubernetes namespace, so
# it is a DNS label.

site_name = RegexValidator(
    r"^[a-z0-9]([a-z0-9-]{0,38}[a-z0-9])?$",
    "Use lower case letters, digits and hyphens, starting and ending with a letter or digit.",
)

# The one application a site's daemon holds (whether a site may hold
# several is an open question of the specification).

APP = "site"


class Site(models.Model):
    """A hosted site: one Muru daemon with the releases of one owner's application."""

    class Kind(models.TextChoices):
        """Where a site runs (specification section 15.1)."""

        LOCAL = "local", "On this machine"
        KUBERNETES = "kubernetes", "In Kubernetes"

    class State(models.TextChoices):
        """How far the site has got."""

        CREATING = "creating", "Being created"
        READY = "ready", "Ready"
        FAILED = "failed", "Failed"

    class Traffic(models.TextChoices):
        """How the site's policy lets a deploy move traffic (specification section 8.2.1)."""

        ASKED = "asked", "As each deploy asks"
        CANARY = "canary", "As a canary, at least"
        APPROVAL = "approval", "Only once a member approves"

    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="sites",
        help_text="The account the site counts against.",
    )
    name = models.CharField(max_length=40, validators=[site_name])
    group = models.ForeignKey(
        "accounts.Group",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="sites",
        help_text="The group the site is in, whose leads read it.",
    )
    kind = models.CharField(max_length=16, choices=Kind.choices, default=Kind.LOCAL)
    state = models.CharField(max_length=16, choices=State.choices, default=State.CREATING)
    state_message = models.TextField(
        blank=True, help_text="Why the site failed, or what is being done to it."
    )
    url = models.URLField(blank=True, help_text="Where the site answers.")
    helper_address = models.CharField(
        max_length=255, blank=True, help_text="The site helper's address, as HOST:PORT."
    )
    helper_token = models.CharField(
        max_length=255, blank=True, help_text="The bearer token the helper asks of the hub."
    )
    site_dir = models.CharField(
        max_length=1024,
        blank=True,
        help_text="The site's directory as its daemon reads it, which holds its sources and data.",
    )
    traffic_policy = models.CharField(
        max_length=16,
        choices=Traffic.choices,
        default=Traffic.ASKED,
        help_text="How a deploy may move the site's traffic, which a deploy can make stricter.",
    )
    committed_only = models.BooleanField(
        default=False,
        help_text="Refuse a deploy that does not come from a commit with no uncommitted changes.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("owner__username", "name")
        constraints = (
            models.UniqueConstraint(fields=("owner", "name"), name="site_unique_per_owner"),
        )

    def __str__(self) -> str:
        return self.slug

    @property
    def slug(self) -> str:
        """The site as people name it, OWNER/NAME."""

        return f"{self.owner.username}/{self.name}"


class SiteMembership(models.Model):
    """An account named on a site beside its owner, as a member or as a viewer.

    A member does what the owner does to the site, short of saying who else
    is on it; a viewer reads what a member reads (specification section
    5.4).
    """

    class Role(models.TextChoices):
        """What the account may do on the site."""

        MEMBER = "member", "Member"
        VIEWER = "viewer", "Viewer"

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="memberships")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="site_memberships"
    )
    role = models.CharField(max_length=16, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("role", "user__username")
        constraints = (models.UniqueConstraint(fields=("site", "user"), name="site_member_once"),)

    def __str__(self) -> str:
        return f"{self.user.username} on {self.site.slug}"


class Deploy(models.Model):
    """One deploy of a source to a site, and the Muru release it made.

    It records what was asked for, its commit and description among it,
    before there is a release to carry them, and how far its job has got,
    so that a job run again goes on from there. A deploy that runs commands
    before traffic, moves traffic as a canary or waits for a member's
    approval starts its release held whether or not `hold` leaves it so. The release Muru makes is
    given the commit and description as its metadata, and the site's page
    reads them from there.
    """

    class State(models.TextChoices):
        """How far the deploy has got, or how it ended.

        A deploy that ended keeps its state whatever becomes of its release
        afterwards, so the words for an end say what happened ("Went
        live") and not where the release is now ("Serving").
        """

        QUEUED = "queued", "Queued"
        UPLOADING = "uploading", "Uploading the source"
        DEPLOYING = "deploying", "Starting the release"
        RUNNING = "running", "Running commands before traffic"
        SERVING = "serving", "Went live"
        APPROVAL = "approval", "Waiting for a member's approval"
        HELD = "held", "Started and held"
        CANARY = "canary", "Started as a canary"
        DECLINED = "declined", "Turned down"
        FAILED = "failed", "Failed"
        SUPERSEDED = "superseded", "Replaced by a newer deploy"

    # The states of a deploy whose job is at work on the site.

    UNDER_WAY = (State.UPLOADING, State.DEPLOYING, State.RUNNING)

    site = models.ForeignKey(Site, on_delete=models.CASCADE, related_name="deploys")
    archive = models.CharField(
        max_length=255, help_text="The source archive's file in the hub's data directory."
    )
    sha256 = models.CharField(max_length=64)
    commit = models.CharField(max_length=64, blank=True)
    ref = models.CharField(
        max_length=255, blank=True, help_text="The branch or tag the source was at, as stated."
    )
    dirty = models.BooleanField(
        null=True,
        blank=True,
        help_text="Whether the source had uncommitted changes; unknown where nobody said.",
    )
    description = models.CharField(max_length=255, blank=True)
    stored_source = models.CharField(
        max_length=71,
        blank=True,
        help_text="The digest of the source as the site's daemon stores it, once it does.",
    )
    env = models.JSONField(
        default=dict, blank=True, help_text="Environment variables the hub gives the release."
    )
    hold = models.BooleanField(
        default=False,
        help_text="Start the release and leave traffic where it is, for a preview or a canary.",
    )
    before_traffic = models.JSONField(
        default=list,
        blank=True,
        help_text="The declared commands to run with the release before it takes traffic.",
    )
    canary = models.JSONField(
        null=True,
        blank=True,
        help_text="The canary traffic moves by, where it does: its steps, hold and requests.",
    )
    command_runs = models.JSONField(
        default=list,
        blank=True,
        help_text="The runs of the commands before traffic, as far as the job has got.",
    )
    policy = models.TextField(
        blank=True,
        help_text="What the site's deploy policy changed of what the deploy asked for.",
    )
    needs_approval = models.BooleanField(
        default=False,
        help_text="Whether the release waits, once it is ready, for a member to approve it.",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The member who approved the deploy, where one did.",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    release = models.CharField(max_length=32, blank=True, help_text="The Muru release, such as r2.")
    lowered = models.JSONField(
        default=list,
        blank=True,
        help_text="Each limit the release asks for a request that the site's caps lower, as the "
        "site's daemon says it when the deploy is planned.",
    )
    warnings = models.JSONField(
        default=list,
        blank=True,
        help_text="What the site's daemon warns of in the release, such as a client class it "
        "names that nothing defines, as the daemon says it when the deploy is planned.",
    )
    notes = models.JSONField(
        default=list,
        blank=True,
        help_text="What else the site's daemon says of the release when the deploy is planned, "
        "such as where a secret it names is kept; never a secret's value.",
    )
    state = models.CharField(max_length=16, choices=State.choices, default=State.QUEUED)
    step = models.CharField(
        max_length=255, blank=True, help_text="What the job is doing now, in a few words."
    )
    message = models.TextField(blank=True)
    trace_headers = models.JSONField(
        default=dict, blank=True, help_text="The trace the deploy was asked for in."
    )
    created_at = models.DateTimeField(auto_now_add=True)
    touched_at = models.DateTimeField(
        auto_now=True, help_text="When the job last recorded a step, which shows one that died."
    )
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self) -> str:
        return f"{self.site.slug} {self.release or self.sha256[:12]}"

    @property
    def strategy(self) -> str:
        """Say how traffic moves once the release is ready: switch, hold or canary."""

        if self.hold:
            return "hold"

        return "canary" if self.canary is not None else "switch"

    @property
    def starts_held(self) -> bool:
        """Say whether the release starts without traffic, for the job to move it after."""

        return (
            self.hold or self.canary is not None or bool(self.before_traffic) or self.needs_approval
        )


class Token(models.Model):
    """A token that reaches the hub's API in place of a signed-in browser.

    A personal token is a person's, and can do what the person can, narrowed
    to the sites and the reading it was made for. A deploy token is a
    site's, and can deploy to that site and follow the deploy (specification
    section 5.9). Only a digest of a token is kept: the token itself is
    shown once, when it is made. A token is revoked, never deleted, so that
    the audit entries that name it keep saying which it was.
    """

    class Kind(models.TextChoices):
        """Whose a token is, and so what it can do."""

        PERSONAL = "personal", "Personal"
        DEPLOY = "deploy", "Deploy"

    kind = models.CharField(max_length=16, choices=Kind.choices)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="tokens",
        help_text="Whose a personal token is, or who made a deploy token; nobody for one made "
        "on the hub's own machine.",
    )
    site = models.ForeignKey(
        Site,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="deploy_tokens",
        help_text="The site a deploy token deploys to.",
    )
    name = models.CharField(max_length=80, help_text="What the token is for, in its maker's words.")
    prefix = models.CharField(max_length=16, help_text="How the token starts, to tell it by.")
    digest = models.CharField(max_length=64, unique=True, help_text="The token's SHA-256.")
    read_only = models.BooleanField(default=False, help_text="Whether the token only reads.")
    all_sites = models.BooleanField(
        default=True,
        help_text="Whether a personal token reaches every site its person can, or only those "
        "listed.",
    )
    sites = models.ManyToManyField(
        Site,
        blank=True,
        related_name="+",
        help_text="The sites a personal token is narrowed to, where it is.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-created_at", "-id")

    def __str__(self) -> str:
        return f"{self.get_kind_display()} token {self.name}"

    @property
    def expired(self) -> bool:
        """Say whether the token's time has run out."""

        return self.expires_at is not None and self.expires_at <= timezone.now()

    @property
    def live(self) -> bool:
        """Say whether the token still works: neither revoked nor expired."""

        return self.revoked_at is None and not self.expired

    def covers(self, site: Site) -> bool:
        """Say whether the token reaches a site at all, whatever its holder may do there."""

        if self.kind == Token.Kind.DEPLOY:
            return self.site_id == site.pk

        return self.all_sites or self.sites.filter(pk=site.pk).exists()


class DeviceGrant(models.Model):
    """A command line tool asking to be signed in, until a person answers in a browser.

    The tool is given a device code, which it keeps and asks with, and a
    short user code, which it shows for the person to confirm on the hub's
    page (specification section 16.4). Only a digest of the device code is
    kept. A person who agrees says what the token is to be, and the token
    is made when the tool next asks, so its secret is kept nowhere.
    """

    digest = models.CharField(max_length=64, unique=True)
    user_code = models.CharField(max_length=9, unique=True)
    client = models.CharField(max_length=80, help_text="What asked, as it described itself.")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="device_grants",
        help_text="Who answered.",
    )
    approved = models.BooleanField(
        null=True, blank=True, help_text="What they answered; unknown until they have."
    )
    name = models.CharField(max_length=80, blank=True)
    days = models.PositiveIntegerField(default=30)
    read_only = models.BooleanField(default=False)
    sites = models.JSONField(
        default=list, blank=True, help_text="Sites as OWNER/NAME; all if none."
    )
    token = models.ForeignKey(
        Token,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The token made for the tool, once it has taken it.",
    )

    class Meta:
        ordering = ("-created_at",)

    def __str__(self) -> str:
        return f"{self.user_code} for {self.client}"


class AuditEntry(models.Model):
    """One action taken through the hub: who took it, by what right, what it was and how it ended.

    The hub's record is the only one that names the person, since Muru's
    events name the helper's user (specification section 5.7). An entry
    outlives its site, so it names what it was taken on in words as well.
    """

    class Via(models.TextChoices):
        """The way an action came."""

        PAGE = "page", "A page"
        COMMAND = "command", "A management command"
        API = "api", "The API"

    class Rule(models.TextChoices):
        """The rule that admitted whoever took the action.

        These are the ways a person stands on a site or an account
        (specification section 5.4). A viewer's admits no action, so no
        entry names it; it is here because it is one of those ways.
        """

        PLATFORM_ADMIN = "platform-admin", "Platform admin"
        SITE_OWNER = "site-owner", "Site owner"
        SITE_MEMBER = "site-member", "Site member"
        SITE_VIEWER = "site-viewer", "Site viewer"
        GROUP_LEAD = "group-lead", "Group lead"
        SELF = "self", "Their own account"
        DEPLOY_TOKEN = "deploy-token", "A deploy token of the site"
        MACHINE = "machine", "The hub's own machine"

    site = models.ForeignKey(
        Site,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_entries",
        help_text="The site it was taken on; none for an account, a group or a site since removed.",
    )
    subject = models.CharField(
        max_length=255,
        blank=True,
        help_text="What it was taken on, in words: a site, an account or a group.",
    )
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="Who took the action; nobody for one taken on the hub's own machine.",
    )
    rule = models.CharField(
        max_length=16,
        choices=Rule.choices,
        blank=True,
        help_text="The rule that admitted them; empty on entries made before it was recorded.",
    )
    via = models.CharField(max_length=16, choices=Via.choices)
    token = models.ForeignKey(
        "Token",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text="The token the action came with, for one that came through the API.",
    )
    action = models.CharField(max_length=32, help_text="The action, such as roll-back.")
    detail = models.CharField(max_length=255, blank=True, help_text="What it was taken with.")
    calls = models.JSONField(
        default=list,
        blank=True,
        help_text="The calls made to the site's daemon for it, each with its arguments, "
        "secrets left out.",
    )
    deploy = models.ForeignKey(
        Deploy,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_entries",
        help_text="The deploy the action queued, whose job adds its calls to the entry.",
    )
    succeeded = models.BooleanField(default=True)
    message = models.TextField(blank=True, help_text="What came of it, or why it failed.")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at", "-id")
        verbose_name_plural = "audit entries"

    def __str__(self) -> str:
        return f"{self.subject} {self.action}"

    @property
    def calls_made(self) -> list[str]:
        """The calls made to the site's daemon, each written as one line for a page."""

        return [
            "{}({})".format(
                str(call.get("call", "")).rpartition("/")[2],
                ", ".join(f"{name}={value!r}" for name, value in call.get("arguments", {}).items()),
            )
            for call in self.calls
        ]
