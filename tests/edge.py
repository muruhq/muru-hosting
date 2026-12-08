"""A stand-in for Muru's edge, for the requests the hub's upload rule covers.

Under Muru the edge receives a source archive sent to the API: it asks the
view first with the headers alone, stores the body with its SHA-256 and
then hands the view the request with an empty body and the stored file in
`muru.uploads` (the `[[tool.muru.requests]]` rule in `pyproject.toml`). A
body sent with `Content-Encoding: gzip` is stored decoded, and one with a
coding this stand-in does not decode is answered 415.
The test client and Django's live server have no edge, so this middleware,
outermost in the test settings, does the same for a request that arrives
without one. A test that sets `muru.upload_precheck` or `muru.uploads` itself is
passed through unchanged.
"""

import gzip
import hashlib
import io
import os
import re
import tempfile
from collections.abc import Callable

from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpRequest, HttpResponse

# The paths of the rule, `/api/v1/sites/*/*/deploys` exactly.

COVERED = re.compile(r"/api/v1/sites/[^/]+/[^/]+/deploys")


class Edge:
    """Play Muru's edge for an upload: a precheck, then the request with its stored file."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        environ = getattr(request, "environ", None)

        if (
            request.method != "POST"
            or not COVERED.fullmatch(request.path_info)
            or not isinstance(environ, dict)
            or "muru.upload_precheck" in environ
            or "muru.uploads" in environ
        ):
            return self.get_response(request)

        # The headers alone first: anything but a 2xx is the caller's answer,
        # and the body is never read.

        encoding = str(environ.get("HTTP_CONTENT_ENCODING", "")).strip().lower()

        if encoding not in {"", "identity", "gzip"}:
            return HttpResponse(status=415)

        body = request.body
        asked = self.get_response(WSGIRequest(self._without_body(environ, precheck=True)))

        if not 200 <= asked.status_code < 300:
            return asked

        # The body stored as one file, decoded where it came encoded, and
        # the request again with it.

        if encoding == "gzip":
            try:
                body = gzip.decompress(body)
            except OSError, EOFError:
                return HttpResponse(status=400)

        with tempfile.TemporaryFile() as spool:
            spool.write(body)
            spool.flush()

            fd = os.dup(spool.fileno())
            given = self._without_body(environ, precheck=False)
            given["muru.uploads"] = [
                {
                    "fd": fd,
                    "ref": "1",
                    "size": len(body),
                    "digests": {"sha256": hashlib.sha256(body).hexdigest()},
                }
            ]

            try:
                return self.get_response(WSGIRequest(given))
            finally:
                os.close(fd)

    @staticmethod
    def _without_body(environ: dict[str, object], *, precheck: bool) -> dict[str, object]:
        """Copy a request's environ with no body, as the edge passes it on."""

        copied = dict(environ)
        copied["wsgi.input"] = io.BytesIO(b"")
        copied.pop("HTTP_CONTENT_ENCODING", None)

        if precheck:
            copied["muru.upload_precheck"] = True
        else:
            copied["CONTENT_LENGTH"] = "0"

        return copied
