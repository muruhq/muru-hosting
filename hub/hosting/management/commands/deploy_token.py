"""Make a deploy token for a site, from the hub's own machine."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from hub.hosting import services, tokens


class Command(BaseCommand):
    """Make a deploy token for a site and print it, for whatever deploys through the API."""

    help = (
        "Make a deploy token for a site, as OWNER/NAME, and print it. It deploys to that site "
        "through the hub's API and does nothing else."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Take the site, the token's name and how long it lasts."""

        parser.add_argument("site", help="The site, as OWNER/NAME")
        parser.add_argument("--name", default="Made on the hub's machine", help="What it is for")
        parser.add_argument(
            "--minutes", type=int, default=15, help="How many minutes it lasts (default: 15)"
        )

    def handle(self, *args: Any, **options: Any) -> None:
        """Make the token and print it alone, or say why not."""

        try:
            site = services.find_site(options["site"])
            _, secret = tokens.make_deploy(site, options["name"], None, minutes=options["minutes"])
        except services.ActionRefused as refused:
            raise CommandError(str(refused)) from None

        self.stdout.write(secret)
