"""Builds docs/ops-brain-evolution-plan.pdf: the plan for meeting capture, founder
separation, the timeline view, what Slack says, and the move to scheduled cloud runs.
10 A4 pages.

  python scripts/make_evolution_plan_pdf.py

Pages: 1 what we're adding | 2 how it works | 3 meeting capture | 4 who said what
       5 founder separation | 6 the timeline | 7 what Slack tells you | 8 what wakes it up
       9 what it costs | 10 plan of action

Written for a non-technical reader. Sibling document to ops-brain-build-plan.pdf and
deliberately reuses its house style.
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

OUT = Path(__file__).resolve().parents[1] / "docs" / "ops-brain-evolution-plan.pdf"

# ----- fonts: DejaVu where it exists (Linux), Arial on Windows, Helvetica otherwise ---------
BODY, BODY_B, BODY_I, MONO = "Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Courier"


def _register_fonts():
    """Register a real font family if one is on disk. Falls back to the built-ins."""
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
M = 42                      # side margin
CW = W - 2 * M              # content width
TOP = H - 112               # first content line below the page header
TOTAL_PAGES = 10

INK = colors.HexColor("#1f2937")
MUTED = colors.HexColor("#667085")
ACCENT = colors.HexColor("#1d4ed8")
LINE = colors.HexColor("#d5dbe5")
PAPER = colors.HexColor("#f7f9fc")
CODE, CODE_S = colors.HexColor("#e3ebf7"), colors.HexColor("#6c8bbf")       # already built
LLM, LLM_S = colors.HexColor("#fde9c2"), colors.HexColor("#d49a2a")         # AI does the reading
EXT, EXT_S = colors.HexColor("#e2f2e7"), colors.HexColor("#5fa271")         # bought, not built
NEW, NEW_S = colors.HexColor("#fce7f3"), colors.HexColor("#db2777")         # new in this plan
PRIV, PRIV_S = colors.HexColor("#ede9fe"), colors.HexColor("#7c3aed")       # founders-only
NOTE_BG = colors.HexColor("#fff8e8")
OKC = colors.HexColor("#5fa271")                                            # gantt: on track
RISKC = colors.HexColor("#d49a2a")                                          # gantt: at risk
LATEC = colors.HexColor("#c0392b")                                          # gantt: off track
GHOST = colors.HexColor("#c4cedd")                                          # gantt: the agreed plan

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


# ----- drawing helpers ----------------------------------------------------------------------
def para(c, text, x, ytop, w, style="body") -> float:
    p = Paragraph(text, S[style])
    _, h = p.wrap(w, 10_000)
    p.drawOn(c, x, ytop - h)
    return h


def bullets(c, items, x, ytop, w, gap=5, style="bullet") -> float:
    y = ytop
    for t in items:
        p = Paragraph(t, S[style], bulletText="•")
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
    c.drawString(M, H - 25, "OPS BRAIN  ·  WHAT WE BUILD NEXT")
    c.setFont(BODY, 8.6)
    c.drawRightString(W - M, H - 25, "PLAN v1  ·  1 Dec 2026")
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


def label(c, x, y, text, fs=7.8, color=MUTED):
    c.setFillColor(color)
    c.setFont(BODY_I, fs)
    c.drawString(x, y, text)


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


def gantt(c, x, ytop, w, rows, target_day, days=35, rh=23, name_w=112) -> float:
    """A miniature timeline. rows: (name, agreed_start, agreed_end, now_start, now_end, colour)."""
    cx, cwid = x + name_w, w - name_w

    def dx(d):
        return cx + cwid * d / days

    grid_top, grid_bot = ytop - 13, ytop - 13 - len(rows) * rh
    for wk in range(days // 7 + 1):
        d = wk * 7
        c.setStrokeColor(LINE)
        c.setLineWidth(0.5)
        c.line(dx(d), grid_top, dx(d), grid_bot)
        if d < days:
            c.setFillColor(MUTED)
            c.setFont(BODY, 7)
            c.drawString(dx(d) + 3, grid_top + 4, f"week {wk + 1}")

    c.setStrokeColor(LATEC)
    c.setLineWidth(1)
    c.setDash(2, 2)
    c.line(dx(target_day), grid_top + 2, dx(target_day), grid_bot - 5)
    c.setDash()
    c.setFillColor(LATEC)
    c.setFont(BODY_B, 7)
    c.drawCentredString(dx(target_day), grid_bot - 15, "goal target date")

    for i, (name, bs, be, ns, ne, col) in enumerate(rows):
        ry = grid_top - (i + 1) * rh
        c.setFillColor(INK)
        c.setFont(BODY, 8)
        c.drawString(x, ry + rh / 2 - 2.5, name)
        c.setFillColor(col)
        c.roundRect(dx(ns), ry + 11.5, max(dx(ne) - dx(ns), 3), 7.5, 2.5, fill=1, stroke=0)
        c.setFillColor(GHOST)
        c.roundRect(dx(bs), ry + 5.5, max(dx(be) - dx(bs), 3), 5, 2, fill=1, stroke=0)
        if ne != be:
            c.setFillColor(col)
            c.setFont(BODY_B, 6.8)
            c.drawString(dx(ne) + 4, ry + 13, f"+{ne - be}d")
        if i + 1 < len(rows):
            x1, x2 = dx(ne), dx(rows[i + 1][3])
            c.setStrokeColor(MUTED)
            c.setLineWidth(0.8)
            c.line(x1, ry + 11.5, x1, ry + 2.5)
            c.line(x1, ry + 2.5, x2, ry + 2.5)
            arrow(c, x2, ry + 2.5, x2, ry - rh + 19.5, color=MUTED, width=0.8)

    ly = grid_bot - 30
    for i, (fill, lab) in enumerate([(GHOST, "the plan we agreed"), (RISKC, "where it lands now"),
                                     (LATEC, "past its deadline")]):
        c.setFillColor(fill)
        c.roundRect(x + i * 128, ly, 16, 6, 2, fill=1, stroke=0)
        c.setFillColor(MUTED)
        c.setFont(BODY, 7.6)
        c.drawString(x + i * 128 + 21, ly + 0.4, lab)
    return ytop - ly + 2


# ----- page 1: what we're adding ------------------------------------------------------------
def page1(c):
    page_chrome(c, 1, "What we're adding, and why",
                "Five changes. The thinking stays the same; we change what feeds it, who sees it, and what it tells you.")
    y = TOP - 4
    y -= heading(c, "Where we are today", M, y)
    y -= para(c, "Ops Brain already turns a written meeting note into proposed tasks, ranks work against goals, and warns "
                 "people when something slips. It works, and it is tested. But <b>someone still has to write the note</b>, "
                 "everything lands in one shared place, there is <b>no picture of the schedule</b> anyone can look at, and "
                 "<b>nothing tells you what is on your plate</b> until something has already gone wrong. This plan closes "
                 "those gaps and answers one more question: <b>do we need to pay for a server?</b>",
             M, y, CW) + 16

    steps = [("In the meeting", "Online or in the room.\nWe invite it like a guest", NEW, NEW_S),
             ("Writes it up", "Transcribes, notes who\nsaid they'd do what", LLM, LLM_S),
             ("Routes it right", "Team work and founder\nwork never mix", PRIV, PRIV_S),
             ("Shows the knock-on", "A timeline. One slip,\nand you see what moves", NEW, NEW_S),
             ("Tells you what's next", "Your own list in Slack,\nevery morning at nine", NEW, NEW_S)]
    bw, gap = (CW - 4 * 11) / 5, 11
    bh = 50
    fy = y - bh
    for i, (t, sub, f, st_) in enumerate(steps):
        x = M + i * (bw + gap)
        box(c, x, fy, bw, bh, [t], f, st_, fs=8.2)
        for j, ln in enumerate(sub.split("\n")):
            c.setFillColor(MUTED)
            c.setFont(BODY, 7.2)
            c.drawCentredString(x + bw / 2, fy - 14 - j * 10, ln)
        if i < 4:
            arrow(c, x + bw + 1.5, fy + bh / 2, x + bw + gap - 1.5, fy + bh / 2, color=INK, width=1.2)
    y = fy - 44

    y -= heading(c, "What each one is actually for", M, y)
    y -= bullets(c, [
        "<b>Nobody writes the note.</b> Today a decision only reaches Ops Brain if a person remembers to type it up. That is "
        "the single biggest leak. A guest that sits in the meeting removes it.",
        "<b>It hears who committed to what.</b> The transcript records names against sentences, so \"Meera will have the "
        "backend by the 15th\" becomes a task with an owner and a date, not a guess.",
        "<b>Founder conversations stay founder-only.</b> Pay, hiring, fundraising and performance cannot be allowed to land "
        "in a database the whole team reads. This gets its own separate lane, with its own key.",
        "<b>You can see the knock-on effect.</b> Ops Brain already works out that a task running late drags three others "
        "and a goal with it — but it can only tell you in a message. A timeline in Notion puts it on one screen, as bars "
        "and arrows, so the cost of a delay is obvious before anyone argues about it.",
        "<b>You find out what's yours without asking.</b> Ops Brain already ranks every open task against the goals, every "
        "morning — and then keeps the answer to itself. A short message to each person at nine, saying what is theirs and "
        "what needs attention, turns work it is already doing into something people actually see.",
    ], M, y, CW, gap=7) + 16

    y -= heading(c, "What does not change", M, y)
    ch = 86
    card(c, M, y, CW, ch, fill=PAPER)
    bullets(c, [
        "<b>Notion stays the system of record.</b> Tasks, dates and owners live there. No new app to learn.",
        "<b>AI proposes, a person confirms.</b> Nothing is created or changed without someone approving it.",
        "<b>The thinking stays plain tested code.</b> Deadlines, rankings and risk are not guessed by an AI. Only reading "
        "language is.",
    ], M + 12, y - 14, CW - 24, gap=5)
    y -= ch + 16

    card(c, M, y, CW, 62, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 18, "The short version on servers")
    para(c, "We can run all of this on <b>scheduled Claude runs in the cloud</b>, with nothing of our own to host. When "
            "something needs to happen immediately, Notion calls Claude directly — page 8. Page 9 has the numbers.",
         M + 12, y - 26, CW - 24, "small")


# ----- page 2: how it works -----------------------------------------------------------------
def page2(c):
    page_chrome(c, 2, "How it will work",
                "Same shape as today. We add an ear at the top and a second, private lane on the way out.")
    x0 = M
    y = TOP - 2

    # --- inputs
    iw = (CW - 24) / 2
    box(c, x0, y - 46, iw, 46, ["Online meetings", "Google Meet · Zoom · Teams · Slack huddles",
                                "we invite a guest to the call"], NEW, NEW_S, fs=8.4)
    box(c, x0 + iw + 24, y - 46, iw, 46, ["Meetings in the room", "a laptop joins the call, or the audio",
                                          "is dropped into a Slack channel"], NEW, NEW_S, fs=8.4)
    y -= 46

    cap_top = y - 30
    arrow(c, x0 + iw / 2, y, x0 + iw / 2, cap_top)
    arrow(c, x0 + iw + 24 + iw / 2, y, x0 + iw + 24 + iw / 2, cap_top)

    # --- capture layer
    box(c, x0, cap_top - 40, CW, 40, ["Recording and write-up service",
                                      "records the call, writes the transcript, labels who said each line"],
        EXT, EXT_S, fs=8.6)
    y = cap_top - 40

    core_top = y - 32
    arrow(c, W / 2, y, W / 2, core_top)
    label(c, W / 2 + 9, y - 20, "transcript + who said it")

    # --- the brain
    core_h = 150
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
    c.drawString(x0 + 82, core_top - 18, "scheduled runs in the cloud  ·  no server of ours  ·  wakes up, works, shuts down")
    mw, gap = (CW - 20 - 3 * 12) / 4, 12
    rows = [
        [("Who was this for?", "team, or founders", PRIV, PRIV_S),
         ("Read the write-up", "find the commitments", LLM, LLM_S),
         ("Propose the work", "owner · date · goal", CODE, CODE_S),
         ("Wait for a yes", "nothing lands unapproved", CODE, CODE_S)],
        [("Chain the work", "what blocks what", CODE, CODE_S),
         ("Rank it", "P0–P3, with a reason", CODE, CODE_S),
         ("Redraw the dates", "every knock-on finish", NEW, NEW_S),
         ("Say what moved", "and who it hits", LLM, LLM_S)],
    ]
    mh = 40
    ry = core_top - 30 - mh
    for r in rows:
        for i, (t, sub, f, s_) in enumerate(r):
            mx = x0 + 10 + i * (mw + gap)
            box(c, mx, ry, mw, mh, [t, sub], f, s_, fs=8.0)
            if i < 3:
                arrow(c, mx + mw + 1, ry + mh / 2, mx + mw + gap - 1, ry + mh / 2, color=INK)
        ry -= mh + 12

    # --- outputs
    by = cy - 34 - 52
    ow = (CW - 24) / 3
    box(c, x0, by, ow, 52, ["Notion — team", "Tasks · Projects · Timeline",
                            "everyone can see it"], EXT, EXT_S, fs=8.4)
    box(c, x0 + ow + 12, by, ow, 52, ["Notion — founders", "separate pages, separate key",
                                      "founders only"], PRIV, PRIV_S, fs=8.4)
    box(c, x0 + 2 * (ow + 12), by, ow, 52, ["Slack", "your morning list · alerts · approvals",
                                            "where people act"], EXT, EXT_S, fs=8.4)
    for i in range(3):
        arrow(c, x0 + ow / 2 + i * (ow + 12), cy, x0 + ow / 2 + i * (ow + 12), by + 52)

    y = by - 22
    legend(c, M, y, [(NEW, NEW_S, "new in this plan"), (PRIV, PRIV_S, "founders only"),
                     (CODE, CODE_S, "already built"), (LLM, LLM_S, "AI reads language"),
                     (EXT, EXT_S, "bought, not built")], gap=103)
    y -= 26

    card(c, M, y, CW, 70, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.2)
    c.drawString(M + 12, y - 18, "Read the middle row left to right")
    para(c, "The <b>first</b> question is always \"who was this meeting for?\", and it is answered from <b>which address "
            "was invited</b> — or, for a recording dropped in afterwards, which Slack channel it landed in — <b>before "
            "anything is read</b>. Everything after that runs in a lane that can only write to one place. The AI never "
            "gets to decide which lane it is in.",
         M + 12, y - 26, CW - 24, "small")


# ----- page 3: meeting capture --------------------------------------------------------------
def page3(c):
    page_chrome(c, 3, "Sitting in the meeting",
                "An invited address covers every platform we use. Meetings in a room need a second answer.")
    y = TOP - 4
    y -= heading(c, "How it gets into a call", M, y)
    y -= para(c, "We create an address of our own — <b>notes@justsortd.com</b> — and connect its calendar to the recording "
                 "service once. From then on, <b>anyone who invites that address to a meeting gets it recorded</b>. Nobody "
                 "has to remember a command or open a tool, and inviting nobody is how you say \"don't record this\".",
             M, y, CW) + 12
    rows = [
        ["Where the meeting is", "How it gets in", "What we get back"],
        ["Google Meet, Zoom, Teams, Webex", "Invite the address to the calendar event. It joins and shows in the "
                                            "participant list like anyone else.", "Recording, transcript, and <b>who said "
                                                                                   "each line</b>, read off the participant "
                                                                                   "list"],
        ["Slack huddles", "Same address, same way. One service covers all of these.", "Same"],
        ["In a room, no call at all", "Two options — below. There is no app to install.",
         "Recording and transcript. Who said what is worked out separately — page 4"],
    ]
    y -= table(c, rows, [138, 186, CW - 324], M, y) + 18

    y -= heading(c, "Meetings with nothing to join", M, y)
    y -= bullets(c, [
        "<b>Open a call in the room.</b> Someone starts a Meet on a laptop and invites the same address. Nothing new is "
        "built — it is the identical path to every other meeting. The catch is one microphone for the whole room, so the "
        "transcript captures what was said more reliably than who said it. A conference mic on the table helps.",
        "<b>Or record on a phone and drop the file in Slack.</b> The service can transcribe a plain audio file, not only "
        "calls it attended. Dropping it into a Slack channel <i>is</i> the upload step — and which channel it lands in "
        "decides the lane, exactly as the invited address does for online meetings. Tag who was there in the same message, "
        "and page 4 does the rest.",
        "<b>What we are not doing: building an app.</b> There is no mobile recorder to buy. There is a desktop toolkit for "
        "Mac and Windows, but it is a kit for building software of our own — weeks of work to reach where the first option "
        "already is today.",
    ], M, y, CW, gap=6) + 16

    y -= heading(c, "The language it is spoken in", M, y)
    y -= bullets(c, [
        "<b>The recorder's own transcription does not do Gujarati.</b> It covers about 35 languages and Hindi is one of "
        "them; Gujarati is not. Worth knowing now rather than after we have built on it.",
        "<b>It is a setting, not a rebuild.</b> The recorder hands the audio to whichever transcription engine we pick, and "
        "three it already supports do Gujarati well — Speechmatics, AssemblyAI and ElevenLabs. Between $0.12 and $0.38 an "
        "hour against the built-in $0.15; on fifteen hours a month, a few dollars.",
        "<b>Test the mixing, not the language.</b> People here move between Gujarati and English inside a single sentence, "
        "and that — not Gujarati itself — is what these engines are worst at. Half a day with one real recording settles it.",
    ], M, y, CW, gap=6) + 14

    ch = 92
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "Telling people, and when not to record")
    bullets(c, [
        "<b>People must know.</b> A guest in the participant list is visible, but that is not the same as consent. Agree a "
        "line that goes in every invite, and say it out loud at the start of external calls.",
        "<b>Some meetings should never be recorded at all.</b> Not \"recorded and kept private\" — not recorded. Inviting "
        "no address is already the way to do that; what we need is a stated rule for when, not a judgement in the moment.",
    ], M + 12, y - 25, CW - 24, gap=5, style="sbullet")


# ----- page 4: knowing who said what --------------------------------------------------------
def page4(c):
    page_chrome(c, 4, "Knowing who said what",
                "Exact on a call. For a room and one phone, worked out — and never guessed.")
    y = TOP - 4
    y -= para(c, "A commitment is only worth having if it carries the right name. On an online call that comes free: "
                 "everyone has their own audio and their own line in the participant list, so the transcript is labelled "
                 "exactly. A phone on a table has neither. What comes back is <b>Speaker 1, Speaker 2, Speaker 3</b> — the "
                 "right people in the right order, with no names on them.",
             M, y, CW) + 14

    y -= heading(c, "The one thing a person has to do", M, y)
    y -= para(c, "Whoever drops the recording into Slack <b>@-mentions the people who were in the room</b>. That is the "
                 "whole manual step: one line, once per meeting, typed by someone who was there. <b>Nothing changes inside "
                 "the conversation</b> — no announcing yourself, no saying your name before you speak. And because they are "
                 "real Slack accounts, the mentions already line up with the people Ops Brain can assign work to.",
             M, y, CW) + 15

    y -= heading(c, "How a voice then gets a name", M, y)
    y -= bullets(c, [
        "<b>Somebody is asked, and answers.</b> \"Meera, can you take the API?\" and the next voice replies. The commonest "
        "case by far, and it needs nobody to behave differently.",
        "<b>Somebody is mentioned later.</b> \"Like Arjun said about the schema\" points back at an earlier voice and names "
        "it after the fact, even though nobody addressed him at the time.",
        "<b>A promise is repeated.</b> A voice says \"I'll have the contract by Tuesday\"; later someone says \"Priya's "
        "contract lands Tuesday\". Those two join up, and that voice is Priya.",
        "<b>Everyone else is already accounted for.</b> Four people tagged, four voices heard, three of them matched — the "
        "fourth can only be the one left over. Nobody said a name at all.",
    ], M, y, CW, gap=5) + 14

    y -= heading(c, "The rule that keeps the last one honest", M, y)
    y -= para(c, "That fourth case is the useful one and the easy one to get wrong, so it is allowed to run only when "
                 "<b>exactly one voice and exactly one name are left over</b> — one unknown, one unclaimed, and therefore "
                 "only one possible answer. Every other shape is a guess, and it does not fire:",
             M, y, CW) + 10
    rows = [
        ["Tagged", "Voices heard", "Matched so far", "What happens"],
        ["4", "4", "3", "The fourth is settled by elimination"],
        ["4", "3", "2", "Someone stayed quiet — but either of two people could be the unknown voice. Left unassigned"],
        ["4", "4", "2", "Two voices, two names, no way to pair them up. Both left unassigned"],
        ["4", "5", "3", "More voices than people in the room. Elimination is unsafe — unassigned, and flagged"],
    ]
    y -= table(c, rows, [46, 66, 76, CW - 188], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3.5),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5)]) + 14

    ch = 92
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "Unassigned, never misassigned")
    para(c, "When nothing resolves a voice, <b>the task still survives — only the owner is blank</b>. The wording, the date "
            "and what it blocks are all intact, and it reaches the usual approval card with the owner list narrowed to "
            "whoever is still unclaimed, which is normally one or two names. The person approving is the one who uploaded "
            "the file, so they were in the room: \"Speaker 3: I'll send the vendor contract\" is a two-second recall, not a "
            "puzzle. The card also shows <b>how</b> each name was reached — <i>named</i> or <i>by elimination</i> — so "
            "attention goes to the ones worth checking.",
         M + 12, y - 25, CW - 24, "small")
    y -= ch + 12

    para(c, "<b>The realistic failure is the microphone, not the silence.</b> One person turning away mid-sentence can come "
            "back as two voices, and five voices for four people blocks elimination outright. A conference mic on the table "
            "prevents more of this than any amount of logic will.",
         M, y, CW, "small")


# ----- page 5: founder separation -----------------------------------------------------------
def page5(c):
    page_chrome(c, 5, "Keeping founder meetings separate",
                "The highest-stakes part of this plan. Designed so a mistake cannot cause a leak.")
    y = TOP - 4
    y -= para(c, "Founder conversations cover pay, hiring, performance and fundraising. If any of that lands in the shared "
                 "task database, it cannot be taken back — people will have already seen it. So this is not built on the AI "
                 "being careful. It is built so that <b>the team lane physically cannot write to the founder pages</b>.",
             M, y, CW) + 18

    # two lanes
    lw = (CW - 30) / 2
    box(c, M, y - 34, CW, 34, ["Which meeting is this?",
                               "answered by which address was invited — or which Slack channel the recording "
                               "landed in — before a single word is read"], CODE, CODE_S, fs=8.8)
    y -= 34
    ly = y - 26
    arrow(c, M + lw / 2, y, M + lw / 2, ly, color=INK)
    arrow(c, M + lw + 30 + lw / 2, y, M + lw + 30 + lw / 2, ly, color=INK)

    lane_h = 126
    c.setFillColor(colors.white)
    c.setStrokeColor(EXT_S)
    c.setLineWidth(1.1)
    c.roundRect(M, ly - lane_h, lw, lane_h, 6, fill=1, stroke=1)
    c.setFillColor(PRIV)
    c.setStrokeColor(PRIV_S)
    c.roundRect(M + lw + 30, ly - lane_h, lw, lane_h, 6, fill=1, stroke=1)

    for x, title, addr, key, dest, files, col in [
        (M, "Team lane", "notes@justsortd.com", "team key", "Tasks Tracker · Projects",
         "the shared Playbook space", EXT_S),
        (M + lw + 30, "Founder lane", "founders@justsortd.com", "founder key",
         "Founder Tasks · Founder Projects", "a founders-only Playbook space", PRIV_S),
    ]:
        c.setFillColor(INK)
        c.setFont(BODY_B, 10.2)
        c.drawString(x + 12, ly - 20, title)
        c.setFillColor(MUTED)
        c.setFont(BODY, 7.8)
        c.drawString(x + 12, ly - 36, "INVITE THIS ADDRESS")
        c.setFillColor(col)
        c.setFont(BODY_B, 9)
        c.drawString(x + 12, ly - 49, addr)
        c.setFillColor(col)
        c.setFont(BODY_B, 8.4)
        c.drawString(x + 12, ly - 64, f"uses the {key}")
        c.setFillColor(MUTED)
        c.setFont(BODY, 7.8)
        c.drawString(x + 12, ly - 80, "TASKS GO TO")
        c.setFillColor(INK)
        c.setFont(BODY_B, 8.4)
        c.drawString(x + 12, ly - 91, dest)
        c.setFillColor(MUTED)
        c.setFont(BODY, 7.8)
        c.drawString(x + 12, ly - 106, "RECORDINGS GO TO")
        c.setFillColor(INK)
        c.setFont(BODY_B, 8.4)
        c.drawString(x + 12, ly - 117, files)
    y = ly - lane_h - 20

    y -= heading(c, "The four rules that make it safe", M, y)
    y -= bullets(c, [
        "<b>Decide from the invite, never from the content.</b> Which lane a meeting goes down is settled by which of the "
        "two addresses was invited, and for a recording dropped in afterwards by which Slack channel it was dropped into. "
        "Both are chosen by a person before anything is transcribed. An AI judging \"does this sound sensitive?\" is not "
        "good enough for this.",
        "<b>Two separate keys.</b> Each lane gets its own Notion key, and each key is given access only to its own pages. "
        "A key cannot reach a page it was never given. Even if the team lane were completely confused, the door is locked.",
        "<b>The recording is as sensitive as the task.</b> A founder conversation leaks just as badly through its audio file "
        "as through a task. Founder recordings and transcripts go to their own Playbook space, not the shared one — the same "
        "split, applied to the files.",
        "<b>When unsure, treat it as founder.</b> A team meeting that wrongly lands in the private pages is a mild "
        "inconvenience, fixed in a minute. The reverse is a breach. So the uncertain case always goes private.",
    ], M, y, CW, gap=7) + 14

    ch = 76
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 18, "How we will prove it works")
    para(c, "Before any founder meeting is recorded, we run one deliberate test: take the team lane and <b>try to make it "
            "write to the founder pages</b>. It must fail, and fail because Notion refuses it — not because our code chose "
            "not to. That test gets written down and re-run whenever the setup changes. It takes an afternoon.",
         M + 12, y - 26, CW - 24, "small")


# ----- page 6: the timeline -----------------------------------------------------------------
def page6(c):
    page_chrome(c, 6, "Seeing what a delay really costs",
                "A timeline in Notion, drawn from the chain Ops Brain already works out on every run.")
    y = TOP - 4
    y -= para(c, "Ops Brain already knows that if the API is five days late, the dashboard, the beta invites and the launch "
                 "behind them all move too — it recalculates that on every run. What it <b>cannot</b> do today is show you. "
                 "A timeline puts the whole chain on one screen: a bar per task, arrows between the ones that depend on "
                 "each other, and the goal's deadline as a line you can watch things cross.",
             M, y, CW) + 12

    y -= gantt(c, M, y, CW, [
        ("API contract sign-off", 1, 5, 1, 10, LATEC),
        ("Build the API", 6, 14, 11, 19, RISKC),
        ("Dashboard screens", 15, 21, 20, 26, RISKC),
        ("Beta invites out", 22, 26, 27, 31, LATEC),
    ], target_day=28) + 10

    y -= para(c, "<b>One task slipped. Everything behind it moved, and the goal is now missed by three days.</b> Nobody had "
                 "to work that out in a meeting — and nobody has to be told twice.",
             M, y, CW, "small") + 16

    y -= heading(c, "What we have to add to make this work", M, y)
    rows = [
        ["What we add", "Why it is needed"],
        ["A <b>start date</b> on each task", "A bar needs two ends. Today a task only has a due date, so Notion can draw a "
                                            "dot but not a bar"],
        ["<b>Depends on</b> made a two-way link", "Notion only draws the arrows between tasks when the link points both "
                                                  "ways. The information is already there; it is one setting"],
        ["<b>Projected finish</b> on the timeline", "Ops Brain already writes this column. It becomes the coloured bar. The "
                                                    "due date a person typed stays untouched underneath"],
        ["A frozen <b>agreed plan</b>", "So we can say \"two weeks later than we agreed\" rather than \"later than the last "
                                        "time we looked\". Re-baselined only when someone deliberately re-plans"],
    ]
    y -= table(c, rows, [160, CW - 160], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 3),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]) + 16

    y -= heading(c, "Who is allowed to move a date", M, y)
    y -= bullets(c, [
        "<b>Notion can shift dependent dates by itself. We turn that off.</b> Its rule slides everything by the same number "
        "of days, ignoring how long each task takes, what is blocked, and how much room the goal had. Ours accounts for all "
        "three, and is tested.",
        "<b>Ops Brain only ever writes its own column.</b> The projected finish moves on its own; the due date, owner and "
        "status change only when a person changes them. That rule holds today and this does not bend it.",
        "<b>Dragging a bar is a proposal, not a decision.</b> Pulling a task later in the timeline is a date change like "
        "any other, and goes through the same approval.",
    ], M, y, CW, gap=6) + 14

    ch = 100
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 16, "And then it says so, in Slack — in the channel that owns the work")
    para(c, "Every run compares the chain against the plan we agreed. Where a bar has moved, Claude writes up the damage — "
            "the first domino, everything behind it, the goal at the end — and posts it to the project's own channel:",
         M + 12, y - 24, CW - 24, "small")
    para(c, "<i>“<b>API contract sign-off</b> is 5 days late — unsigned since the 8th. That pushes <b>Build the API</b> to "
            "the 19th, <b>Dashboard screens</b> to the 26th and <b>Beta invites</b> to the 31st. <b>Q1 Launch</b> now lands "
            "3 days after its target. @meera, the sign-off is the only thing holding this.”</i>",
         M + 12, y - 54, CW - 24, "small")


# ----- page 7: what Slack tells you ---------------------------------------------------------
def page7(c):
    page_chrome(c, 7, "What Slack tells you, and when",
                "Nothing to tag, nothing to ask. The things worth knowing arrive on their own.")
    y = TOP - 4
    y -= para(c, "The assistant you tag in a channel is <b>deferred</b> — it is not in this plan. What replaces it is less "
                 "clever and more useful: Slack tells people things without being asked. The centrepiece is <b>a personal "
                 "message each morning</b>, so nobody has to open Notion to find out what is theirs.",
             M, y, CW) + 14

    y -= heading(c, "The morning message", M, y)
    ch = 104
    card(c, M, y, CW, ch, fill=colors.white, stroke=LINE)
    c.setFillColor(MUTED)
    c.setFont(BODY_B, 7.6)
    c.drawString(M + 14, y - 16, "OPS BRAIN  ·  09:00")
    para(c, "Good morning Meera — three things are yours today.<br/>"
            "<b>P0 · API contract sign-off</b> — due the 8th, now 5 days past. Four tasks and the Q1 Launch goal are "
            "waiting behind this one.<br/>"
            "<b>P1 · Dashboard screens</b> — starts Thursday, but only if the API lands. Nothing to do yet.<br/>"
            "<b>P2 · Vendor review</b> — no due date on it. Worth putting one on.<br/>"
            "Two proposals from yesterday's sync are still waiting on your yes.",
         M + 14, y - 22, CW - 28, "small")
    y -= ch + 14

    y -= bullets(c, [
        "<b>Most of this already exists.</b> Ops Brain ranks every open task against the goals every morning at nine, and "
        "already knows how to message a person directly rather than in a channel. What it does not do is join the two up: "
        "the ranking is worked out, saved, and nobody is told. That gap is the whole of this change.",
        "<b>Personal, not a channel.</b> A digest in a shared channel is a digest everyone scrolls past. This one lists only "
        "your work, so it is short enough to read and specific enough to act on.",
        "<b>It says why, not just what.</b> \"P0\" on its own is an instruction. \"P0 because four tasks and a goal are "
        "waiting behind it\" is a reason — and the chain behind it is already computed on every run.",
    ], M, y, CW, gap=6) + 16

    y -= heading(c, "Who sends which message", M, y)
    rows = [
        ["The message", "Sent by", "Why that one sends it"],
        ["Your list for today", "Ops Brain · 09:00 daily", "Needs the ranking and the dependency chain. Only Ops Brain "
                                                           "has those"],
        ["\"This slipped, and here is what it drags with it\"", "Ops Brain · when the chain changes",
         "The knock-on is the point. A bare \"a date changed\" would be noise"],
        ["\"4 tasks proposed from Tuesday's sync — approve?\"", "Ops Brain · after a meeting",
         "Already built and working today. Unchanged by this plan"],
        ["\"Meera marked <i>Build the API</i> done\"", "Notion, by itself", "A plain fact with no thinking behind it. "
                                                                           "Notion posts to Slack natively — no code at all"],
        ["\"The launch date moved to the 19th\"", "Notion, by itself", "Same. Worth seeing, but it needs no judgement, so "
                                                                       "it should not cost us a line of code"],
    ]
    y -= table(c, rows, [152, 112, CW - 264], M, y) + 16

    ch = 70
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "The split worth noticing")
    para(c, "<b>Facts come from Notion. Judgements come from Ops Brain.</b> Anything that is just \"this field changed\" is "
            "a Notion setting and free. Anything that needs the chain, the ranking or a reason is ours. Page 8 is about the "
            "rest of what that same Notion feature can take off our hands.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 8: what wakes it up --------------------------------------------------------------
def page8(c):
    page_chrome(c, 8, "What wakes it up",
                "A Notion feature we do not currently use at all, and the three jobs it can take off us.")
    y = TOP - 4
    y -= para(c, "Today Ops Brain asks Notion \"has anything changed?\" <b>every five minutes, all day</b>. Almost every "
                 "time the answer is no. Notion has had the opposite arrangement available for a while — it can call us "
                 "the moment something actually changes — and <b>we are not using it anywhere</b>. It is worth a page "
                 "because it removes the last reason to own a server.",
             M, y, CW) + 16

    y -= heading(c, "Three things it can take off us", M, y)
    rows = [
        ["Today", "Instead", "What that is worth"],
        ["Asking Notion every five minutes whether a date, owner or status changed",
         "Notion calls us the moment one does",
         "A change is picked up in seconds rather than up to five minutes, and the constant asking stops"],
        ["A small always-on relay to receive that call and start the work",
         "Nothing. Notion calls the scheduled run's own address directly, with our key in a header",
         "One fewer moving part, and the last thing that needed a server is gone"],
        ["Code we would have to write to announce \"status changed to Done\" in Slack",
         "Notion's own Slack action",
         "The messages that need no thinking cost nothing to build and nothing to maintain"],
    ]
    y -= table(c, rows, [168, 150, CW - 318], M, y) + 18

    y -= heading(c, "And the four things it cannot", M, y)
    y -= bullets(c, [
        "<b>It cannot read the body of a page</b> — only the properties down the side. A meeting note's actual text still "
        "has to be fetched by us, which is fine, because we were going to reread it anyway.",
        "<b>It cannot branch, loop, wait, or set off another automation.</b> It is a doorbell, not a workflow tool. Every "
        "decision stays in tested code where we can read it.",
        "<b>It tells us that something changed, not what.</b> Also fine — and quietly a good thing: nothing from the outside "
        "is fed into the run, so there is nothing to tamper with. We simply go and look, which is what the five-minute "
        "check was doing already.",
        "<b>If one call fails, Notion stops the whole automation until a person switches it back on.</b> Not a retry, not a "
        "quiet drop — a halt. This is the single most important thing to know about it, and the reason for the box below.",
    ], M, y, CW, gap=6) + 14

    ch = 96
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "Why the hourly sweep stays, even so")
    para(c, "Every limit above points the same way: the call from Notion is a <b>speed-up, never the only route</b>. It can "
            "be paused, it can be outrun by a burst of edits — each scheduled task accepts about thirty calls an hour — and "
            "a message that never arrives looks exactly like nothing having happened. So the hourly run stays, rereads "
            "everything, and catches whatever was missed. The doorbell makes it <i>fast</i>; the sweep makes it "
            "<i>correct</i>. We also need an alert for the automation being paused, or we will find out from a user.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 9: cost -------------------------------------------------------------------------
def page9(c):
    page_chrome(c, 9, "What it costs to run",
                "US dollars per month. Estimates, not measurements. Assumes about 20 meetings a month.")
    y = TOP - 4
    y -= heading(c, "Do we need a server?", M, y)
    y -= para(c, "<b>No. Not even a small one.</b> The work runs as scheduled Claude sessions in the cloud — they wake up, "
                 "do the job and shut down, so there is nothing to host, patch or keep alive. And when something needs to "
                 "happen <i>now</i> rather than on the next run, <b>Notion calls Claude directly</b>, as page 8 describes. "
                 "An earlier draft put a small always-on relay in between. We do not need one.",
             M, y, CW) + 16

    rows = [
        ["What", "What we'd use", "Monthly", "How that number is reached"],
        ["Recording the meetings", "Recall.ai", "$4",
         "~15 hrs a month at $0.25/hr on their startup rate ($0.50 standard)"],
        ["Writing up the transcripts", "Speechmatics or AssemblyAI", "$2 – 6",
         "$0.12 – 0.38/hr. An outside engine, because the built-in one does not do Gujarati"],
        ["Keeping the recordings", "Recall.ai → Playbook", "$1",
         "Free for the first week, then $0.05/hr. We file them in Playbook"],
        ["Waking it on a change", "Notion automations", "$0",
         "Included in the Notion plan we already pay for. Nothing of ours in between"],
        ["Scheduled runs", "Claude scheduled tasks", "included",
         "Draws on the Claude subscription we already pay for"],
        ["The morning message", "Claude → Slack", "included",
         "A few hundred words per person per day. Slack is already connected"],
        ["The timeline view", "Notion", "$0", "A view on a database we already pay for. No new tool, no new seat"],
        ["Database", "Neon Postgres", "$0 – 20", "Free to start. Holds only a cache and a history log"],
        ["Filing the recordings", "Playbook", "existing", "Business plan needed for the connection we want"],
        ["<b>New money per month</b>", "", "<b>about $9</b>",
         "<b>Plus plans we already pay for. No server bill.</b>"],
    ]
    y -= table(c, rows, [122, 114, 58, CW - 294], M, y,
               extra_styles=[("BACKGROUND", (0, 10), (-1, 10), colors.HexColor("#e6ebf3")),
                             ("TOPPADDING", (0, 0), (-1, -1), 4),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]) + 16

    y -= heading(c, "What this buys us, compared with today", M, y)
    y -= bullets(c, [
        "<b>No always-on machine to own — none at all.</b> Today's design needs a server that is up 24/7, and someone to "
        "notice when it is not. Nothing of ours replaces it: Notion and Claude talk to each other directly.",
        "<b>Nothing to patch or restart.</b> Each run starts clean. There is no long-running process to leak memory, wedge, "
        "or quietly die at 3am.",
        "<b>Cheaper than the original estimate</b>, even after paying an outside engine for Gujarati. The build plan put "
        "production at $10–30 a month; the largest line is now meetings, which scales with how much we actually use it.",
    ], M, y, CW, gap=6) + 12

    ch = 82
    card(c, M, y, CW, ch, fill=NOTE_BG, stroke=LLM_S)
    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M + 12, y - 17, "The honest trade, and the unknown underneath it")
    para(c, "Scheduled runs start <b>at most once an hour</b>. Today a slipped date reaches everyone in about 16 seconds; "
            "left alone that would become up to an hour, which is why the call from Notion matters and why page 8 spends "
            "time on its limits. The remaining unknown is how fast a cloud run <i>starts</i>: we expect <b>a few "
            "minutes</b>, inside our fifteen-minute target, but <b>we have not measured it</b>. That is step 0, and it is "
            "half a day that could save us the whole approach.",
         M + 12, y - 25, CW - 24, "small")


# ----- page 10: plan of action --------------------------------------------------------------
def page10(c):
    page_chrome(c, 10, "The plan",
                "Nine steps, smallest risk first. Each one is useful on its own if we stop there.")
    y = TOP - 4
    rows = [
        ["#", "What we do", "What we have at the end", "Effort"],
        ["0", "Measure how fast a scheduled cloud run starts, end to end.",
         "A yes/no on whether slip alerts still arrive in time — before we build around the idea.", "Half a day"],
        ["1", "Set up the two Notion lanes and two keys. Prove the team key cannot write to the founder pages.",
         "Proof that founder work cannot leak, written down and repeatable.", "1 day"],
        ["2", "Add a start date, make <i>Depends on</i> two-way, turn on the timeline. Freeze today's dates as the agreed "
              "plan.", "The whole schedule on one screen, with the knock-on visible. Mostly settings.", "1 day"],
        ["3", "Send each person their own list at nine every morning.",
         "Everyone sees what is theirs without asking. The ranking behind it already runs daily.", "1 day"],
        ["4", "Have Claude write the \"what moved\" message from the chain, and post it to the project's own channel.",
         "A delay explains itself, to the people it affects, without anyone chasing.", "2–3 days"],
        ["5", "Record one real meeting in Gujarati and English. Pick the transcription engine on the result.",
         "Confidence the write-ups are usable here — before anything depends on them.", "Half a day"],
        ["6", "Create the two notetaker addresses and connect their calendars. Transcripts flow into today's proposal step.",
         "Nobody writes up a meeting again. Approvals work exactly as they do now.", "3–5 days"],
        ["7", "Add the drop-a-recording-in-Slack path: the @-mention roster, the matching rules, and the narrowed owner "
              "list on the approval card. File every recording in Playbook.",
         "Meetings in a room are covered, with owners resolved where possible and left blank where not.", "3 days"],
        ["8", "Move the scheduled work to cloud runs. Point a Notion automation at the task's own address. Retire the "
              "server and the five-minute check.", "Nothing of ours to run or host. The bill drops to the meeting cost.",
         "3–5 days"],
    ]
    y -= table(c, rows, [16, 196, 196, CW - 408], M, y,
               extra_styles=[("TOPPADDING", (0, 0), (-1, -1), 2.5),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]) + 12

    y -= heading(c, "Why this order", M, y)
    y -= para(c, "Step 0 can invalidate the whole approach for half a day's work, and step 1 is the only one where being "
                 "wrong is hard to undo. Steps 2 to 4 are cheap and are what people will feel daily. Step 5 comes before "
                 "the recording work so we never build on a transcript we cannot read. Step 8 is last on purpose.",
             M, y, CW) + 12

    y -= heading(c, "What we need you to decide", M, y)
    y -= bullets(c, [
        "<b>What are the two notetaker addresses, and who creates them?</b> Everything on page 5 rests on them existing.",
        "<b>What counts as the agreed plan, and who re-baselines it?</b> Without an answer the timeline can only say "
        "\"later than last week\" instead of \"later than we promised\".",
        "<b>Is fifteen minutes for a slip alert real, or a nice-to-have?</b> If an hour is fine, the call from Notion can "
        "go too and we run purely on the schedule.",
        "<b>Which meetings must never be recorded at all?</b> Inviting no address already achieves it; what is missing is "
        "the stated rule, and what we say to people.",
        "<b>Who approves founder tasks, and who gets a morning message?</b> Today a lead approves; the founder lane "
        "probably needs a different answer.",
    ], M, y, CW, gap=5) + 10

    c.setFillColor(INK)
    c.setFont(BODY_B, 9.4)
    c.drawString(M, y - 9, "What we are not doing")
    para(c, "No new app, no dashboard, and <b>no Slack assistant to tag</b> — that is deliberately deferred. No rewrite of "
            "the parts that work: the dependency chain, the ranking and the chasing stay as they are, and as tested.",
         M, y - 16, CW, "small")


def build():
    OUT.parent.mkdir(exist_ok=True)
    c = canvas.Canvas(str(OUT), pagesize=A4)
    c.setTitle("Ops Brain: what we build next")
    c.setAuthor("Ops Brain")
    c.setSubject("Plan: meeting capture, founder separation, the timeline, daily Slack digests, "
                 "and running without a server")
    for fn in (page1, page2, page3, page4, page5, page6, page7, page8, page9, page10):
        fn(c)
        c.showPage()
    c.save()


if __name__ == "__main__":
    build()
    print(f"wrote {OUT} ({TOTAL_PAGES} pages)")
