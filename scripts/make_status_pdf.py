"""Builds docs/ops-brain-status.pdf: what is built, what is left, and what to test.

  python scripts/make_status_pdf.py

Pages: 1 where we are | 2 the whole system | 3 what was built | 4 the founder wall
       5 how it runs with no server | 6 what needs connecting | 7 how we prove it works
       8 what is left to build | 9 the order of work | 10 deliberately not now
       11 decisions and risks

Written for a non-technical reader. Reuses the house style of ops-brain-evolution-plan.pdf.

v2 folds in everything still outstanding: the meeting recorder broken down piece by piece, the
lane defect found at scripts/tick.py:61, and the two Notion permission findings -- that teamspace
visibility is a separate system from integration access, and that a workspace owner sits inside
every boundary on every plan.
"""
import math
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Table, TableStyle

OUT = Path(__file__).resolve().parents[1] / "docs" / "ops-brain-status.pdf"

BODY, BODY_B, BODY_I, MONO = "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Courier"


def _register_fonts():
    global BODY, BODY_B, BODY_I, MONO
    candidates = [
        (Path("/usr/share/fonts/truetype/dejavu"), "DejaVuSansCondensed.ttf",
         "DejaVuSansCondensed-Bold.ttf", "DejaVuSansCondensed-Oblique.ttf", "DejaVuSansMono.ttf"),
        (Path(r"C:\Windows\Fonts"), "arial.ttf", "arialbd.ttf", "ariali.ttf", "consola.ttf"),
    ]
    for d, normal, bold, italic, mono in candidates:
        if not (d / normal).exists():
            continue
        pdfmetrics.registerFont(TTFont("Body", str(d / normal)))
        pdfmetrics.registerFont(TTFont("Body-Bold", str(d / bold)))
        pdfmetrics.registerFont(TTFont("Body-Italic", str(d / italic)))
        pdfmetrics.registerFont(TTFont("Mono", str(d / mono) if (d / mono).exists() else str(d / normal)))
        pdfmetrics.registerFontFamily("Body", normal="Body", bold="Body-Bold",
                                      italic="Body-Italic", boldItalic="Body-Bold")
        BODY, BODY_B, BODY_I, MONO = "Body", "Body-Bold", "Body-Italic", "Mono"
        return


_register_fonts()

W, H = A4
M = 42
CW = W - 2 * M
TOP = H - 112
TOTAL_PAGES = 11

INK = colors.HexColor("#1f2937")
MUTED = colors.HexColor("#667085")
ACCENT = colors.HexColor("#1d4ed8")
LINE = colors.HexColor("#d5dbe5")
PAPER = colors.HexColor("#f7f9fc")
DONE, DONE_S = colors.HexColor("#e2f2e7"), colors.HexColor("#5fa271")      # built and tested
WIRE, WIRE_S = colors.HexColor("#fde9c2"), colors.HexColor("#d49a2a")      # needs connecting
TODO, TODO_S = colors.HexColor("#e9ecf2"), colors.HexColor("#98a2b3")      # not started
PRIV, PRIV_S = colors.HexColor("#ede9fe"), colors.HexColor("#7c3aed")      # founders only
NEW, NEW_S = colors.HexColor("#fce7f3"), colors.HexColor("#db2777")
NOTE_BG = colors.HexColor("#fff8e8")
RISKC = colors.HexColor("#d49a2a")
LATEC = colors.HexColor("#c0392b")
OKC = colors.HexColor("#5fa271")

S = {
    "body": ParagraphStyle("body", fontName=BODY, fontSize=9.6, leading=14.2, textColor=INK),
    "small": ParagraphStyle("small", fontName=BODY, fontSize=8.6, leading=12.4, textColor=INK),
    "bullet": ParagraphStyle("bullet", fontName=BODY, fontSize=9.4, leading=13.6, textColor=INK,
                             leftIndent=11, bulletIndent=1),
    "sbullet": ParagraphStyle("sbullet", fontName=BODY, fontSize=8.6, leading=12.4, textColor=INK,
                              leftIndent=11, bulletIndent=1),
    "cell": ParagraphStyle("cell", fontName=BODY, fontSize=8.6, leading=12, textColor=INK),
    "cellb": ParagraphStyle("cellb", fontName=BODY_B, fontSize=8.6, leading=12, textColor=INK),
}


def para(c, text, x, ytop, w, style="body") -> float:
    p = Paragraph(text, S[style])
    _, h = p.wrap(w, 10_000)
    p.drawOn(c, x, ytop - h)
    return h


def bullets(c, items, x, ytop, w, gap=5, style="bullet") -> float:
    y = ytop
    for t in items:
        p = Paragraph(t, S[style], bulletText="\u2022")
        _, h = p.wrap(w, 10_000)
        p.drawOn(c, x, y - h)
        y -= h + gap
    return ytop - y


def heading(c, text, x, y, size=13, color=ACCENT) -> float:
    c.setFillColor(color)
    c.setFont(BODY_B, size)
    c.drawString(x, y - size, text)
    return size + 8


