"""Soniox, called directly, for a recording made in a room.

Recall cannot help here: it only transcribes audio its own bots or SDK captured, and explicitly
refuses uploaded media. So a phone left on a table goes to Soniox itself, with our own key -- the
one on the Recall path lives in Recall's dashboard and is never seen by this process.

The settings are the mirror image of the Recall path, for a reason that is physical rather than a
preference. A call gives every participant their own audio stream, so speakers arrive already
named. One phone in a room gives one mixed stream, so the only thing any engine can do is separate
voices and number them -- which is precisely when `enable_speaker_diarization` is correct, and
precisely what core/meetings/speakers.py exists to turn back into names.
"""
from __future__ import annotations

import logging
import re
from typing import Any

import httpx

log = logging.getLogger("ops.meetings.soniox")

MENTION = re.compile(r"<@([UW][A-Z0-9]+)")
# Audio Slack will hand back and Soniox will accept. Anything else dropped in the channel is
# ignored rather than uploaded and billed for.
AUDIO_TYPES = {"m4a", "mp3", "mp4", "wav", "ogg", "opus", "webm", "flac", "aac", "amr", "mpeg", "mpga"}
TERMINAL_OK = "completed"
TERMINAL_BAD = "error"


class SonioxError(RuntimeError):
    pass


def mentioned_user_ids(text: str | None) -> list[str]:
    """Slack user ids out of the message that carried the file, in order, without duplicates.

    These are the people somebody says were in the room. They bound the problem: speakers.py will
    never invent a name that is not on this list, and with an empty list every owner stays blank.
    """
    seen: dict[str, None] = {}
    for uid in MENTION.findall(text or ""):
        seen.setdefault(uid, None)
    return list(seen)


class SonioxClient:
    def __init__(self, api_key: str, base_url: str = "https://api.soniox.com",
                 http: httpx.Client | None = None):
        self.http = http or httpx.Client(timeout=120)
        self.base = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def _json(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        r = self.http.request(method, self.base + path, headers=self.headers, **kw)
        if r.status_code >= 400:
            raise SonioxError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else {}

    def upload(self, filename: str, content: bytes) -> str:
        r = self.http.post(f"{self.base}/v1/files", headers=self.headers,
                           files={"file": (filename, content)})
        if r.status_code >= 400:
            raise SonioxError(f"upload -> {r.status_code}: {r.text[:300]}")
        return str(r.json()["id"])

    def create_transcription(self, file_id: str, model: str, language_hints: list[str],
                             webhook_url: str | None = None, webhook_secret: str | None = None,
                             terms: list[str] | None = None) -> str:
        body: dict[str, Any] = {
            "file_id": file_id,
            "model": model,
            "language_hints": language_hints,
            "enable_language_identification": True,
            # Correct here and wrong on the Recall path: one mixed stream has no per-participant
            # audio to attribute, so separating voices by sound is the only option available.
            "enable_speaker_diarization": True,
        }
        if terms:
            body["context"] = {"terms": terms}
        if webhook_url:
            body["webhook_url"] = webhook_url
            if webhook_secret:
                body["webhook_auth_header_name"] = "Authorization"
                body["webhook_auth_header_value"] = webhook_secret
        return str(self._json("POST", "/v1/transcriptions", json=body)["id"])

    def get_transcription(self, transcription_id: str) -> dict[str, Any]:
        return self._json("GET", f"/v1/transcriptions/{transcription_id}")

    def get_transcript(self, transcription_id: str) -> dict[str, Any]:
        return self._json("GET", f"/v1/transcriptions/{transcription_id}/transcript")

    def delete_file(self, file_id: str) -> None:
        self._json("DELETE", f"/v1/files/{file_id}")
