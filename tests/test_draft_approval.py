"""Approval in Notion: a task is born as a draft and a person promotes it there.

The property that used to hold was simple -- nothing reached Notion until somebody approved it.
That is gone on purpose, and these tests pin what replaces it:

  a draft is invisible to the engine        (not ranked, chased, alerted on, or written back to)
  a rejected task is not a finished one     (Archived maps to done; Rejected must not)
  a dependency on a draft is dropped        (or the graph gets an edge to a node nobody built)
  approving promotes, never duplicates      (the page already exists)

The third is the subtle one. Approve a task whose blocker is still a draft and, without the fix
in sync_notion, TaskGraph is handed an edge pointing at a task that was never constructed.
"""
from datetime import date

import pytest

from core.graph.engine import TaskGraph
from core.notion import mapping as m

TODAY = date(2026, 12, 1)
# Mirrors the live workspace: Archived maps to done, which is exactly why Rejected has to be a
# separate option rather than a reuse of it.
DRAFT_SCHEMA = {"tasks": {"status_draft": "Draft", "status_rejected": "Rejected",
                          "ignored_statuses": ["Draft", "Rejected"], "meeting": "Meeting",
                          "owner_text": "Owner (text)",
                          "status_map": {"To do": "todo", "Doing": "doing",
                                         "Done": "done", "Archived": "done"}}}


@pytest.fixture
def drafts():
    """The workspace schema with drafts switched on, restored afterwards."""
    m.load_properties(DRAFT_SCHEMA)
    yield
    m.load_properties()


def page(pid: str, title: str, status: str, depends: list[str] = ()) -> dict:
    return {"id": pid, "last_edited_time": "2026-12-01T09:00:00.000Z", "properties": {
        m.T_TITLE: {"type": "title", "title": [{"plain_text": title}]},
        m.T_STATUS: {"type": "status", "status": {"name": status}},
        m.T_DEPENDS: {"type": "relation", "relation": [{"id": d} for d in depends]},
    }}


# ----- the filter --------------------------------------------------------------------------
@pytest.mark.parametrize("status", ["Draft", "Rejected", "draft", "  DRAFT  "])
def test_a_task_not_in_the_plan_never_becomes_a_task(drafts, status):
    """Case and padding included: these come from a Notion UI people type into."""
    assert m.map_task(page("p1", "Write the spec", status), set(), {"p1"}, []) is None


def test_a_live_task_still_maps(drafts):
    t = m.map_task(page("p1", "Write the spec", "To do"), set(), {"p1"}, [])
    assert t is not None and t.title == "Write the spec"


def test_the_skip_is_silent(drafts):
    """A board full of drafts is the normal state, not a data problem to report every poll."""
    warnings: list[str] = []
    m.map_task(page("p1", "Write the spec", "Draft"), set(), {"p1"}, warnings)
    assert warnings == []


def test_an_unknown_status_still_warns(drafts):
    """The ignore list must not swallow a genuine mistake -- a typo'd status is still a problem."""
    warnings: list[str] = []
    t = m.map_task(page("p1", "Write the spec", "Drsft"), set(), {"p1"}, warnings)
    assert t is not None and warnings, "a status nobody configured should be reported"


def test_is_ignored_and_map_task_agree(drafts):
    """sync_notion uses is_ignored to decide which ids a dependency may point at. If the two
    disagreed, an approved task could keep an edge to a draft."""
    for status in ("Draft", "Rejected", "To do", "Done"):
        p = page("p1", "x", status)
        assert m.is_ignored(p) is (m.map_task(p, set(), {"p1"}, []) is None)


# ----- the dangling-dependency trap --------------------------------------------------------
def test_a_dependency_on_a_draft_is_dropped_not_dangling(drafts):
    """t6 is approved; its blocker t5 is still a draft. The edge must not survive."""
    pages = [page("t5", "Review the output", "Draft"),
             page("t6", "Ask the team to start", "To do", depends=["t5"])]
    live = {p["id"] for p in pages if not m.is_ignored(p)}
    assert live == {"t6"}, "the draft must be out of the live set"

    tasks = [t for p in pages if (t := m.map_task(p, set(), live, []))]
    assert [t.id for t in tasks] == ["t6"]
    assert tasks[0].depends_on == (), "an edge to a task nobody built"
    TaskGraph(tasks, []).analyze(TODAY)      # would raise if the edge had survived