def page_chrome(c, n, title, subtitle):
    c.setFillColor(INK)
    c.rect(0, H - 40, W, 40, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont(BODY_B, 9)
    c.drawString(M, H - 25, "OPS BRAIN  \u00b7  BUILD STATUS")
    c.setFont(BODY, 8.6)
    c.drawRightString(W - M, H - 25, "STATUS v2  \u00b7  5 Dec 2026")
    c.setFillColor(INK)
    c.setFont(BODY_B, 22)
    c.drawString(M, H - 76, title)
    c.setFillColor(MUTED)
    c.setFont(BODY, 10)
    c.drawString(M, H - 92, subtitle)
    c.setFont(BODY, 8.2)
    c.drawCentredString(W / 2, 30, f"{n} / {TOTAL_PAGES}")
    c.setStrokeColor(LINE)
    c.setLineWidth(0.6)
    c.line(M, 44, W - M, 44)


def box(c, x, ybot, w, h, lines, fill, stroke, fs=8.4, bold_first=True, r=5):
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.setLineWidth(0.9)
    c.roundRect(x, ybot, w, h, r, fill=1, stroke=1)
    c.setFillColor(INK)
    lead = fs * 1.28
    y = ybot + h / 2 + (len(lines) - 1) * lead / 2 - fs * 0.33
    for i, ln in enumerate(lines):
        c.setFont(BODY_B if (i == 0 and bold_first) else BODY, fs)
        c.drawCentredString(x + w / 2, y - i * lead, ln)


def arrow(c, x1, y1, x2, y2, both=False, color=MUTED, width=1.1):
    c.setStrokeColor(color)
    c.setFillColor(color)
    c.setLineWidth(width)
    c.line(x1, y1, x2, y2)
    ang = math.atan2(y2 - y1, x2 - x1)

    def head(x, y, a):
        s = 4.4
        p = c.beginPath()
        p.moveTo(x, y)
        p.lineTo(x - s * math.cos(a - 0.45), y - s * math.sin(a - 0.45))
        p.lineTo(x - s * math.cos(a + 0.45), y - s * math.sin(a + 0.45))
        p.close()
        c.drawPath(p, fill=1, stroke=0)
    head(x2, y2, ang)
    if both:
        head(x1, y1, ang + math.pi)


def card(c, x, ytop, w, h, fill=PAPER, stroke=LINE):
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.setLineWidth(0.8)
    c.roundRect(x, ytop - h, w, h, 6, fill=1, stroke=1)


def legend(c, x, y, items, gap=118):
    for i, (f, s_, t) in enumerate(items):
        c.setFillColor(f)
        c.setStrokeColor(s_)
        c.setLineWidth(0.8)
        c.rect(x + i * gap, y, 10, 7, fill=1, stroke=1)
        c.setFillColor(MUTED)
        c.setFont(BODY, 8)
        c.drawString(x + i * gap + 14, y + 0.8, t)


def table(c, rows, col_w, x, ytop, extra_styles=None) -> float:
    data = [[Paragraph(str(v), S["cellb"] if ri == 0 else S["cell"]) for v in r]
            for ri, r in enumerate(rows)]
    t = Table(data, colWidths=col_w)
    st = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 5),
          ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
          ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
          ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
          ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6ebf3"))]
    st += [("BACKGROUND", (0, i), (-1, i), PAPER) for i in range(2, len(rows), 2)]
    t.setStyle(TableStyle(st + (extra_styles or [])))
    _, h = t.wrap(sum(col_w), 10_000)
    t.drawOn(c, x, ytop - h)
    return h


def status_bar(c, x, y, w, segments, h=16):
    """segments: (count, colour, stroke, label)."""
    total = sum(s[0] for s in segments) or 1
    cx = x
    for n, fill, stroke, _ in segments:
        seg = w * n / total
        c.setFillColor(fill)
        c.setStrokeColor(stroke)
        c.setLineWidth(0.8)
        c.rect(cx, y, seg, h, fill=1, stroke=1)
        c.setFillColor(INK)
        c.setFont(BODY_B, 9)
        c.drawCentredString(cx + seg / 2, y + 4.5, str(n))
        cx += seg
    c.setFillColor(MUTED)
    c.setFont(BODY, 7.8)
    cx = x
    for n, _, _, label in segments:
        seg = w * n / total
        c.drawCentredString(cx + seg / 2, y - 11, label)
        cx += seg


# ----- page 1: where we are -----------------------------------------------------------------
def page1(c):
    page_chrome(c, 1, "Where we are",
                "The thinking was already built. This round made it speak, kept founders separate, and removed the server.")
    y = TOP - 4

    y -= heading(c, "In one paragraph", M, y)
    y -= para(c, "Ops Brain could already read a meeting note, work out what blocks what, rank everything against the "
                 "goals, and notice when something slips. What it could not do was <b>tell anyone</b>, keep <b>founder "
                 "conversations out of the shared database</b>, or run <b>without a server someone pays for and "
                 "patches</b>. All three are now built and tested. What is left is <b>connecting accounts</b> \u2014 Notion "
                 "pages, a Cloudflare deploy, a Slack setting \u2014 plus <b>one hour of repair</b> and <b>one remaining "
                 "feature</b>, the meeting recorder.",
             M, y, CW) + 16

    y -= heading(c, "Four things that are new", M, y)
    steps = [("Morning briefing", "each person gets their\nown ranked list at 9am", DONE, DONE_S),
             ("Founder wall", "pay and hiring cannot\nreach the shared data", PRIV, PRIV_S),
             ("No server", "runs on a schedule,\nnothing to host", DONE, DONE_S),
             ("Buttons survived", "Done / Slipping still\nwork, via a doorbell", DONE, DONE_S)]
    bw, gap = (CW - 3 * 13) / 4, 13
    bh = 46
    fy = y - bh
    for i, (t, sub, f, st_) in enumerate(steps):
        x = M + i * (bw + gap)
        box(c, x, fy, bw, bh, [t], f, st_, fs=8.6)
        for j, ln in enumerate(sub.split("\n")):
            c.setFillColor(MUTED)
            c.setFont(BODY, 7.2)
            c.drawCentredString(x + bw / 2, fy - 14 - j * 10, ln)
        if i < 3:
            arrow(c, x + bw + 1.5, fy + bh / 2, x + bw + gap - 1.5, fy + bh / 2, color=INK, width=1.2)
    y = fy - 42

    y -= heading(c, "How much is finished", M, y)
    status_bar(c, M, y - 16, CW, [(11, DONE, DONE_S, "built and tested"),
                                  (9, WIRE, WIRE_S, "accounts and settings"),
                                  (9, TODO, TODO_S, "still to build")])
    y -= 44
    y -= para(c, "Eleven pieces of work are written and covered by tests. Nine are accounts and settings that only "
                 "someone with the logins can do. Nine are still to build \u2014 one is a defect found in what is "
                 "already written (page 8), and the rest are the meeting recorder.",
             M, y, CW, "small") + 16

    y -= heading(c, "What it cost, and what it will cost", M, y)
    rows = [["", "Before this round", "Now"],
            ["Automated tests", "132", "<b>195</b> (184 Python, 11 for the doorbell)"],
            ["Server bill", "$5\u201320 a month, plus someone to watch it", "<b>$0</b> \u2014 nothing of ours runs continuously"],
            ["Who hears about a slip", "nobody, unless they opened Notion", "the owner, and whoever they are holding up"],
            ["Founder meetings", "would land in the shared task database", "a separate database, a separate key"],
    ]
    y -= table(c, rows, [120, 190, CW - 310], M, y) + 16

    card(c, M, y, CW, 96, fill=NOTE_BG, stroke=WIRE_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 18, "Two things to know before reading on")
    para(c, "<b>No person has seen any of this in Slack.</b> It is proven by tests, not by use. The first real run "
            "is also the first time we will find out whose name in Notion does not match their name in Slack \u2014 "
            "page 7 is about doing that safely. And <b>a defect has been found in the founder wall</b> since this "
            "document was first issued: the part that reads meeting notes can currently see both sides at once. "
            "It is about an hour to close, and it is page 8\u2019s first item.",
         M + 12, y - 26, CW - 24, "small")


