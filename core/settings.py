from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]

# pydantic-settings JSON-decodes anything with a complex type before validation runs, so
# FOUNDER_SLACK_IDS=U1,U2 is a parse error and FOUNDER_SLACK_IDS= is a *crash* rather than an
# empty list. The second one is the trap: GitHub Actions substitutes an unset secret as an empty
# string, so merely naming a secret the repository does not have takes the whole process down
# with "error parsing value for field". NoDecode hands us the raw string to split ourselves.
CsvStr = Annotated[tuple[str, ...], NoDecode]
CsvInt = Annotated[tuple[int, ...], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    # Neon: pooled URL (pgbouncer) for app queries; unpooled for migrations and the job queue (LISTEN/NOTIFY).
    database_url: str
    database_url_unpooled: str | None = None
    test_database_url: str | None = None            # a throwaway Neon branch; tests never touch production
    test_database_url_unpooled: str | None = None
    notion_webhook_secret: str | None = None   # Notion webhook verification token; unset = webhook rejects all
    admin_token: str | None = None             # bearer token for /admin/*; unset = admin disabled
    groq_api_key: str | None = None
    notion_pat: str | None = None
    notion_tasks_ds: str = "41ddb6e6-56fd-8023-af64-000bdf23a577"      # Tasks Tracker (data source id)
    notion_projects_ds: str = "d629a324-d4b2-4cce-918b-4c86730e5eac"   # Projects = goals
    notion_meetings_ds: str = "41ddb6e6-56fd-8059-a56e-000bbb9e79e5"   # Meeting Notes

    # The founder lane (core/lane.py). Pay, hiring, performance and fundraising never touch the
    # shared Notion databases or the shared Postgres, so this is a second key and a second database
    # rather than a flag. All six must be set or the lane is not built at all; a half-configured
    # founder lane is worse than none, because it would look like it was working.
    founder_database_url: str | None = None
    founder_database_url_unpooled: str | None = None
    notion_founder_pat: str | None = None
    notion_founder_tasks_ds: str | None = None
    notion_founder_projects_ds: str | None = None
    notion_founder_meetings_ds: str | None = None
    # Slack user ids, comma-separated in the environment. These people -- and nobody else, lead or
    # not -- approve founder proposals and act on founder tasks.
    founder_slack_ids: CsvStr = ()
    slack_oauth_token: str | None = None
    slack_app_token: str | None = None
    slack_alerts_channel: str | None = None
    run_slack: bool = True                     # connect Slack Socket Mode inside the API process
    run_worker: bool = True                    # run the job worker inside the API process

    # ----- meeting capture (core/meetings/) ------------------------------------------------------
    # Two ways a decision gets spoken, two vendors. A Recall bot joins calls from a calendar invite
    # and Soniox transcribes through it; a recording made in a room is uploaded to Soniox directly,
    # because Recall cannot transcribe media it did not record itself.
    recall_api_key: str | None = None
    # Recall regions are isolated -- bots, recordings and credentials in one are invisible from
    # another -- and the API host carries the region, so this is not cosmetic. This workspace is in
    # ap-northeast-1; the default in Recall's own examples (us-east-1) would 404 against it.
    recall_region: str = "ap-northeast-1"
    # The *workspace* verification secret (whsec_...), not the per-endpoint secret the webhooks
    # dashboard also shows: for accounts created on or after 2025-12-15 the endpoint secret is the
    # wrong one and every signature check fails. See edge/slack-doorbell/src/index.ts.
    recall_webhook_secret: str | None = None
    recall_transcript_provider: str = "soniox_async"   # the loser of the Step 0 language test swaps in here
    recall_transcript_model: str = "stt-async-v6"
    # The lane is decided by which notetaker address was invited, before a word is read. A calendar
    # that is neither of these is skipped: there is no default lane.
    recall_team_calendar_id: str | None = None
    recall_founder_calendar_id: str | None = None
    # Identical in both lanes on purpose: a bot called "Founder notetaker" would announce what kind
    # of meeting it is to everyone in the participant list.
    meeting_bot_name: str = "Ops Brain Notetaker"

    # Soniox, used directly for recordings made in a room. The Recall path does NOT use this key --
    # there the Soniox credential lives in Recall's dashboard and Recall runs the job.
    soniox_api_key: str | None = None
    soniox_base_url: str = "https://api.soniox.com"
    soniox_model: str = "stt-async-v6"
    soniox_callback_secret: str | None = None   # shared secret Soniox echoes back on its webhook
    # Mixed Gujarati/Hindi/English is the normal case here, so hint all three rather than letting
    # detection settle on one and mangle the switches.
    meeting_language_hints: CsvStr = ("en", "hi", "gu")
    # Which Slack channels accept a dropped recording, and into which lane. Same structural rule as
    # the invited address: the channel decides, never the content. Unlisted channels are ignored.
    meeting_upload_channels: CsvStr = ()
    founder_meeting_upload_channels: CsvStr = ()

    playbook_api_token: str | None = None
    # Playbook's routes are org-scoped (/v1/{org}/assets), and a "space" is a board id. Both board
    # ids come from GET /v1/{org}/boards -- scripts/check_playbook.py lists them.
    playbook_org: str | None = None              # the org slug, e.g. "justsortd"
    playbook_team_board: str | None = None
    playbook_founder_board: str | None = None    # must not be reachable with the team credential
    playbook_base_url: str = "https://api.playbook.com"

    # Where Recall and Soniox send their webhooks: the doorbell's public origin, no trailing slash.
    public_base_url: str | None = None

    timezone: str = "Asia/Kolkata"
    # Default working hours (Hub/PRD assumption): Mon-Sat 09:30-18:30 IST
    work_start: str = "09:30"
    work_end: str = "18:30"
    work_days: CsvInt = (0, 1, 2, 3, 4, 5)  # Monday=0 ... Saturday=5


    @field_validator("founder_slack_ids", "meeting_language_hints", "meeting_upload_channels",
                     "founder_meeting_upload_channels", "work_days", mode="before")
    @classmethod
    def _csv(cls, v: Any) -> Any:
        """Accept "a,b", a JSON array, or an empty string meaning none at all.

        An empty value has to mean "unset", not "invalid". A scheduled run that names a secret
        nobody has set would otherwise die at import with a parse error, which reads as a code
        fault and is nothing of the kind.
        """
        if not isinstance(v, str):
            return v
        v = v.strip()
        if not v:
            return ()
        if v[0] in "[(":                       # a JSON array, the format pydantic used to demand
            return tuple(json.loads(v))
        return tuple(part.strip() for part in v.split(",") if part.strip())

    @property
    def direct_url(self) -> str:
        return self.database_url_unpooled or self.database_url

    @property
    def founder_direct_url(self) -> str | None:
        return self.founder_database_url_unpooled or self.founder_database_url

    @property
    def founder_configured(self) -> bool:
        """Every piece present. Missing approvers counts as not configured: see core/lane.py."""
        return all((self.founder_database_url, self.notion_founder_pat, self.notion_founder_tasks_ds,
                    self.notion_founder_projects_ds, self.notion_founder_meetings_ds,
                    self.founder_slack_ids))

    @property
    def recall_base_url(self) -> str:
        return f"https://{self.recall_region}.recall.ai/api"

    def lane_for_calendar(self, calendar_id: str | None) -> str | None:
        """Which lane a calendar's meetings belong to, or None for a calendar we do not know.

        None means skip. There is deliberately no default: a calendar nobody mapped is far more
        likely to be a mistake than a team meeting, and guessing "team" for a founder calendar is
        the one error this whole design exists to prevent.
        """
        from core.lane import FOUNDER, TEAM  # noqa: PLC0415  core.lane pulls in psycopg; settings must stay light

        if calendar_id and calendar_id == self.recall_founder_calendar_id:
            return FOUNDER
        if calendar_id and calendar_id == self.recall_team_calendar_id:
            return TEAM
        return None

    def lane_for_upload_channel(self, channel_id: str | None) -> str | None:
        """Which lane a recording dropped in a Slack channel belongs to, or None to ignore it.

        Founder channels are checked first, so a channel listed in both resolves to the lane that
        keeps it quieter rather than the one that spreads it.
        """
        from core.lane import FOUNDER, TEAM  # noqa: PLC0415

        if channel_id and channel_id in self.founder_meeting_upload_channels:
            return FOUNDER
        if channel_id and channel_id in self.meeting_upload_channels:
            return TEAM
        return None


@lru_cache
def get_settings() -> Settings:
    return Settings()
