"""How the service layer says no, to whichever page or command asked."""


class ActionRefused(Exception):
    """An action the hub will not take, with the reason to show the person."""


class NotPermitted(ActionRefused):
    """An action the person has no right to take, whatever they give it."""


class SiteUnreachable(ActionRefused):
    """An action or a read that needs a site's daemon, which did not answer."""