# ----- page 2: the whole system -------------------------------------------------------------
def page2(c):
    page_chrome(c, 2, "The whole system, as it now stands",
                "Green is built and tested. Amber is built but not yet connected to a real account.")
    x0 = M
    y = TOP - 2

    iw = (CW - 24) / 2
    box(c, x0, y - 42, iw, 42, ["Notion", "Tasks \u00b7 Projects \u00b7 Meeting notes",
                                "where people actually work"], DONE, DONE_S, fs=8.4)
    box(c, x0 + iw + 24, y - 42, iw, 42, ["Slack", "buttons, replies, approvals",
                                          "where people respond"], DONE, DONE_S, fs=8.4)
    y -= 42

    door_top = y - 28
    arrow(c, x0 + iw / 2, y, x0 + iw / 2, door_top)
    arrow(c, x0 + iw + 24 + iw / 2, y, x0 + iw + 24 + iw / 2, door_top)

    box(c, x0, door_top - 38, CW, 38, ["The doorbell  \u00b7  a tiny program at the edge of the internet",
                                       "answers Slack in milliseconds, writes down what was pressed, and stops there"],
        WIRE, WIRE_S, fs=8.6)
    y = door_top - 38

    core_top = y - 30
    arrow(c, W / 2, y, W / 2, core_top)
    label_y = y - 20
    c.setFillColor(MUTED)
    c.setFont(BODY_I, 7.8)
    c.drawString(W / 2 + 9, label_y, "a queue, drained minutes later")

    core_h = 140
    cy = core_top - core_h
    c.setFillColor(colors.white)
    c.setStrokeColor(INK)
    c.setLineWidth(1.2)
    c.roundRect(x0, cy, CW, core_h, 6, fill=1, stroke=1)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9)
    c.drawString(x0 + 10, core_top - 18, "OPS BRAIN")
    c.setFont(BODY, 8.4)
    c.setFillColor(MUTED)
    c.drawString(x0 + 82, core_top - 18, "wakes on a timer or a button press  \u00b7  does the work  \u00b7  shuts down")
    mw, gap = (CW - 20 - 3 * 12) / 4, 12
    rows = [
        [("Which lane?", "team or founders", PRIV, PRIV_S),
         ("Read the note", "Claude finds the work", WIRE, WIRE_S),
         ("Propose it", "owner \u00b7 date \u00b7 goal", DONE, DONE_S),
         ("Wait for a yes", "nothing lands unapproved", DONE, DONE_S)],
        [("Chain the work", "what blocks what", DONE, DONE_S),
         ("Rank it", "P0\u2013P3, with a reason", DONE, DONE_S),
         ("Spot the slips", "and who they hit", DONE, DONE_S),
         ("Tell each person", "their own list, 9am", DONE, DONE_S)],
    ]
    mh = 38
    ry = core_top - 30 - mh
    for r in rows:
        for i, (t, sub, f, s_) in enumerate(r):
            mx = x0 + 10 + i * (mw + gap)
            box(c, mx, ry, mw, mh, [t, sub], f, s_, fs=7.9)
            if i < 3:
                arrow(c, mx + mw + 1, ry + mh / 2, mx + mw + gap - 1, ry + mh / 2, color=INK)
        ry -= mh + 12

    by = cy - 30 - 46
    ow = (CW - 24) / 3
    box(c, x0, by, ow, 46, ["Notion \u2014 team", "tasks everyone can see"], DONE, DONE_S, fs=8.4)
    box(c, x0 + ow + 12, by, ow, 46, ["Notion \u2014 founders", "separate pages, separate key"], PRIV, PRIV_S, fs=8.4)
    box(c, x0 + 2 * (ow + 12), by, ow, 46, ["Slack", "your list \u00b7 alerts \u00b7 approvals"], DONE, DONE_S, fs=8.4)
    for i in range(3):
        arrow(c, x0 + ow / 2 + i * (ow + 12), cy, x0 + ow / 2 + i * (ow + 12), by + 46)

    y = by - 20
    legend(c, M, y, [(DONE, DONE_S, "built and tested"), (WIRE, WIRE_S, "built, not connected"),
                     (PRIV, PRIV_S, "founders only"), (TODO, TODO_S, "not started")], gap=128)
    y -= 26

    card(c, M, y, CW, 64, fill=NOTE_BG, stroke=WIRE_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.2)
    c.drawString(M + 12, y - 18, "Why there is a doorbell")
    para(c, "Slack gives any system <b>three seconds</b> to answer a button press. Ops Brain only exists when a timer "
            "starts it, so it can never answer in three seconds. The doorbell is a few lines of code that live "
            "permanently at the edge of the internet, cost nothing, and do one thing: say \u201cgot it\u201d and write "
            "the press down. It holds no keys to Notion and decides nothing.",
         M + 12, y - 26, CW - 24, "small")


