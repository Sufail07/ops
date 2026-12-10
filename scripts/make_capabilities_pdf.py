"""Builds docs/ops-brain-capabilities.pdf: how the system works today, for somebody else.

  python scripts/make_capabilities_pdf.py

Pages: 1 what it does | 2 the flow end to end | 3 the moving parts
       4 how a task gets approved | 5 what is proven safe | 6 what it still needs

The status PDF answers "how far along are we" against the original plan. The parts PDF answers
"what is this made of" for whoever maintains it. This one answers "how does it work, and what can
it do", for a reader who was in none of the conversations and does not want the vocabulary.

Every number on pages 1 and 5 is something that happened, with the count or timing it produced --
not something the code looks like it should do.

House style is imported from make_status_pdf so the set reads as one document.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from reportlab.lib import colors                                    # noqa: E402
from reportlab.lib.pagesizes import A4                              # noqa: E402
from reportlab.pdfgen import canvas                                 # noqa: E402

import make_status_pdf as st                                        # noqa: E402
from make_status_pdf import (BODY, BODY_B, CW, DONE, DONE_S, INK, LINE, M, MUTED,  # noqa: E402
                             NOTE_BG, PAPER, WIRE, WIRE_S,
                             arrow, bullets, box, heading, para, table)

W, H = A4
OUT = Path(__file__).resolve().parents[1] / "docs" / "ops-brain-capabilities.pdf"
TOTAL = 6
DATE = "10 December 2026"
SUITE = 314          # pytest -q, not remembered
FOOT = 62


def chrome(c, n, title, subtitle):
    """The shared header/footer, relabelled for this document."""
    c.setFillColor(INK)
    c.rect(0, H - 40, W, 40, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont(BODY_B, 9)
    c.drawString(M, H - 25, "OPS BRAIN  ·  HOW IT WORKS")
    c.setFont(BODY, 8.6)
    c.drawRightString(W - M, H - 25, f"CURRENT AS OF {DATE.upper()}")
    c.setFillColor(INK)
    c.setFont(BODY_B, 22)
    c.drawString(M, H - 76, title)
    c.setFillColor(MUTED)
    c.setFont(BODY, 10)
    c.drawString(M, H - 92, subtitle)
    c.setFont(BODY, 8.2)
    c.drawCentredString(W / 2, 30, f"{n} / {TOTAL}")
    c.setStrokeColor(LINE)
    c.setLineWidth(0.6)
    c.line(M, 44, W - M, 44)


def note(c, y, text, h=46):
    """A callout, pinned to the foot of the page rather than left wherever the flow ended. The
    pages differ in length by a couple of hundred points, and a box floating mid-page reads as a
    page that stopped early rather than one that finished."""
    top = FOOT + h if y > FOOT + h + 40 else max(y, FOOT + h)
    c.setFillColor(NOTE_BG)
    c.setStrokeColor(WIRE_S)
    c.setLineWidth(0.8)
    c.roundRect(M, top - h, CW, h, 5, fill=1, stroke=1)
    para(c, text, M + 12, top - 11, CW - 24, "small")
    return h


# ----- page 1 -------------------------------------------------------------------------------
def page1(c):
    chrome(c, 1, "What it does", "A meeting becomes tracked work, without anybody typing it up")
    y = H - 122

    y -= para(c, "Decisions get made in meetings and then leak away. Somebody has to remember what "
                 "was agreed, write it down, work out who owns it, and chase it. Ops Brain does "
                 "the writing down and the chasing. People keep the deciding.", M, y, CW) + 16

    y -= heading(c, "What happened on a real meeting", M, y)
    y -= para(c, "A forty-one minute call between two people, recorded and transcribed into 36,000 "
                 "characters of English and Hindi mixed inside single sentences.", M, y, CW) + 12

    rows = [["", "Result"],
            ["Meeting ended → tasks proposed", "3 minutes 49 seconds, nobody involved"],
            ["Tasks found", "14, each quoting the sentence it came from"],
            ["Owners worked out", "12 of the 14, from who was speaking"],
            ["Dates understood", "“today” and “tomorrow” became real dates"],
            ["Order worked out", "a five-task chain nobody typed"],
            ["Invented", "nothing — no owner, date or project that was not said"]]
    y -= table(c, rows, [200, 311], M, y) + 16

    y -= heading(c, "The ordering is the part worth noticing", M, y)
    y -= para(c, "It did not just list fourteen tasks. It worked out that the Slack change depends "
                 "on the Notion work, that the review depends on the re-run, and that the team "
                 "rollout depends on the review. That chain is what lets the system say "
                 "<i>this one slipping means that one misses its date</i> — which is the "
                 "whole reason for tracking any of it.", M, y, CW) + 14

    note(c, y, "<b>Capture works and is proven. Chasing is built but under-fed.</b> The half that "
               "ranks work and warns people is tested and running, but it is reasoning about a "
               "board with no projects on it and one person linked to Slack. Page 6 is what it "
               "needs.")


# ----- page 2 -------------------------------------------------------------------------------
def page2(c):
    chrome(c, 2, "The flow, end to end", "Every arrow below has run on a real meeting")
    y = H - 126
    bh, gap = 38, 12

    def step(yy, title, body, fill, stroke):
        box(c, M, yy - bh, CW, bh, [title, body], fill, stroke, fs=8.5)
        arrow(c, W / 2, yy - bh, W / 2, yy - bh - gap)
        return bh + gap

    y -= step(y, "1.  The meeting is recorded",
              "A notetaker joins the call when it is invited, or somebody drops a phone recording "
              "into Slack.", PAPER, LINE)
    y -= step(y, "2.  The doorbell takes the message",
              "Checks it genuinely came from the recorder, writes one row, and wakes the reader. "
              "It can write that row and read nothing at all.", DONE, DONE_S)
    y -= step(y, "3.  The reader turns talk into proposals",
              "The only step that needs a language model. Produces a summary, the decisions, and "
              "the tasks — each quoting the sentence behind it.", DONE, DONE_S)
    y -= step(y, "4.  It lands in Notion",
              "Summary and transcript on the meeting page. Tasks in the task database as drafts, "
              "linked back, so they appear under that meeting's Action items.", DONE, DONE_S)
    y -= step(y, "5.  Slack says it is ready",
              "One line and a link. Not a decision — the decision happens on the page.",
              DONE, DONE_S)
    y -= step(y, "6.  A person approves, in Notion",
              "Move a task out of Draft and it becomes real work. Move it to Rejected and it is "
              "gone. Nothing is tracked until somebody does this.", DONE, DONE_S)

    box(c, M, y - bh, CW, bh,
        ["7.  From then on it is watched, every half hour",
         "Re-reads the board, works out what is late and what that puts at risk, and tells the "
         "people affected."], WIRE, WIRE_S, fs=8.5)
    y -= bh + 12

    note(c, y, "<b>Steps 1 to 5 take about four minutes and involve nobody.</b> Step 6 is the only "
               "human one, and it is deliberately unavoidable: the system proposes, it never "
               "decides.", h=40)


# ----- page 3 -------------------------------------------------------------------------------
def page3(c):
    chrome(c, 3, "The moving parts", "What each piece is handed, and what it hands on")
    y = H - 124

    rows = [["Part", "Receives", "Sends"],
            ["Recording service", "A request to join a meeting, tagged with which side of the "
             "business it belongs to",
             "A message when the recording and the transcript are ready; the transcript itself "
             "when asked"],
            ["Transcription", "The audio", "The words back, with who said them"],
            ["Doorbell", "Messages from the recorder, and every Slack button press",
             "One row to the database, and a nudge that wakes the reader"],
            ["Reader", "A nudge, then the transcript",
             "The meeting page, the summary, the draft tasks, and one Slack notice"],
            ["Watcher", "Nothing — it runs on a clock",
             "Warnings to whoever is affected, a morning summary, and projected finish dates back "
             "onto the board"],
            ["Notion", "Meeting pages and draft tasks",
             "It is the source of truth; everything is read back from it"],
            ["Database", "Everything, as it happens",
             "The queue, the cached board, and a permanent record of every decision"]]
    y -= table(c, rows, [96, 190, 225], M, y) + 16

    y -= heading(c, "Two ideas hold it together", M, y)
    y -= bullets(c, [
        "<b>The part facing the internet is deliberately stupid.</b> It checks a signature, writes "
        "one row, and wakes something. Every permission check happens later, somewhere that cannot "
        "be reached from outside at all.",
        "<b>Only one step needs intelligence.</b> Turning speech into tasks needs a language "
        "model. Working out what is late, what that delays and who to tell is arithmetic — "
        "the same inputs always give the same answer, and the tests hold it to that.",
    ], M + 2, y, CW - 4) + 14

    note(c, y, "<b>Confidential meetings are kept apart by construction, not by a setting.</b> "
               "They use a different key, a different database and a different audience, decided "
               "before anybody speaks. One routed wrongly finds nothing rather than landing on the "
               "team's board.")


# ----- page 4 -------------------------------------------------------------------------------
def page4(c):
    chrome(c, 4, "How a task gets approved", "On the board, where people already are")
    y = H - 124

    y -= para(c, "Every task the system proposes arrives as a <b>Draft</b>, linked to the meeting "
                 "it came from, so it appears under that meeting's Action items. A draft is "
                 "invisible to everything else: not ranked, not chased, not counted, and nobody "
                 "is warned about it.", M, y, CW) + 14

    rows = [["You do this", "And then"],
            ["Move it out of Draft", "It becomes real work. Within half an hour it is ranked, "
             "watched, and chased if it starts slipping."],
            ["Move it to Rejected", "It is ignored entirely — not chased, and not counted as "
             "something that got done."],
            ["Leave it alone", "Nothing happens. A draft can sit there forever and costs nothing."]]
    y -= table(c, rows, [146, 365], M, y) + 16

    y -= heading(c, "Why Rejected is its own thing, and not Archived", M, y)
    y -= para(c, "Archived already means <i>finished</i>. Throwing a task away by archiving it "
                 "would tell the system the work was completed, and it would count toward the "
                 "project looking healthy. Rejected has to mean <i>never mind</i>, not <i>done</i>.",
             M, y, CW) + 14

    y -= heading(c, "What this traded away", M, y)
    y -= bullets(c, [
        "<b>Anyone who can edit the board can approve.</b> A Slack button knew who pressed it and "
        "could be limited to leads. A status change is just an edit, and Notion will not police "
        "who makes it.",
        "<b>Approval is noticed within half an hour rather than instantly.</b> Notion cannot call "
        "us back yet, so the half-hourly sweep is what spots it.",
    ], M + 2, y, CW - 4) + 14

    note(c, y, "<b>The trade was deliberate.</b> Review now happens where people already work "
               "instead of in a chat window they have to go and find. The cost is that the board "
               "carries unreviewed suggestions — which is why drafts are hidden from the "
               "default view and ignored by everything until somebody promotes one.", h=52)


# ----- page 5 -------------------------------------------------------------------------------
def page5(c):
    chrome(c, 5, "What is proven safe", "Each one was tested by trying to break it")
    y = H - 124

    rows = [["Guarantee", "How it was proven"],
            ["The internet-facing piece cannot read your data",
             "Connected with its credential and tried to read tasks, people, proposals and its own "
             "table. Every one refused. It can add two kinds of row and nothing else."],
            ["The history cannot be rewritten",
             "Tried to delete an entry from the record using the database owner's own credential. "
             "Refused."],
            ["A stranger cannot change anything",
             "An unrecognised account pressed Approve on six live proposals. Nothing changed, and "
             "it was told why."],
            ["Nothing is ever half-done",
             "When Notion failed midway through a batch, every task not created was reopened. "
             "Seen during a real failure, not a simulated one."],
            ["Confidential work cannot leak",
             "Separate key, separate database, separate audience, decided before a word is said."],
            ["A meeting is never read twice",
             "Reading is written into the permanent record, so a retry cannot duplicate the tasks."],
            ["Nothing becomes real work unreviewed",
             "Everything arrives as a draft. The system proposes; a person decides."]]
    y -= table(c, rows, [158, 353], M, y) + 16

    y -= para(c, f"<b>{SUITE} automated tests</b> cover the scheduling maths, the ranking, both "
                 "sides of the business, the database, the doorbell and the meeting pipeline. The "
                 "doorbell has a further 31 of its own, covering the signature checks for three "
                 "different services.", M, y, CW) + 14

    note(c, y, "<b>One defect was found in use rather than in testing.</b> Deciding a single "
               "proposal used to wipe the rest of the list off the screen in Slack. A person hit "
               "it with fourteen real proposals; it was fixed the same day, with a test that "
               "fails against the old code.", h=46)


# ----- page 6 -------------------------------------------------------------------------------
def page6(c):
    chrome(c, 6, "What it still needs", "None of this stops it working — it is about it being useful")
    y = H - 124

    y -= heading(c, "1.  Projects on the board  ·  by far the biggest one", M, y, size=12)
    y -= para(c, "There are no projects yet, so no task has anything to be late <i>for</i>. "
                 "Everything comes out flagged, nothing can be weighed against anything else, and "
                 "the half of the system that decides what matters most has nothing to work with. "
                 "Adding real projects with target dates switches it on.", M, y, CW) + 14

    y -= heading(c, "2.  People linked to Slack", M, y, size=12)
    y -= para(c, "One person of ten is linked, so every warning goes to the lead instead of to "
                 "whoever the work belongs to. Three names need tidying first — two carry "
                 "stray characters and one person is in there twice — because matching is by "
                 "exact name and will otherwise match nothing, silently.", M, y, CW) + 14

    y -= heading(c, "3.  Somewhere to show the reasoning", M, y, size=12)
    y -= para(c, "The system works out a priority, a risk level and a plain-English reason for "
                 "every task. The board has columns for none of them, so three of the four are "
                 "calculated and then thrown away.", M, y, CW) + 14

    y -= heading(c, "4.  Access to the real workspace", M, y, size=12)
    y -= para(c, "All of the above runs against a sandbox copy. Pointing it at the real databases "
                 "needs a workspace owner to grant it — nobody on the project can do that "
                 "for themselves.", M, y, CW) + 14

    y -= heading(c, "Not yet tested", M, y, size=12)
    y -= bullets(c, [
        "A phone recording dropped into Slack — built, never run end to end.",
        "Whether the transcription handles Gujarati as well as it handles Hindi.",
    ], M + 2, y, CW - 4) + 14

    note(c, y, "<b>The honest summary.</b> Getting decisions out of meetings works, and is proven "
               "on real ones. Chasing them is built and tested, but waiting on two things that are "
               "data entry rather than engineering: real projects, and people linked to their "
               "accounts. Neither needs a developer.", h=46)


def build():
    st.TOTAL_PAGES = TOTAL           # page_chrome in the shared module reads this at call time
    OUT.parent.mkdir(exist_ok=True)
    c = canvas.Canvas(str(OUT), pagesize=A4)
    c.setTitle("Ops Brain: how it works")
    c.setAuthor("Ops Brain")
    c.setSubject("How the system works today, and what it still needs")
    for fn in (page1, page2, page3, page4, page5, page6):
        fn(c)
        c.showPage()
    c.save()


if __name__ == "__main__":
    build()
    print(f"wrote {OUT} ({TOTAL} pages)")