def test_the_edge_comes_back_once_the_blocker_is_approved(drafts):
    pages = [page("t5", "Review the output", "To do"),
             page("t6", "Ask the team to start", "To do", depends=["t5"])]
    live = {p["id"] for p in pages if not m.is_ignored(p)}
    tasks = [t for p in pages if (t := m.map_task(p, set(), live, []))]
    assert dict((t.id, t.depends_on) for t in tasks)["t6"] == ("t5",)


# ----- rejection is not completion ---------------------------------------------------------
def test_rejected_is_not_counted_as_done(drafts):
    """The reason Rejected exists at all. status_map sends Archived to `done`, so rejecting by
    archiving would report the work finished and count it toward goal health as a success."""
    from core.models import Status
    assert m.STATUS_MAP.get("archived") is Status.DONE, "Archived still means finished work"
    assert "archived" not in m.IGNORED_STATUSES
    assert "rejected" in m.IGNORED_STATUSES
    # the distinction that matters: one is counted as done, the other is not counted at all
    assert m.map_task(page("p2", "Finished thing", "Archived"), set(), {"p2"}, []).status is Status.DONE
    assert m.map_task(page("p1", "Dropped idea", "Rejected"), set(), {"p1"}, []) is None


# ----- the page payload --------------------------------------------------------------------
def test_a_draft_task_points_back_at_its_meeting(drafts):
    """This relation is the entire mechanism: it is what puts the task in the meeting page's
    Action items tab. Without it the task exists and nobody finds it."""
    from core.notion import tasks as T
    props = T.task_props({"local_id": "t1", "title": "Do the thing", "owner": None},
                         [], status="Draft", note="n", meeting_page_id="mtg-1")
    assert props[m.T_MEETING] == {"relation": [{"id": "mtg-1"}]}
    assert props[m.T_STATUS] == {"status": {"name": "Draft"}}


def test_an_owner_who_is_not_a_notion_user_keeps_their_name(drafts):
    """Most of this team has no Notion account. Dropping the name would lose who was meant to do
    it -- the task would arrive with no assignee and no record of the intent."""
    from core.notion import tasks as T
    props = T.task_props({"local_id": "t1", "title": "Do the thing", "owner": "Sufail"},
                         [], status="Draft", note="n")
    assert props[m.T_OWNER_TEXT]["rich_text"][0]["text"]["content"] == "Sufail"
    assert m.T_ASSIGNEE not in props


def test_a_real_notion_user_is_assigned(drafts):
    from core.models import Person
    from core.notion import tasks as T
    who = Person("400d872b-594c-814c-a3ad-000240a92e33", "Bhargav")
    props = T.task_props({"local_id": "t1", "title": "Do the thing", "owner": "Bhargav"},
                         [who], status="Draft", note="n")
    assert props[m.T_ASSIGNEE] == {"people": [{"id": who.id}]}
    assert m.T_OWNER_TEXT not in props


def test_absent_columns_are_dropped_rather_than_sent(drafts):
    """A workspace without the meeting relation must still get its tasks, not a 400."""
    m.load_properties({"tasks": {**DRAFT_SCHEMA["tasks"], "meeting": None, "owner_text": None}})
    from core.notion import tasks as T
    props = T.task_props({"local_id": "t1", "title": "x", "owner": "Nobody Known"},
                         [], status="Draft", note="n", meeting_page_id="mtg-1")
    assert None not in props and all(k for k in props)


# ----- a printed notice is not a sent one --------------------------------------------------
def test_a_notifier_that_only_prints_does_not_mark_the_notice_sent(db, drafts):
    """The footgun this closes. A run with no Slack token falls back to printing, and printing
    'succeeds' exactly like posting -- so the notice was marked delivered and then became
    invisible to the sweep whose entire job is retrying it. Nobody told, nothing to find.
    """
    from core.notifier import ConsoleNotifier, MemoryNotifier
    import core.services as services

    db.save_proposals("mtg-quiet", [{"local_id": "t1", "title": "Do it", "meeting_title": "Weekly"}])
    assert len(db.unposted_cards(0)) == 1

    services.sweep(db, ConsoleNotifier(), grace_seconds=0)
    assert len(db.unposted_cards(0)) == 1, "a printed notice must stay claimable"

    services.sweep(db, MemoryNotifier(), grace_seconds=0)
    assert db.unposted_cards(0) == [], "a delivered notice should not be offered again"