# ----- page 3: what was built ---------------------------------------------------------------
def page3(c):
    page_chrome(c, 3, "What was built",
                "Eleven pieces of work, each finished and covered by tests that run on every change.")
    y = TOP - 4
    rows = [
        ["What", "What it means for people", "Proof"],
        ["<b>The morning briefing</b>", "At 9am each person is sent their own ranked list, what is late, and who is "
                                        "waiting on them. Leads also get a team summary and anything awaiting their yes.",
         "19 tests"],
        ["<b>Names that actually match</b>", "Someone called \u201cRahul\u201d in Notion and \u201cRahul Nair\u201d in "
                                             "Slack now gets their own message. Before, their whole list went to their lead \u2014 silently, every day.",
         "3 tests"],
        ["<b>The founder wall</b>", "Pay, hiring and fundraising live in separate Notion pages with a separate key, and "
                                    "a separate database. The team side physically cannot reach them.", "15 tests"],
        ["<b>Only founders approve founder work</b>", "Being a team lead grants nothing in the founder lane. A rule that "
                                                      "previously let <i>anyone</i> approve when no lead was set now fails shut instead of open.",
         "included above"],
        ["<b>Claude reads the meetings</b>", "The meeting reader is now Claude, on the subscription we already pay for, "
                                             "instead of a weaker free model. Everything it returns is still checked by code.",
         "7 tests"],
        ["<b>Run with no server</b>", "One command does a full cycle and exits, so a free scheduler can run it. Nothing "
                                      "of ours stays switched on.", "in use by all of the above"],
        ["<b>The doorbell</b>", "Slack buttons keep working with no server behind them. A press is acknowledged "
                                "instantly and acted on minutes later.", "11 tests"],
        ["<b>Nothing gets lost</b>", "Every message is saved before it is sent and re-sent until it arrives. A press "
                                     "that fails is recorded, not dropped.", "13 tests"],
        ["<b>Matching voices to names</b>", "The first piece of the meeting recorder. A phone on a table returns "
                                            "“Speaker 1, Speaker 2” with no names; this works out who actually said what, and "
                                            "<i>leaves the name blank rather than guessing</i> when it cannot tell.", "16 tests"],
        ["<b>A proof we can re-run</b>", "A script that tries to break into the founder pages with the team key and "
                                         "fails. Run it before any founder meeting is recorded.", "script"],
        ["<b>Safe upgrades</b>", "Both databases are updated together by one command, so they can never drift apart.",
         "script"],
    ]
    y -= table(c, rows, [138, CW - 212, 74], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3.5),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]) + 16

    y -= heading(c, "Problems found along the way", M, y)
    y -= bullets(c, [
        "<b>A rule that failed open.</b> Approval was meant to be a lead\u2019s job, but the code let <i>anyone</i> "
        "approve whenever no lead was configured \u2014 which is exactly the normal state of a brand-new founder "
        "setup. It would have handed founder approvals to the whole company. It now fails shut, and the system "
        "refuses to start a founder lane with no named approvers at all.",
        "<b>Tests that were not really independent.</b> Two tables were not being cleared between tests, so one test "
        "could quietly change the result of the next. Fixed, and the test harness now clears everything it creates.",
        "<b>Both lanes handed to one reader.</b> Found after this document was first issued, and <i>not yet fixed</i>. "
        "The step that reads meeting notes collects them from every lane at once, so a single session sees founder "
        "and team notes together and holds both sets of keys. Page 8 covers it.",
    ], M, y, CW, gap=6) + 14

    ch = 70
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=WIRE_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "What \u201ccovered by tests\u201d is worth here")
    para(c, "195 checks run on every change. They catch a rule being weakened, a message going to the wrong person, "
            "or founder work appearing where it should not. They did <i>not</i> catch the third problem above, because "
            "it is a question of where the code runs rather than what it computes \u2014 which is exactly the kind of gap "
            "tests are worst at. Only a real week tells us whether the wording reads well or whether people press the "
            "buttons at all.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 4: the founder wall ---------------------------------------------------------------
def page4(c):
    page_chrome(c, 4, "The founder wall",
                "Three separate boundaries, not one. Only the first was ever in our code.")
    y = TOP - 4
    y -= para(c, "Founder conversations cover pay, hiring, performance and fundraising. Notion has <b>no way to hide "
                 "individual rows</b> \u2014 a key that can read a database can read every row in it \u2014 so a \u201cconfidential\u201d "
                 "tickbox would protect nothing. The separation had to be real. What became clear after the first "
                 "version of this page is that <b>\u201creal\u201d means three different systems</b>, and we had only built one "
                 "of them.",
             M, y, CW) + 14

    rows = [
        ["Boundary", "Question it answers", "Where it is set", "Status"],
        ["<b>1 \u00b7 What Ops Brain can read</b>", "Can the software itself cross from team to founder?",
         "our code", "<b>built and tested</b>"],
        ["<b>2 \u00b7 What people can read</b>", "Can a colleague open the founder pages in Notion and read them?",
         "Notion settings \u2014 <i>nothing to do with us</i>", "<b>yours to set</b>"],
        ["<b>3 \u00b7 What the machine can read</b>", "Can whatever runs the software see both sides at once?",
         "where the scheduled run lives", "<b>defect \u2014 page 8</b>"],
    ]
    y -= table(c, rows, [124, 168, 122, CW - 414], M, y) + 16

    y -= heading(c, "Boundary 1 \u2014 built, and provable", M, y)
    rows = [
        ["How it is enforced", "Status"],
        ["A second Notion integration, shared with the founder pages only. The team key is never added to them.",
         "built \u00b7 <b>needs pages</b>"],
        ["A separate database with its own address. The team side holds no connection to it.", "built \u00b7 <b>needs setup</b>"],
        ["A founder message with nowhere private to go is <b>dropped</b>, never posted to a shared channel.", "built and tested"],
        ["Who may approve is a named list of founders. Being a team lead grants nothing.", "built and tested"],
        ["Which lane a note is in comes from which database it sits in \u2014 no AI judgement, no guessing from content.",
         "built and tested"],
    ]
    y -= table(c, rows, [CW - 120, 120], M, y) + 8
    card(c, M, y, CW, 30, fill=PAPER)
    c.setFillColor(INK)
    c.setFont(MONO, 8.6)
    c.drawString(M + 14, y - 19, "python scripts/prove_lane_isolation.py")
    c.setFillColor(MUTED)
    c.setFont(BODY_I, 8)
    c.drawString(M + 232, y - 19, "tries to break in with the team key, and must fail")
    y -= 30 + 16

    y -= heading(c, "Boundary 2 \u2014 the one nobody had set", M, y)
    rows = [
        ["Teamspace type", "Who sees it exists", "Who reads the contents", "Plan"],
        ["Open", "everyone", "everyone", "Plus and above"],
        ["<b>Closed</b>", "everyone", "<b>members only</b>", "<b>Plus and above</b>"],
        ["Private", "members only", "members only", "Business ($20/seat)"],
    ]
    y -= table(c, rows, [122, 128, 150, CW - 400], M, y) + 10
    y -= para(c, "<b>Closed is almost certainly enough, at no extra cost.</b> The requirement is that nobody reads pay "
                 "and hiring \u2014 not that nobody knows a \u201cFounders\u201d space exists. Private only additionally hides the "
                 "<i>name</i>, and doubles the Notion bill to do it.",
             M, y, CW, "small") + 14

    ch = 62
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LATEC)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "The leak you cannot configure away")
    para(c, "Notion is explicit that a <b>workspace owner can reach the data in their workspace, including private "
            "pages</b> \u2014 on every plan. So whoever holds that role is inside the founder wall by definition, no matter "
            "what else is set. <b>Check who has it before anything else on page 6.</b> If a non-founder holds it, that "
            "is the largest hole in the design and the cheapest one to close.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 5: running with no server ---------------------------------------------------------
def page5(c):
    page_chrome(c, 5, "Running it without a server",
                "Three free schedulers, each doing the part it is best at. Nothing of ours stays switched on.")
    y = TOP - 4
    rows = [
        ["Who runs it", "What it does", "How often", "Cost"],
        ["<b>GitHub</b>", "The full cycle: read Notion, raise alerts, send chasers, deliver anything outstanding.",
         "every 30 min", "free"],
        ["<b>GitHub</b>", "The morning briefing.", "08:57, Mon\u2013Sat", "free"],
        ["<b>Claude</b>", "Reads new meeting notes and proposes tasks.", "daily", "included in the subscription"],
        ["<b>The doorbell</b>", "Answers Slack button presses instantly and asks for a drain.",
         "on every press", "free"],
    ]
    y -= table(c, rows, [86, CW - 282, 96, 100], M, y) + 16

    y -= heading(c, "What \u201cno server\u201d actually costs", M, y)
    rows = [
        ["", "With a server (~\u00a34/mo)", "As built (free)"],
        ["Button press \u2192 visible result", "instant", "instant \u201crecording\u2026\u201d, result in a few minutes"],
        ["Pressing a button you are not allowed to", "refused immediately", "refused a few minutes later"],
        ["A task slips \u2192 people told", "about 15 seconds", "within about half an hour"],
        ["Testing buttons on a laptop", "works", "needs a second Slack app"],
        ["Anything actually lost", "no", "<b>no</b>"],
    ]
    y -= table(c, rows, [168, 150, CW - 318], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3.5),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]) + 16

    y -= heading(c, "Three limits worth knowing before trusting it", M, y)
    y -= bullets(c, [
        "<b>The free allowance sets the pace.</b> A private repository gets 2,000 minutes a month and every run is "
        "billed as a whole minute. That is what makes the cycle every 30 minutes rather than every 5. Making the "
        "repository public removes the limit entirely \u2014 that is the only thing in the way.",
        "<b>Scheduled runs are best-effort.</b> GitHub runs them late when busy, commonly 5\u201320 minutes. Harmless "
        "for a 9am briefing; it means the honest figure for a slip alert is \u201cwithin the hour, usually\u201d.",
        "<b>Running out of the allowance is a hard stop, not a slowdown.</b> The default spending limit is zero, so "
        "a private repository simply stops running workflows until the next month begins — with no failure and "
        "no message. The scheduled cycle alone uses about three quarters of the allowance.",
    ], M, y, CW, gap=6) + 14

    ch = 66
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=WIRE_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "Paying \u00a34 a month is still the simplest version")
    para(c, "A single small host would remove every amber row above and the three limits with it. The free setup was "
            "built because it was asked for and it genuinely works \u2014 but the trade is a few minutes of delay and "
            "three moving parts instead of one, not a saving in effort.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 6: what needs connecting ------------------------------------------------------------
def page6(c):
    page_chrome(c, 6, "What needs connecting",
                "None of this is code. It is accounts, keys and settings \u2014 and most of it only you can do.")
    y = TOP - 4
    rows = [
        ["#", "What", "Why it is needed", "Who", "Effort"],
        ["0", "Check <b>who holds Notion workspace owner</b>. If it is not a founder, change it.",
         "An owner reads private pages on any plan. Nothing below matters until this is right.", "you", "5 min"],
        ["1", "Create <b>Founder Tasks</b>, <b>Founder Projects</b> and <b>Founder Meeting Notes</b> in Notion, in a "
              "<b>Closed teamspace</b>, with the same columns as the existing three.",
         "The founder wall is separate pages or it is nothing. Closed keeps colleagues out of the contents.",
         "you", "1 hr"],
        ["2", "Create a <b>second Notion integration</b> and share it with those three pages only. Check the existing "
              "one is <i>not</i> on them.", "This is the entire boundary. One wrong tickbox removes it.", "you", "15 min"],
        ["3", "Create the <b>second database</b> and run the upgrade command once.",
         "Founder work is cached separately from team work.", "you + me", "30 min"],
        ["4", "Put the repository on GitHub and add the keys as repository secrets.",
         "The schedules do nothing until the code is there.", "you", "30 min"],
        ["5", "Deploy the doorbell to Cloudflare: five secrets and a free account.",
         "Without it, Slack buttons do nothing.", "you + me", "45 min"],
        ["6", "In Slack, <b>turn Socket Mode off</b> and point three settings at the doorbell. Add the file permission "
              "at the same time.", "The old and new ways cannot both be on, and this reinstall should happen once.",
         "you", "10 min"],
        ["7", "Create <b>two</b> Claude scheduled tasks \u2014 one for team, one owned by a founder \u2014 and store the founder "
              "Notion key as a <b>network secret</b> rather than a plain setting.",
         "A scheduled task is private to the account that owns it, so this is what keeps founder notes off everyone "
         "else\u2019s screen. A network secret is attached to requests without the session ever seeing it.", "me", "45 min"],
    ]
    y -= table(c, rows, [22, 170, 176, 42, CW - 410], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                             ("LEFTPADDING", (0, 0), (0, -1), 4),
                             ("RIGHTPADDING", (0, 0), (0, -1), 4)]) + 14

    y -= heading(c, "The one that cannot be half-done", M, y)
    y -= para(c, "<b>Step 6.</b> Slack allows a workspace app to listen the old way <i>or</i> the new way, never both. "
                 "The moment it is switched, every button press goes to the doorbell. If the doorbell is not deployed "
                 "and working first, the buttons stop. Do step 5 before step 6, and test a press immediately after.",
             M, y, CW) + 14

    y -= heading(c, "Order matters", M, y)
    y -= bullets(c, [
        "<b>0 first.</b> It takes five minutes and it decides whether the rest is worth doing.",
        "<b>1 \u2192 2 \u2192 3</b> before any founder meeting is recorded, and run the proof script at the end of 3.",
        "<b>4</b> can happen at any time and unlocks the morning briefing on its own.",
        "<b>5 before 6</b>, always.",
        "<b>7</b> last, and not before the lane fix on page 8 \u2014 two tasks are only safe once a run can be told "
        "which lane it is for.",
    ], M, y, CW, gap=5) + 12

    ch = 56
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=WIRE_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "About four hours, spread over two sittings")
    para(c, "Almost all of it is clicking through settings pages with the right logins open. The parts marked "
            "\u201cyou + me\u201d need a short call \u2014 I can do the technical half while you hold the account.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 7: how we prove it works ------------------------------------------------------------
def page7(c):
    page_chrome(c, 7, "How we prove it works",
                "In this order, because each step tells you whether the next one is safe.")
    y = TOP - 4
    rows = [
        ["#", "Test", "What a pass looks like", "What a fail tells us"],
        ["1", "Upgrade both databases.", "Both report the same version.", "They have drifted; stop and fix before anything else."],
        ["2", "<b>Dry run the morning briefing.</b>", "A printed copy of every message, sent to nobody.",
         "Whose name in Notion does not match Slack. Expect a few; fix them in Notion."],
        ["3", "Send one real briefing to yourself.", "It arrives, reads well, the buttons are there.",
         "Wording or layout problems \u2014 the only way to find these."],
        ["4", "Press <b>Done</b>.", "\u201cRecording\u2026\u201d at once, the real result a few minutes later.",
         "The doorbell or the drain is not wired up."],
        ["5", "Press <b>Slipping</b>.", "The date form opens immediately.",
         "The hardest moment in the whole design \u2014 it has three seconds. If anything breaks, it breaks here."],
        ["6", "Write a fake founder meeting note and run a cycle.", "Tasks appear in <b>Founder Tasks</b> and the "
              "approval goes only to founders.", "Routing is wrong. Stop before any real founder meeting."],
        ["7", "Have a team lead try to approve it.", "Refused.", "The approval rule is not applied. This is the one that matters most."],
        ["8", "Run the isolation proof.", "Every check passes.", "The Notion sharing is wrong somewhere."],
        ["9", "<b>Ask a colleague to search Notion for a word only in the founder pages.</b>", "Nothing found.",
         "The teamspace is Open, not Closed. Boundary 2 on page 4 is not set."],
        ["10", "<b>Leave it running for a week.</b>", "People press the buttons without being asked.",
         "The real test. Everything above only proves it is not broken."],
    ]
    y -= table(c, rows, [16, 150, 160, CW - 326], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 2.5),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]) + 14

    y -= heading(c, "Expect step 2 to find something", M, y)
    y -= para(c, "Ops Brain matches the owner written on a Notion task to a Slack account by name, and now also by any "
                 "nicknames recorded for that person. Anyone it cannot match has their list sent to their lead instead. "
                 "That is deliberate \u2014 better a lead sees it than nobody \u2014 but it is not what you want on day "
                 "one. The dry run lists exactly who, and fixing it means editing a few names in Notion, which depends "
                 "on other people and is why it comes early.",
             M, y, CW) + 16

    ch = 74
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LATEC)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "Do not skip step 7")
    para(c, "A team lead being refused on founder work is the single check that confirms the wall is real at the point "
            "it matters \u2014 a person pressing a button. Everything else proves the data is separate; this proves the "
            "<i>permission</i> is. It takes two minutes and it is the one failure that would be a breach rather than an "
            "inconvenience.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 8: what is left to build --------------------------------------------------------------
def page8(c):
    page_chrome(c, 8, "What is left to build",
                "Two separate things: a defect in what is already written, and the meeting recorder.")
    y = TOP - 4

    y -= heading(c, "First \u2014 close the lane gap", M, y)
    y -= para(c, "A hole in the founder wall, in code already committed. Close it before the founder lane is switched on.",
             M, y, CW, "small") + 9
    rows = [
        ["What", "Why", "Effort"],
        ["<b>Tell a run which lane it is for</b>", "The step that collects meeting notes takes them from every lane at "
                                                   "once, so one reading session sees founder and team notes together and holds both sets of keys.", "1 hr"],
        ["<b>Prove the Notion sharing, do not trust it</b>", "Notion suggests recently-used connections when sharing a "
                                                             "page, so attaching the team key to a founder page is one careless click \u2014 and nothing would say so.",
         "included"],
        ["<b>A key the session cannot read</b>", "Claude can hold a key and attach it to outgoing requests without the "
                                                 "session ever seeing it. The founder Notion key belongs there.", "settings"],
    ]
    y -= table(c, rows, [168, CW - 236, 68], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3.5),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]) + 16

    y -= heading(c, "Then \u2014 the meeting recorder", M, y)
    y -= para(c, "The last unbuilt feature, and the biggest leak today: <b>a decision only reaches Ops Brain if somebody "
                 "remembers to type it up.</b> Smaller than it looks \u2014 the transcript becomes an ordinary Notion page, "
                 "and everything downstream already works unchanged.",
             M, y, CW, "small") + 9
    rows = [
        ["Piece", "What it is", "Status"],
        ["<b>The language test</b>", "Record one real meeting and compare four transcription engines on the "
                                     "Gujarati\u2013English mixing people actually use. Half a day that decides whether the rest is viable.",
         "<b>blocked \u2014 needs a recording</b>"],
        ["<b>Matching voices to names</b>", "Works out who said what on a room recording; leaves a name blank rather "
                                            "than guessing.", "<b>built \u00b7 16 tests</b>"],
        ["<b>Receiving the recording</b>", "A second door on the doorbell, with the supplier\u2019s own signature check.",
         "to build"],
        ["<b>Fetching the transcript</b>", "The client that talks to the supplier, and the calendar wiring that stamps "
                                           "each meeting with its lane <i>when the notetaker is booked</i>, rather than guessing afterwards.", "to build"],
        ["<b>Writing it into Notion</b>", "The transcript becomes a page in the right lane\u2019s Meeting Notes. From there, "
                                          "nothing new happens \u2014 the existing pipeline takes over.", "to build"],
        ["<b>Filing the recording</b>", "Team recordings in the shared space, founder recordings where no colleague can "
                                        "reach them.", "<b>supplier API unconfirmed</b>"],
        ["<b>Running it on the schedule</b>", "So a finished meeting is picked up in minutes, not at the next half hour.",
         "to build"],
        ["<b>Dropping a recording into Slack</b>", "The path for meetings held in a room rather than on a call. The "
                                                   "channel it lands in decides the lane.", "to build"],
        ["<b>Showing how a name was worked out</b>", "So an approver knows which owners are worth checking.", "to build"],
    ]
    y -= table(c, rows, [146, CW - 290, 144], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]) + 14

    ch = 56
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LATEC)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 16, "Why the language test comes first")
    para(c, "If no engine handles the code-switching, the whole feature is unviable \u2014 and we would know in <b>half a "
            "day instead of three weeks</b>. The cheapest decision available, waiting on one recording. Everything "
            "else above is held behind it, deliberately.",
         M + 12, y - 24, CW - 24, "small")


