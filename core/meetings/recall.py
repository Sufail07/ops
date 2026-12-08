"""Minimal Recall.ai REST client: pacing, retry, pagination, no business logic.

Modelled on core/notion/client.py, and deliberately as dumb. Deciding which meetings to record and
which lane they belong to happens in core/meetings/schedule.py and core/meetings/ingest.py; this
file only knows how to talk.

Three details here are not obvious and each one fails in a quiet way:

  * The auth header is the bare API key -- `Authorization: <key>`, not `Bearer <key>`.
  * The host carries the region. Regions are isolated: a bot created in ap-northeast-1 does not
    exist in us-east-1, so pointing at the wrong host returns a confident, empty 404.
  * A 507 is normal, not a bug. An event pulled forward to start within five minutes can exhaust
    the ad-hoc bot pool, and Recall's own guidance is to retry.
"""
from __future__ import annotations

import time
from typing import Any

import httpx

# Recording that fails and transcription that fails are different events, and bot.* covers the
# "it never got in" cases, which look identical to "nobody spoke" unless you subscribe to them.
WEBHOOK_EVENTS = ("bot.*", "recording.done", "recording.failed", "transcript.done",
                  "transcript.failed", "calendar.sync_events", "calendar.update")


class RecallError(RuntimeError):
    pass


def transcript_config(provider: str, model: str, language_hints: tuple[str, ...] | list[str],
                      terms: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
    """The `transcript` half of recording_config.

    `use_separate_streams_when_available` is the reason the transcript comes back with real names.
    It transcribes each participant's own audio stream, so Recall can label utterances with the
    participant from the meeting platform rather than a generic voice number.

    What is *absent* matters as much: no `enable_speaker_diarization`. Turning on the provider's own
    diarization switches the whole transcript to machine diarization, and machine diarization
    labels speakers `A`, `B`, `C` because the provider has no idea who is in the meeting. Recall's
    docs put it plainly -- "To get participant names, remove provider diarization flags". The one
    place we *do* want it is a recording made in a room, where there is only one mixed stream and
    generic labels are the best anyone can do; that path is core/meetings/soniox.py.
    """
    if provider == "recallai_async":
        opts: dict[str, Any] = {"language_code": "auto"}       # Recall's own engine takes no model
    else:
        opts = {"model": model, "language_hints": list(language_hints),
                "enable_language_identification": True}
        if terms:
            opts["context"] = {"terms": list(terms)}
    return {"provider": {provider: opts},
            "diarization": {"use_separate_streams_when_available": True}}


class RecallClient:
    def __init__(self, api_key: str, region: str = "ap-northeast-1", min_interval: float = 0.2,
                 http: httpx.Client | None = None):
        self.http = http or httpx.Client(timeout=60)
        self.base = f"https://{region}.recall.ai/api"
        self.headers = {"Authorization": api_key, "Accept": "application/json",
                        "Content-Type": "application/json"}
        self.min_interval = min_interval
        self._last = 0.0

    def _request(self, method: str, path: str, json: dict | None = None,
                 params: dict | None = None) -> dict[str, Any]:
        url = path if path.startswith("http") else self.base + path
        for attempt in range(5):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.http.request(method, url, headers=self.headers, json=json, params=params)
            except httpx.TransportError:
                if attempt == 4:
                    raise
                time.sleep(2 ** attempt)
                continue
            # 409: two schedule calls for one event raced. 507: the ad-hoc bot pool is momentarily
            # empty because an event was pulled forward. Both are retryable by Recall's own guidance.
            if r.status_code in (409, 429, 507) or r.status_code >= 500:
                if attempt == 4:
                    raise RecallError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
                time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)))
                continue
            if r.status_code >= 400:
                raise RecallError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
            return r.json() if r.content else {}
        raise RecallError(f"{method} {path}: gave up after retries")

    # ----- calendars -----------------------------------------------------------------------
    def create_calendar(self, platform: str, client_id: str, client_secret: str,
                        refresh_token: str) -> dict[str, Any]:
        return self._request("POST", "/v2/calendars/", {
            "platform": platform, "oauth_client_id": client_id,
            "oauth_client_secret": client_secret, "oauth_refresh_token": refresh_token})

    def get_calendar(self, calendar_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v2/calendars/{calendar_id}/")

    def calendar_events(self, calendar_id: str, updated_since: str | None = None) -> list[dict[str, Any]]:
        """Events changed since `updated_since`, following Recall's `next` links.

        Recall is explicit that the `next` url must be called unmodified, so it is passed straight
        back into _request rather than rebuilt from params.
        """
        params: dict[str, Any] = {"calendar_id": calendar_id}
        if updated_since:
            params["updated_at__gte"] = updated_since
        out: list[dict[str, Any]] = []
        res = self._request("GET", "/v2/calendar-events/", params=params)
        while True:
            out += res.get("results", [])
            nxt = res.get("next")
            if not nxt:
                return out
            res = self._request("GET", nxt)

    def schedule_bot(self, calendar_event_id: str, deduplication_key: str,
                     bot_config: dict[str, Any]) -> dict[str, Any]:
        """Create or replace the bot for an event. Returns the updated calendar event.

        `bot_config` must be complete every time: this endpoint does not merge, so a partial config
        silently drops whatever it omits -- including the transcription settings.
        """
        return self._request("POST", f"/v2/calendar-events/{calendar_event_id}/bot/",
                             {"deduplication_key": deduplication_key, "bot_config": bot_config})

    def remove_bot(self, calendar_event_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/v2/calendar-events/{calendar_event_id}/bot/")

    def create_bot(self, meeting_url: str, bot_name: str, metadata: dict[str, Any],
                   recording_config: dict[str, Any], join_at: str | None = None) -> dict[str, Any]:
        """Send a bot straight at a meeting url, with no calendar involved.

        The calendar path is how this normally happens in production -- somebody invites the
        notetaker address and a bot is scheduled from the event. This is the same bot with the same
        recording config, just addressed directly. Used for testing, and for a call that was never
        in anybody's diary.
        """
        body: dict[str, Any] = {"meeting_url": meeting_url, "bot_name": bot_name,
                                "metadata": metadata, "recording_config": recording_config}
        if join_at:
            body["join_at"] = join_at
        return self._request("POST", "/v1/bot/", body)

    # ----- recordings and transcripts -------------------------------------------------------
    def create_transcript(self, recording_id: str, provider: dict[str, Any],
                          diarization: dict[str, Any] | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"provider": provider}
        if diarization:
            body["diarization"] = diarization
        return self._request("POST", f"/v1/recording/{recording_id}/create_transcript/", body)

    def get_transcript(self, transcript_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/transcript/{transcript_id}/")

    def get_recording(self, recording_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/recording/{recording_id}/")

    def download(self, url: str) -> Any:
        """Fetch a signed download url. No auth header: the signature is already in the url, and
        sending the key to pre-signed object storage would be handing it to a third party."""
        r = self.http.get(url, timeout=120)
        if r.status_code >= 400:
            raise RecallError(f"download -> {r.status_code}: {r.text[:200]}")
        return r.json()
