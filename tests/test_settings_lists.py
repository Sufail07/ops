"""The list-shaped settings, which took a scheduled run down once already.

GitHub Actions substitutes a secret the repository does not have as an EMPTY STRING rather than
leaving the variable unset. So a workflow that merely names FOUNDER_SLACK_IDS -- without the
founder lane being configured at all -- used to kill the process at import:

    SettingsError: error parsing value for field "founder_slack_ids" from source "EnvSettingsSource"

pydantic-settings JSON-decodes complex types inside the env source, before any validator runs, so
this could not be fixed with a field_validator alone. These tests pin both halves: empty means
none, and the comma form a person would actually type is accepted.
"""
import pytest

from core.settings import Settings

LIST_FIELDS = ["founder_slack_ids", "meeting_language_hints", "meeting_upload_channels",
               "founder_meeting_upload_channels", "work_days"]


def load(**env):
    """Settings built from env alone -- never the developer's .env, which would mask the bug."""
    return Settings(_env_file=None, database_url="postgresql://u:p@localhost/db", **env)


@pytest.mark.parametrize("field", LIST_FIELDS)
def test_an_unset_github_secret_means_none_not_a_crash(field, monkeypatch):
    """The exact Actions failure: every one of these is named by a workflow, and any of them
    arriving empty used to take the whole run down before a single line of work happened."""
    monkeypatch.setenv(field.upper(), "")
    assert getattr(load(), field) == ()


@pytest.mark.parametrize("field", LIST_FIELDS)
def test_whitespace_is_also_empty(field, monkeypatch):
    monkeypatch.setenv(field.upper(), "   ")
    assert getattr(load(), field) == ()


def test_the_comma_form_a_person_would_type_is_accepted(monkeypatch):
    """This was a parse error too. Requiring JSON in an env var is a trap worth closing."""
    monkeypatch.setenv("FOUNDER_SLACK_IDS", "U111, U222 ,U333")
    assert load().founder_slack_ids == ("U111", "U222", "U333")


def test_json_still_works_for_anyone_who_already_wrote_it(monkeypatch):
    monkeypatch.setenv("MEETING_UPLOAD_CHANNELS", '["C1","C2"]')
    assert load().meeting_upload_channels == ("C1", "C2")


def test_ints_are_still_ints(monkeypatch):
    """work_days is compared against date.weekday(); strings would never match and every day
    would quietly look like a non-working one."""
    monkeypatch.setenv("WORK_DAYS", "0,1,2")
    assert load().work_days == (0, 1, 2)


def test_defaults_survive_when_nothing_is_set():
    s = load()
    assert s.meeting_language_hints == ("en", "hi", "gu")
    assert s.work_days == (0, 1, 2, 3, 4, 5)


def test_an_empty_founder_id_does_not_switch_the_lane_on(monkeypatch):
    """The safety consequence. founder_configured gates a whole confidential lane, and an empty
    string must not read as 'present'."""
    monkeypatch.setenv("FOUNDER_SLACK_IDS", "")
    assert load().founder_configured is False