# ----- page 9: the order of work ------------------------------------------------------------------
def page9(c):
    page_chrome(c, 9, "The order of work",
                "What happens next, what it waits on, and what is sitting with somebody else.")
    y = TOP - 4

    y -= heading(c, "The sequence", M, y)
    rows = [
        ["", "What", "Who", "Waits on"],
        ["<b>1</b>", "Check who holds Notion workspace owner.", "you", "nothing \u2014 5 minutes"],
        ["<b>2</b>", "Close the lane gap (page 8).", "me", "nothing"],
        ["<b>3</b>", "Connect the accounts: Notion pages, database, GitHub, Cloudflare, Slack (page 6).", "you + me",
         "1 and 2"],
        ["<b>4</b>", "Dry-run the briefing, fix the names it finds, then send one real one (page 7).", "you + me", "3"],
        ["<b>5</b>", "<b>Live for a week.</b> Do nothing else until this has happened.", "everyone", "4"],
        ["<b>6</b>", "The language test.", "you", "a recording"],
        ["<b>7</b>", "Build the meeting recorder.", "me", "5 and 6"],
    ]
    y -= table(c, rows, [22, CW - 252, 80, 150], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3.5),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]) + 16

    y -= heading(c, "Sitting with other people", M, y)
    rows = [
        ["Question", "Why it matters", "Who to ask"],
        ["<b>Recall\u2019s real price.</b> Is there a monthly minimum, and do we get the startup rate?",
         "A floor would make every cost figure we have written irrelevant. One email, and it should go before the "
         "language test rather than after.", "the supplier"],
        ["<b>Does Playbook have a usable API on our plan?</b>",
         "If not, recordings stay with the transcription supplier and we say so plainly rather than quietly dropping "
         "the feature.", "the supplier"],
        ["<b>What do we tell people about being recorded?</b>",
         "A notetaker visible in the participant list is not consent. We need the line that goes in every invite, and "
         "the rule for which meetings are never recorded at all.", "<b>you, and the lead</b>"],
    ]
    y -= table(c, rows, [168, CW - 268, 100], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 4),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]) + 16

    y -= heading(c, "Housekeeping", M, y)
    y -= bullets(c, [
        "<b>The evolution plan document is out of date.</b> Five of its pages still say the system runs with no host "
        "and put the bill at about $9. Both are now wrong, in opposite directions. Reissue it before it is forwarded "
        "to anyone.",
        "<b>The development setup does not rebuild on a fresh machine.</b> Harmless to the running system \u2014 it affects "
        "whoever picks the code up next, not the product. Worth half an hour before anyone else touches it.",
    ], M, y, CW, gap=6) + 14

    ch = 64
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=OKC)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "Step 5 is the one most likely to be skipped")
    para(c, "Every instinct says to keep building, because building is visible and waiting is not. But nothing above "
            "step 5 has met a real person yet, and a week of use will change what is worth building next more than "
            "any amount of planning will. <b>The recorder will still be there in a week.</b>",
         M + 12, y - 25, CW - 24, "small")


