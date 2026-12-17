"""HTTP client for the YouTube Data API v3 subset the publisher uses.

Absolute rule: this client never contacts a Google host by accident.
``base_url`` is a required constructor argument with no default. Unless the
host is loopback, construction raises :class:`LiveYouTubeDisabled` unless
``allow_live=True``; nothing in this task passes that flag.

Second absolute rule (review finding 3): a token is only ever sent to the
*exact* ``(scheme, host, port)`` of ``base_url``. Absolute URLs — the
session URIs that come back in ``Location`` headers — are pinned to the
base origin before the token provider is called; anything else raises
:class:`LiveYouTubeDisabled`. Loopback hosts are never an implicit
allowlist for requests: ``http://localhost:<other port>`` and an
``https`` base downgraded to ``http`` are both refused.

Third absolute rule (server answers must not cause endless loops): every
loop that walks a server-supplied structure is bounded — list pagination
refuses a repeated page token and a hard page cap, and resumable-upload
``Range`` headers are validated (start 0, ordered, at most ``total`` bytes).

Tokens come from a callable supplied at construction and are fetched per
request. They are never stored on the client, never appear in ``repr``,
errors or logs: error objects carry only the response envelope fields.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from .errors import LiveYouTubeDisabled, YouTubeAPIError

#: Hosts the publisher may talk to without the explicit allow_live flag.
#: (Construction check only — requests are pinned to the base origin, see
#: the module docstring.)
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

#: Hard bound on list pagination rounds: a server answer can never cause an
#: endless loop, even if it keeps handing out page tokens.
MAX_LIST_PAGES = 1000

TokenProvider = Callable[[], str]

_RANGE_RE = re.compile(r"^bytes=(\d+)-(\d+)$")


@dataclass(frozen=True, slots=True)
class UploadStatus:
    """Result of a status query or chunk PUT on a resumable session.

    ``completed`` with ``video`` set: the upload finished (200 or 201).
    Otherwise ``received_bytes`` is how many bytes the server confirmed
    (308 Resume Incomplete); None means the server reported nothing
    uploaded yet.
    """

    completed: bool
    video: dict[str, Any] | None = None
    received_bytes: int | None = None


class YouTubeClient:
    """Thin client over videos, captions and playlistItems endpoints."""

    def __init__(
        self,
        base_url: str,
        token_provider: TokenProvider,
        *,
        http: httpx.Client | None = None,
        allow_live: bool = False,
        timeout_s: float = 30.0,
    ) -> None:
        if not base_url:
            raise ValueError("base_url is required and must be explicit")
        host = (urlsplit(base_url).hostname or "").lower()
        if host not in LOOPBACK_HOSTS and not allow_live:
            raise LiveYouTubeDisabled(
                f"refusing to contact non-loopback YouTube host {host!r}; "
                "this client requires an explicit base_url and allow_live=True"
            )
        self.base_url = base_url.rstrip("/")
        self._base_host = host
        self._base_origin = self._origin(self.base_url)
        self._token_provider = token_provider
        self._http = http or httpx.Client(timeout=timeout_s)
        self._owns_http = http is None
        self._lease_guard: Callable[[], None] | None = None

    def set_lease_guard(self, guard: Callable[[], None] | None) -> None:
        """Install a callable that is verified before every request is sent.

        :class:`~studio.publish.operation.PublishOperation` uses it to check
        synchronously that its operation lease is still held right before any
        request (mutating or read-only) leaves the process, so a holder that
        was paused past its lease expiry can never send a request after the
        lease was taken over.
        """
        self._lease_guard = guard

    def __repr__(self) -> str:
        # Never include the token provider or any credential material.
        return f"<YouTubeClient base_url={self.base_url!r}>"

    @staticmethod
    def _origin(url: str) -> tuple[str, str, int]:
        """The (scheme, host, port) triple a URL resolves to.

        Ports are normalized (80/443 defaults), hosts lowercased, so the
        comparison is exact even when one side spells the default port.
        """
        split = urlsplit(url)
        scheme = split.scheme.lower()
        host = (split.hostname or "").lower()
        try:
            port = split.port
        except ValueError:  # malformed port in a server-supplied URL
            port = None
        if port is None:
            port = 443 if scheme == "https" else 80
        return scheme, host, port

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> YouTubeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- internals ---------------------------------------------------------

    def _headers(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self._token_provider()}"}
        if extra:
            headers.update(extra)
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
        json_body: Any = None,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        # Lease check first: right before *every* request that could change
        # something (the guard is installed by PublishOperation when it holds
        # a lease); a lost lease must stop the request before it is built.
        guard = self._lease_guard
        if guard is not None:
            guard()
        # Session URIs from the Location header are absolute; endpoint paths
        # are relative to base_url.
        url = path if path.startswith(("http://", "https://")) else f"{self.base_url}{path}"
        # Exact-origin pin, checked *before* the token provider is called:
        # a token is only ever sent to the exact (scheme, host, port) of
        # base_url. A Location header pointing at another port, another
        # loopback name, or an https->http downgrade never receives it.
        if self._origin(url) != self._base_origin:
            raise LiveYouTubeDisabled(
                f"refusing to send a request to {urlsplit(url).netloc!r}; the token "
                "is only ever sent to the exact scheme, host and port of base_url"
            )
        # httpx replaces the URL query when params is passed (even empty),
        # which would wipe session-URI query strings; only pass non-empty.
        request_kwargs: dict[str, Any] = {
            "json": json_body,
            "content": content,
            "headers": self._headers(headers),
        }
        if params:
            request_kwargs["params"] = dict(params)
        response = self._http.request(method, url, **request_kwargs)
        if response.status_code >= 400:
            try:
                payload: Any = response.json()
            except ValueError:
                payload = None
            raise YouTubeAPIError.from_response(response.status_code, payload)
        return response

    @staticmethod
    def _json(response: httpx.Response) -> Any:
        """Parse a response body as JSON, or raise a classified API error.

        Review finding 10: an empty or non-JSON body on a 2xx must never
        crash the caller with JSONDecodeError; it becomes a plain
        :class:`YouTubeAPIError` the operation can classify (and, after the
        last byte, halt to ``needs_attention``).
        """
        try:
            return response.json()
        except ValueError as exc:
            raise YouTubeAPIError(
                response.status_code,
                "invalidJson",
                "global",
                "response body is not valid JSON",
            ) from exc

    @classmethod
    def _items(cls, response: httpx.Response) -> list[dict[str, Any]]:
        payload = cls._json(response)
        items = payload.get("items") if isinstance(payload, dict) else None
        return list(items or [])

    def _list_all(self, path: str, params: Mapping[str, str]) -> list[dict[str, Any]]:
        """Read every page of a list endpoint via nextPageToken/pageToken.

        YouTube pages list results (default page size 5 for playlistItems);
        a membership check that stops at the first page would miss items
        beyond it. A server answer can never cause an endless loop here:
        a repeated page token (no forward progress) and a hard page cap both
        stop the walk with an error.
        """
        items: list[dict[str, Any]] = []
        query = dict(params)
        seen: set[str] = set()
        for _page in range(MAX_LIST_PAGES):
            response = self._request("GET", path, params=query)
            payload = self._json(response)
            items.extend(self._items(response))
            token = payload.get("nextPageToken") if isinstance(payload, dict) else None
            if not token or not isinstance(token, str):
                return items
            if token in seen:
                raise YouTubeAPIError(
                    response.status_code,
                    "invalidPageToken",
                    "global",
                    "server repeated a page token; refusing to loop",
                )
            seen.add(token)
            query = {**params, "pageToken": token}
        raise YouTubeAPIError(
            200,
            "tooManyPages",
            "global",
            f"list endpoint exceeded {MAX_LIST_PAGES} pages",
        )

    # --- channels ------------------------------------------------------------

    def channels_list(self, mine: bool = True) -> list[dict[str, Any]]:
        """GET /youtube/v3/channels; with mine=True this is the channel the
        token belongs to. Used to verify the token before any upload."""
        params = {"part": "id,snippet", "mine": "true" if mine else "false"}
        return self._items(self._request("GET", "/youtube/v3/channels", params=params))

    # --- resumable upload --------------------------------------------------

    def create_upload_session(
        self,
        video_resource: dict[str, Any],
        total_bytes: int,
        content_type: str,
        parts: str = "snippet,status",
    ) -> str:
        """Start a resumable session; returns the session URI (Location header).

        The URI must be persisted before any bytes are sent: it is the
        recovery anchor for the whole upload.
        """
        response = self._request(
            "POST",
            "/upload/youtube/v3/videos",
            params={"uploadType": "resumable", "part": parts},
            json_body=video_resource,
            headers={
                "Content-Type": "application/json; charset=UTF-8",
                "X-Upload-Content-Length": str(total_bytes),
                "X-Upload-Content-Type": content_type,
            },
        )
        location = response.headers.get("Location")
        # Review finding 11: a session start is documented as 200 + Location.
        # A 302 (or anything else) must never be accepted: its Location would
        # otherwise be persisted as the session URI. (The Location's origin is
        # not trusted here either — every later request to the session URI is
        # pinned to the base origin in _request, before the token is fetched.)
        if response.status_code != 200:
            raise YouTubeAPIError(
                response.status_code,
                "unexpectedStatus",
                "global",
                "session start returned a non-200 status",
            )
        if not location:
            raise YouTubeAPIError(200, "noLocation", "global", "session start lacked Location")
        return location

    def query_upload_status(self, session_uri: str, total_bytes: int) -> UploadStatus:
        """Empty PUT with ``Content-Range: bytes */total``.

        Replays the original final response when the upload already completed
        (the idempotency anchor for a lost final response), otherwise returns
        the confirmed byte count from the ``Range`` header.
        """
        response = self._request(
            "PUT",
            session_uri,
            content=b"",
            headers={"Content-Range": f"bytes */{total_bytes}"},
        )
        return self._status_from_response(response, total_bytes)

    def put_chunk(
        self,
        session_uri: str,
        data: bytes,
        start: int,
        total_bytes: int,
        *,
        content_type: str = "video/mp4",
    ) -> UploadStatus:
        """PUT one contiguous chunk; resume position must come from Range.

        Chunk PUTs carry the media ``Content-Type`` (research doc §1.3: the
        same value as ``X-Upload-Content-Type``); the documented wire format
        includes it.
        """
        end = start + len(data) - 1
        response = self._request(
            "PUT",
            session_uri,
            content=data,
            headers={
                "Content-Range": f"bytes {start}-{end}/{total_bytes}",
                "Content-Type": content_type,
            },
        )
        return self._status_from_response(response, total_bytes)

    def _status_from_response(self, response: httpx.Response, total_bytes: int) -> UploadStatus:
        # A finished upload answers 201 (or 200); a status query on a
        # completed session replays the original final response, whatever
        # its status was. Both mean "the video exists".
        if response.status_code in (200, 201):
            video = self._json(response)
            if not isinstance(video, dict):
                video = {}
            return UploadStatus(completed=True, video=video)
        if response.status_code == 308:
            # Review finding 9: a 308 Range header is server-supplied and
            # must never drive an endless loop. "No Range at all" is the
            # documented "nothing received yet" answer; anything else must
            # be exactly bytes=0-<n> with n < total_bytes, or it is rejected
            # here: a malformed, regressing or beyond-total answer stops the
            # upload instead of resetting the resume offset.
            raw = response.headers.get("Range")
            if not raw:
                return UploadStatus(completed=False, received_bytes=None)
            match = _RANGE_RE.match(raw.strip())
            if not match:
                raise YouTubeAPIError(
                    308, "invalidRange", "youtube.upload", f"malformed Range header {raw!r}"
                )
            start, end = int(match.group(1)), int(match.group(2))
            received = end + 1
            if start != 0 or end < start or received > total_bytes:
                raise YouTubeAPIError(
                    308,
                    "invalidRange",
                    "youtube.upload",
                    f"Range header {raw!r} outside bytes=0-{total_bytes - 1}",
                )
            return UploadStatus(completed=False, received_bytes=received)
        # 4xx/5xx already raised by _request; anything else is unexpected.
        raise YouTubeAPIError(
            response.status_code, "unexpectedStatus", "global", "unexpected upload response"
        )

    # --- videos ------------------------------------------------------------

    def videos_list(self, parts: str, **params: str) -> list[dict[str, Any]]:
        # Paginated like every other list endpoint (research doc §14.5):
        # the fake pages at YouTube's default size, so a single-page read
        # would silently miss videos beyond the first page.
        query = {"part": parts, **params}
        return self._list_all("/youtube/v3/videos", query)

    def videos_update(self, video: dict[str, Any], parts: str) -> dict[str, Any]:
        """PUT a full Video resource. Callers must send whole parts (re-fetch
        and merge) because omitted properties in an included part are cleared."""
        response = self._request(
            "PUT",
            "/youtube/v3/videos",
            params={"part": parts},
            json_body=video,
            headers={"Content-Type": "application/json; charset=UTF-8"},
        )
        result = self._json(response)
        return result if isinstance(result, dict) else {}

    # --- captions ----------------------------------------------------------

    def captions_list(self, video_id: str) -> list[dict[str, Any]]:
        """Every caption track of a video, across all pages."""
        return self._list_all("/youtube/v3/captions", {"part": "snippet", "videoId": video_id})

    def captions_insert(
        self,
        caption_metadata: dict[str, Any],
        media: bytes,
        content_type: str = "text/vtt",
    ) -> dict[str, Any]:
        """POST multipart/related (metadata part + media part).

        The multipart shape is a documented assumption (research doc section
        7/13.5): the reference page does not spell out the wire format.
        """
        boundary = "studio-caption-boundary"
        body = b"".join(
            [
                b"--" + boundary.encode() + b"\r\n",
                b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
                json.dumps(caption_metadata).encode("utf-8"),
                b"\r\n--" + boundary.encode() + b"\r\n",
                f"Content-Type: {content_type}\r\n\r\n".encode(),
                media,
                b"\r\n--" + boundary.encode() + b"--\r\n",
            ]
        )
        response = self._request(
            "POST",
            "/upload/youtube/v3/captions",
            params={"part": "snippet"},
            content=body,
            headers={
                "Content-Type": f"multipart/related; boundary={boundary}",
            },
        )
        result = self._json(response)
        return result if isinstance(result, dict) else {}

    # --- playlist items ----------------------------------------------------

    def playlist_items_list(
        self, playlist_id: str, video_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Playlist items across all pages; with video_id, the server-side
        videoId filter narrows the result to that video's membership."""
        params: dict[str, str] = {"part": "snippet", "playlistId": playlist_id}
        if video_id:
            params["videoId"] = video_id
        return self._list_all("/youtube/v3/playlistItems", params)

    def playlist_items_insert(
        self, playlist_id: str, video_id: str, position: int | None = None
    ) -> dict[str, Any]:
        snippet: dict[str, Any] = {
            "playlistId": playlist_id,
            "resourceId": {"kind": "youtube#video", "videoId": video_id},
        }
        if position is not None:
            snippet["position"] = str(position)
        response = self._request(
            "POST",
            "/youtube/v3/playlistItems",
            params={"part": "snippet"},
            json_body={"snippet": snippet},
            headers={"Content-Type": "application/json; charset=UTF-8"},
        )
        result = self._json(response)
        return result if isinstance(result, dict) else {}
