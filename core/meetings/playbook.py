"""File the recording in Playbook, in the board that matches the lane.

A founder conversation leaks as badly through its audio as through a task, so this is the same
boundary as everything else applied to files: team recordings go to the shared board, founder
recordings to a founders-only board the team cannot reach.

The API was probed rather than guessed (2026-12-08), which mattered -- three assumptions were
wrong. The routes are **org-scoped**, assets are created **from a URL** rather than a multipart
upload, and the parameters are nested under `asset`:

    GET  /v1/organizations          -> [{id, name, slug, plan, ...}]   the org slug
    GET  /v1/{org}/boards           -> the boards; a "space" here is a board id
    POST /v1/{org}/assets           -> asset[url], asset[collection_id]

Ingesting by URL is the useful part: Recall already hands us a signed download url, so the audio
goes straight from Recall to Playbook and never travels through this process. The url is
short-lived, which is fine -- this runs moments after the transcript lands.

Nothing here is allowed to cost us a meeting note. Its caller wraps it and carries on, because the
decisions in a meeting matter more than where the audio ended up.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from core.lane import Lane
from core.settings import Settings

log = logging.getLogger("ops.meetings.playbook")


class PlaybookError(RuntimeError):
    pass


def _headers(cfg: Settings) -> dict[str, str]:
    return {"Authorization": f"Bearer {cfg.playbook_api_token}"}


def board_for(cfg: Settings, lane: Lane) -> str | None:
    """The board this lane's recordings belong in. None means do not upload at all.

    A confidential lane with no founders-only board uploads nothing. Falling back to the shared
    board would be the single worst thing this module could do, so there is no fallback.
    """
    return cfg.playbook_founder_board if lane.confidential else cfg.playbook_team_board


def organizations(cfg: Settings) -> list[dict[str, Any]]:
    r = httpx.get(f"{cfg.playbook_base_url.rstrip('/')}/v1/organizations",
                  headers=_headers(cfg), timeout=30)
    if r.status_code >= 400:
        raise PlaybookError(f"organizations -> {r.status_code}")
    body = r.json()
    return body.get("data", body)


def boards(cfg: Settings) -> list[dict[str, Any]]:
    r = httpx.get(f"{cfg.playbook_base_url.rstrip('/')}/v1/{cfg.playbook_org}/boards",
                  headers=_headers(cfg), timeout=30)
    if r.status_code >= 400:
        raise PlaybookError(f"boards -> {r.status_code}")
    body = r.json()
    return body.get("data", body)


def create_asset(cfg: Settings, board_id: str, url: str, name: str) -> str:
    """Ask Playbook to fetch a url into a board. Returns whatever identifies the new asset."""
    r = httpx.post(f"{cfg.playbook_base_url.rstrip('/')}/v1/{cfg.playbook_org}/assets",
                   headers=_headers(cfg),
                   data={"asset[url]": url, "asset[collection_id]": board_id, "asset[name]": name},
                   timeout=120)
    if r.status_code >= 400:
        raise PlaybookError(f"create asset -> {r.status_code}: {r.text[:200]}")
    body = r.json()
    d = body.get("data", body)
    if isinstance(d, list):
        d = d[0] if d else {}
    return str(d.get("display_url") or d.get("url") or d.get("id") or "")


def _recording_url(recording: dict[str, Any]) -> str | None:
    """Find a download url on a Recall recording without hardcoding which media shortcut it is."""
    for media in (recording.get("media_shortcuts") or {}).values():
        url = ((media or {}).get("data") or {}).get("download_url")
        if url:
            return url
    return None


def file_recording(cfg: Settings, lane: Lane, row: dict[str, Any]) -> str | None:
    """Put this meeting's recording in the lane's board. None if it was not filed."""
    board = board_for(cfg, lane)
    if not (board and cfg.playbook_org):
        log.info("no Playbook board for the %s lane; leaving the recording in Recall", lane.name)
        return None

    from core.meetings.recall import RecallClient  # noqa: PLC0415

    client = RecallClient(cfg.recall_api_key or "", cfg.recall_region)
    url = _recording_url(client.get_recording(row["recording_id"]))
    if not url:
        log.info("recording %s has no downloadable media yet", row["recording_id"])
        return None
    name = f"{(row.get('title') or 'meeting').replace('/', '-')[:80]} ({row['recording_id'][:8]})"
    return create_asset(cfg, board, url, name) or None