# ----- page 10: deliberately not now ---------------------------------------------------------------
def page10(c):
    page_chrome(c, 10, "Deliberately not now",
                "Left out on purpose. Nothing here blocks going live, and none of it is forgotten.")
    y = TOP - 4
    rows = [
        ["What", "Why it was left", "Effort", "Depends on"],
        ["<b>The timeline</b><br/>One screen showing every task as a bar, with arrows, so a delay\u2019s knock-on is "
         "visible rather than described.",
         "Mostly Notion settings rather than code. High value, low effort, easy to slot in whenever.",
         "1 day", "nothing"],
        ["<b>\u201cHere is what moved\u201d</b><br/>When a date slips, Claude writes up the damage and posts it to the "
         "project\u2019s own channel.",
         "The chain is already calculated on every run \u2014 this is the sentence that explains it. Natural follow-on "
         "once the briefing has been live for a week.", "2\u20133 days", "a week of real use"],
        ["<b>Instant Notion updates</b><br/>Notion tells us the moment something changes, instead of us asking every "
         "half hour.",
         "Turns a 30-minute delay into seconds and lets the database sleep, which keeps it free. An improvement to a "
         "working system, not a prerequisite.", "1 day", "the doorbell (page 6)"],
    ]
    y -= table(c, rows, [168, CW - 320, 70, 82], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 4),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]) + 18

    y -= heading(c, "What changed about the plan itself", M, y)
    y -= bullets(c, [
        "<b>Two steps were deleted.</b> The original plan opened with measuring how fast a cloud run starts, and ended "
        "with migrating everything to cloud runs. Neither is needed now \u2014 about a week of work removed.",
        "<b>One bet was removed.</b> The plan relied on Notion being able to send three unusual headers to Claude, "
        "which nobody had checked. The doorbell makes that question disappear.",
        "<b>One assumption turned out to be wrong.</b> The recorder plan assumed the supplier would tell us which "
        "calendar a meeting came from, so we could work out the lane from it. It does not. What it offers instead is "
        "better: <i>we</i> book the notetaker, so we stamp the lane on at that moment and it travels with the meeting "
        "from then on. More work to build, and one less thing resting on hope.",
        "<b>The cost page is out of date.</b> The existing plan document still says the system runs with no host and "
        "puts the bill at about $9. That is now wrong in both directions and should be reissued.",
    ], M, y, CW, gap=6) + 16

    ch = 78
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=WIRE_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "Why none of this blocks going live")
    para(c, "Everything above improves a system that already works end to end. A person writes a meeting note in "
            "Notion today, and from that moment the proposing, approving, chaining, ranking, chasing and the morning "
            "briefing all run on their own. Even automatic recording only removes the typing; it does not unlock "
            "anything that is currently impossible. The right order is to live with what is built for a week, then "
            "decide which of these the week actually asked for.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 11: decisions and risks --------------------------------------------------------------
def page11(c):
    page_chrome(c, 11, "Decisions taken, and what to watch",
                "Choices that are hard to reverse, and the things most likely to go wrong first.")
    y = TOP - 4
    y -= heading(c, "Decisions you made", M, y)
    rows = [
        ["Decision", "What it bought", "What it cost"],
        ["<b>Founder work gets the full treatment</b> \u2014 ranked, chased and included in the briefing, not just "
         "filed away.", "Founders get the same help as everyone else.",
         "A second database and a second set of keys to look after."],
        ["<b>Founders approve their own work</b>, nobody else.", "Team leads can never see or decide founder items.",
         "Founders must be linked in Slack or nothing reaches them."],
        ["<b>Claude reads founder meetings too</b>, not a separate reader.", "One reading path instead of two.",
         "Founder content passes through a Claude session. Page 8 is about making that session a founder-only one."],
        ["<b>Free hosting over \u00a34 a month.</b>", "No bill, no machine to maintain.",
         "A few minutes of delay on every button press, and three services instead of one."],
        ["<b>Recordings are kept</b>, not deleted after transcription.", "A meeting can be revisited.",
         "Founder audio becomes a third copy of confidential content, alongside the transcript and the tasks."],
    ]
    y -= table(c, rows, [196, 132, CW - 328], M, y) + 16

    y -= heading(c, "What to watch, roughly in order of likelihood", M, y)
    rows = [
        ["Watch for", "What you would see", "What to do"],
        ["<b>Names not matching</b>", "Someone says they never get their list; their lead gets two.",
         "Fix the name in Notion, or add a nickname. Found by the dry run."],
        ["<b>Nobody presses the buttons</b>", "Alerts go out, nothing comes back, Notion drifts out of date.",
         "The real risk to the whole idea. Watch it in week one and ask people why."],
        ["<b>The team key on a founder page</b>", "Nothing. That is the problem \u2014 founder tasks would simply start "
                                                  "appearing on the team side.", "The page 8 check turns this into a loud failure instead."],
        ["<b>The free allowance runs out</b>", "Schedules stop part-way through the month.",
         "Make the repository public, or slow the cycle down."],
        ["<b>The schedule switches itself off</b>", "Everything silently stops after 60 quiet days.",
         "A calendar reminder, or any small change to the code."],
        ["<b>A microphone splitting one voice in two</b>", "Room recordings come back with owners left blank.",
         "Working as designed \u2014 blank beats wrong. A conference mic fixes more of this than any code will."],
    ]
    y -= table(c, rows, [138, 166, CW - 304], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3.5),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]) + 16

    ch = 84
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=OKC)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.8)
    c.drawString(M + 12, y - 18, "The next thing to do")
    para(c, "<b>Check who holds Notion workspace owner, then push the code to GitHub and dry-run the morning "
            "briefing.</b> The first takes five minutes and decides whether the founder wall means anything. The "
            "second needs no founder setup, no Cloudflare and no Slack change, cannot send anything by accident, and "
            "answers the question that has been open since the start: does the list Ops Brain produces look right to "
            "the people it is about?",
         M + 12, y - 28, CW - 24, "small")


def build():
    OUT.parent.mkdir(exist_ok=True)
    c = canvas.Canvas(str(OUT), pagesize=A4)
    c.setTitle("Ops Brain: build status")
    c.setAuthor("Ops Brain")
    c.setSubject("What is built, what is left to build, and how we will test it")
    for fn in (page1, page2, page3, page4, page5, page6, page7, page8, page9, page10, page11):
        fn(c)
        c.showPage()
    c.save()


if __name__ == "__main__":
    build()
    print(f"wrote {OUT} ({TOTAL_PAGES} pages)")
