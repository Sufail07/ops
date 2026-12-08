"""Builds docs/ops-brain-parts.pdf: what every moving part of Ops Brain is, and what it does.

  python scripts/make_parts_pdf.py

Pages: 1 the map | 2 the three runners | 3 where the data lives | 4 what each piece of code owns
       5 what moves between the parts | 6 what happens when a part fails

The status PDF answers "how far along are we". This one answers "what is this thing made of" --
for whoever picks the system up next, including us in six months. Everything here was read off the
code rather than remembered: the file and line references are the proof, and they are meant to be
followed.

House style is shared with ops-brain-status.pdf on purpose, so the two read as one set.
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

OUT = Path(__file__).resolve().parents[1] / "docs" / "ops-brain-parts.pdf"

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
TOTAL_PAGES = 6

INK = colors.HexColor("#1f2937")
MUTED = colors.HexColor("#667085")
ACCENT = colors.HexColor("#1d4ed8")
LINE = colors.HexColor("#d5dbe5")
PAPER = colors.HexColor("#f7f9fc")
RUN, RUN_S = colors.HexColor("#dbeafe"), colors.HexColor("#3b82f6")        # a thing that executes
STORE, STORE_S = colors.HexColor("#e2f2e7"), colors.HexColor("#5fa271")    # a thing that remembers
EDGE, EDGE_S = colors.HexColor("#fde9c2"), colors.HexColor("#d49a2a")      # a thing people touch
PRIV, PRIV_S = colors.HexColor("#ede9fe"), colors.HexColor("#7c3aed")      # founders only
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
    "cell": ParagraphStyle("cell", fontName=BODY, fontSize=8.4, leading=11.6, textColor=INK),
    "cellb": ParagraphStyle("cellb", fontName=BODY_B, fontSize=8.4, leading=11.6, textColor=INK),
    "tiny": ParagraphStyle("tiny", fontName=BODY, fontSize=7.8, leading=10.8, textColor=MUTED),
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
    c.drawString(M, H - 25, "OPS BRAIN  \u00b7  HOW IT IS PUT TOGETHER")
    c.setFont(BODY, 8.6)
    c.drawRightString(W - M, H - 25, "7 Dec 2026")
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


def arrow(c, x1, y1, x2, y2, both=False, color=MUTED, width=1.1, dash=None):
    c.setStrokeColor(color)
    c.setFillColor(color)
    c.setLineWidth(width)
    if dash:
        c.setDash(dash, 2)
    c.line(x1, y1, x2, y2)
    c.setDash()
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


def label(c, text, x, y, size=7.4, color=MUTED, align="c"):
    c.setFillColor(color)
    c.setFont(BODY, size)
    {"c": c.drawCentredString, "l": c.drawString, "r": c.drawRightString}[align](x, y, text)


def card(c, x, ytop, w, h, fill=PAPER, stroke=LINE):
    c.setFillColor(fill)
    c.setStrokeColor(stroke)
    c.setLineWidth(0.8)
    c.roundRect(x, ytop - h, w, h, 6, fill=1, stroke=1)


def note(c, x, ytop, w, title, body, stroke=RISKC, fill=NOTE_BG, pad=11) -> float:
    """A callout sized to its own text.

    Passing a height by hand is how a callout ends up with its last line sitting on the border:
    the text reflows when a word changes and the box does not follow. Measure first, draw second.
    """
    tp, bp = Paragraph(f"<b>{title}</b>", S["small"]), Paragraph(body, S["small"])
    _, th = tp.wrap(w - 24, 10_000)
    _, bdy = bp.wrap(w - 24, 10_000)
    h = pad * 2 + th + 3 + bdy
    card(c, x, ytop, w, h, fill, stroke)
    tp.drawOn(c, x + 12, ytop - pad - th)
    bp.drawOn(c, x + 12, ytop - pad - th - 3 - bdy)
    return h


def legend(c, x, y, items, gap=132):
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
    st = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 4.5),
          ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
          ("LEFTPADDING", (0, 0), (-1, -1), 6), ("RIGHTPADDING", (0, 0), (-1, -1), 6),
          ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
          ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e6ebf3"))]
    st += [("BACKGROUND", (0, i), (-1, i), PAPER) for i in range(2, len(rows), 2)]
    t.setStyle(TableStyle(st + (extra_styles or [])))
    _, h = t.wrap(sum(col_w), 10_000)
    t.drawOn(c, x, ytop - h)
    return h


def mono(c, text, x, y, size=8, color=ACCENT):
    c.setFillColor(color)
    c.setFont(MONO, size)
    c.drawString(x, y, text)


# ----- page 1: the map ----------------------------------------------------------------------
def page1(c):
    page_chrome(c, 1, "The map",
                "Three things that execute, two databases that remember, one doorbell that never sleeps.")
    y = TOP - 4

    y -= heading(c, "In one sentence", M, y)
    y -= para(c, "Notion is where the work is written down, Postgres is what Ops Brain remembers between runs, "
                 "Slack is the only place a person is spoken to \u2014 and in the middle sit three runners that wake "
                 "up, do a job, and stop. <b>There is no server.</b> Nothing in this system is running right now "
                 "except a 200-line script at Cloudflare's edge waiting for a button to be pressed.",
             M, y, CW) + 14

    # ---- diagram ----
    # Laid out so that every arrow has its own lane: the two vertical pairs sit in the outer
    # columns, the engine sits in the middle, and the two diagonals leave it in opposite
    # directions. Nothing crosses anything.
    bw, bh = 128, 40
    c3 = [M + CW / 6, M + CW / 2, M + 5 * CW / 6]
    yd = y - 2
    yr = yd - bh - 56
    ys = yr - bh - 56

    box(c, c3[0] - bw / 2, yd - bh, bw, bh, ["Slack", "DMs, buttons, approvals"], EDGE, EDGE_S)
    box(c, c3[2] - bw / 2, yd - bh, bw, bh, ["Notion", "2 keys \u00b7 6 databases"], EDGE, EDGE_S)

    box(c, c3[0] - bw / 2, yr - bh, bw, bh, ["Cloudflare Worker", "the doorbell"], RUN, RUN_S)
    box(c, c3[1] - bw / 2, yr - bh, bw, bh, ["GitHub Actions", "the engine"], RUN, RUN_S)
    box(c, c3[2] - bw / 2, yr - bh, bw, bh, ["Claude routine", "the reader"], RUN, RUN_S)

    pw = 300
    box(c, W / 2 - pw / 2, ys - bh, pw, bh,
        ["Neon Postgres \u00d7 2", "one per lane \u00b7 never connected to each other"], STORE, STORE_S)

    # verticals, in the outer columns
    arrow(c, c3[0], yd - bh, c3[0], yr, both=True)
    label(c, "a button", c3[0] - 6, (yd - bh + yr) / 2 - 2, 7.2, align="r")
    arrow(c, c3[2], yd - bh, c3[2], yr, both=True, dash=(2, 2))
    label(c, "one lane's notes", c3[2] + 8, (yd - bh + yr) / 2 - 2, 7.2, align="l")

    # The engine's two diagonals, leaving in opposite directions. Their labels sit low and wide,
    # where the lines have not yet travelled outward, so neither sits on a stroke.
    arrow(c, c3[1] - 34, yr, c3[0] + bw / 2 + 4, yd - bh - 6)
    label(c, "every message", c3[1] - 100, yr + 6, 7.2)
    arrow(c, c3[1] + 34, yr, c3[2] - bw / 2 - 4, yd - bh - 6, both=True)
    label(c, "read \u00b7 write back", c3[1] + 100, yr + 6, 7.2)

    # the knock
    arrow(c, c3[0] + bw / 2 + 4, yr - bh / 2, c3[1] - bw / 2 - 4, yr - bh / 2)
    label(c, "wake up", (c3[0] + c3[1]) / 2, yr - bh / 2 + 6, 7.2)

    # down to memory
    arrow(c, c3[1], yr - bh, c3[1], ys, both=True)
    arrow(c, c3[0] + 10, yr - bh, W / 2 - pw / 2 + 24, ys)
    arrow(c, c3[2] - 10, yr - bh, W / 2 + pw / 2 - 24, ys, both=True, dash=(2, 2))

    y = ys - bh - 20
    legend(c, M, y, [(RUN, RUN_S, "executes"), (STORE, STORE_S, "remembers"),
                     (EDGE, EDGE_S, "people touch it")], gap=104)
    label(c, "dashed = the reading step, one lane at a time", W - M, y + 1, 7.4, MUTED, align="r")
    y -= 26

    y -= heading(c, "The one-line version of each", M, y)
    y -= bullets(c, [
        "<b>GitHub Actions</b> \u2014 a free cron on GitHub's machines. Wakes every 30 minutes, runs "
        "<font face='%s' size='8.4'>scripts/tick.py</font>, and stops. <b>Every piece of business logic runs here</b> "
        "and nowhere else." % MONO,
        "<b>Cloudflare Worker</b> \u2014 the only part that is always on, because Slack gives a button three seconds "
        "to answer and a GitHub runner takes forty. It records that a button was pressed and wakes the engine. "
        "It decides nothing.",
        "<b>Claude routine</b> \u2014 a cloud session that reads meeting notes and proposes tasks. The only step in "
        "the system that needs judgement rather than arithmetic.",
        "<b>Notion</b> is the truth. <b>Postgres</b> is only memory \u2014 delete it and the next run rebuilds it "
        "from Notion, in silence.",
    ], M, y, CW, style="sbullet") + 10

    note(c, M, y, CW, "What is deliberately not on this map",
         "No server, no always-on worker, no message queue, no container, no database we administer, and nothing "
         "that sends Ops Brain a notification the moment Notion changes. Each of those was considered and left out. "
         "The cost of leaving them out is on page 5: nothing here is instant.", stroke=OKC,
         fill=colors.HexColor("#f0f7f2"))


# ----- page 2: the three runners -------------------------------------------------------------
def page2(c):
    page_chrome(c, 2, "The three runners",
                "What each one is, what it is trusted with, and what breaks if it stops.")
    y = TOP - 4

    y -= heading(c, "GitHub Actions \u2014 the engine", M, y)
    y -= para(c, "Three workflow files in <font face='%s' size='8.8'>.github/workflows/</font>. Each one checks out "
                 "the repository onto a fresh Ubuntu machine, installs the project, runs one command, and throws the "
                 "machine away. <b>Nothing persists between runs</b> \u2014 which is why Postgres exists."
              % MONO, M, y, CW) + 9
    y -= table(c, [
        ["File", "Fires", "Runs", "Why that timing"],
        ["<b>tick.yml</b>", "every 30 min", "the poll, then the click drain",
         "a private repo gets 2,000 free minutes a month and GitHub bills whole minutes; 48 runs a day is ~1,440"],
        ["<b>digest.yml</b>", "03:27 UTC, Mon\u2013Sat", "the 9am briefing",
         "08:57 IST. Deliberately off the hour \u2014 scheduled jobs queue, and the top of the hour is the busiest"],
        ["<b>drain.yml</b>", "when the Worker asks", "the click drain alone",
         "so a button does not wait up to 30 minutes for the next scheduled run"],
    ], [78, 86, 136, CW - 300], M, y) + 14

    y -= heading(c, "Cloudflare Worker \u2014 the doorbell", M, y)
    y -= para(c, "<font face='%s' size='8.8'>edge/slack-doorbell/</font>. Always on, answers in milliseconds, free at "
                 "our volume. It checks that a request really came from Slack, writes one row saying what was pressed, "
                 "asks GitHub to wake up, and replies <i>Recording\u2026</i> \u2014 all inside the three seconds Slack "
                 "allows." % MONO, M, y, CW) + 8
    y -= bullets(c, [
        "<b>It records intent; it never grants it.</b> There is no permission check in the Worker on purpose. Every "
        "one of them runs later, in Python, against the lane that actually holds the row \u2014 so a forged or "
        "replayed click can do nothing a genuine one could not.",
        "Its database login can <b>INSERT into one table and nothing else</b>. It cannot read a task, a name, or a salary.",
        "One exception it handles itself: the <i>Slipping</i> form. Slack only lets you open a form within three "
        "seconds of the tap, so the Worker opens it with a fixed layout that needs no database.",
    ], M, y, CW, style="sbullet") + 12

    y -= heading(c, "Claude routine \u2014 the reader", M, y)
    y -= para(c, "A Claude Code cloud session following <font face='%s' size='8.8'>config/routines/extract.md</font>. "
                 "Its entire surface is two commands \u2014 one that prints the notes waiting to be read, one that "
                 "takes back what it found. It cannot touch Notion, Slack, or anything else." % MONO, M, y, CW) + 8
    y -= bullets(c, [
        "Everything it produces is <b>checked by the same tested code</b> that checks the non-agent path: an invented "
        "owner is dropped, a date before the meeting is refused, an unknown goal is ignored.",
        "<b>It is an upgrade, not a dependency.</b> If the routine never runs, the ordinary 30-minute poll reads the "
        "notes with a cheaper model instead. Nothing stalls.",
        "It runs <b>one lane at a time</b> \u2014 see page 4. A session that reads founder notes holds no team key.",
    ], M, y, CW, style="sbullet") + 10

    note(c, M, y, CW, "The quiet one to watch",
         "The whole schedule runs on a free allowance of 2,000 minutes a month, and GitHub bills a whole minute for "
         "a run that takes forty seconds. The 30-minute cycle alone uses about 1,460 of them. If the allowance runs "
         "out mid-month, a private repository stops running workflows until the next billing cycle — no failure, "
         "no message. (The widely repeated 60-day auto-disable is a <i>public</i>-repository rule and does not "
         "apply to us.)")


# ----- page 3: where the data lives ----------------------------------------------------------
def page3(c):
    page_chrome(c, 3, "Where the data lives",
                "Notion is the truth. Postgres is memory. Slack is the only place a person is spoken to.")
    y = TOP - 4

    y -= heading(c, "Notion \u2014 the truth", M, y)
    y -= para(c, "Six databases across two sets: Tasks, Projects and Meeting Notes for the team, and the same three "
                 "for founders. Each set is reached with <b>its own integration key</b>, because Notion has no "
                 "row-level permissions \u2014 a key that can read a database reads every row in it, and a "
                 "\u201cconfidential\u201d tick-box would protect nothing. Separate databases are the only real wall.",
             M, y, CW) + 8
    y -= para(c, "Ops Brain writes back into exactly four columns \u2014 priority, risk, projected finish, goal health "
                 "\u2014 and <b>never touches a date, owner, or status a person set</b>. It also skips any page whose "
                 "values have not changed since the last write, so a quiet day costs almost nothing.", M, y, CW) + 14

    y -= heading(c, "Postgres \u2014 what it remembers", M, y)
    y -= para(c, "Two Neon databases, one per lane, around fourteen tables each. Nothing in the team lane holds a "
                 "connection to the founder one.", M, y, CW) + 8
    y -= table(c, [
        ["Table", "What it holds", "Why it has to exist"],
        ["<b>tasks, goals, edges</b>", "a copy of Notion as of the last run",
         "to compare before and after, which is how a slip is noticed at all"],
        ["<b>alert_outbox</b>", "messages saved but not yet sent",
         "the change and the alert about it are written together, so a crash cannot lose one"],
        ["<b>proposals</b>", "tasks suggested but not approved",
         "nothing reaches Notion until a person taps Approve"],
        ["<b>slack_clicks</b>", "buttons pressed, not yet acted on", "the Worker's queue \u2014 see page 2"],
        ["<b>followups</b>", "chases queued and due", "so nobody is chased twice for the same thing"],
        ["<b>notion_writes</b>", "a fingerprint of what we last wrote", "so an unchanged page is not written again"],
        ["<b>events, risk_events</b>", "an append-only log", "to answer \u201cwhy did it say that\u201d afterwards"],
        ["<b>people</b>", "names, aliases, Slack ids", "to turn \u201cRahul\u201d in a note into a person to DM"],
    ], [104, 150, CW - 254], M, y) + 12

    y -= note(c, M, y, CW, "Postgres is disposable, and that is deliberate",
              "Drop either database and the next run rebuilds it from Notion. The first run after a rebuild stays "
              "silent rather than alerting about months of history it is seeing for the first time.", stroke=OKC,
              fill=colors.HexColor("#f0f7f2")) + 14

    y -= heading(c, "The outside services", M, y)
    table(c, [
        ["Service", "What it is used for", "What it would cost us to lose"],
        ["<b>Slack</b>", "every message, every button, every approval",
         "nothing is lost \u2014 messages queue in the outbox and go out when it returns"],
        ["<b>Groq</b>", "the fallback reader when no routine runs",
         "meeting notes wait for the routine instead"],
        ["<b>Neon</b>", "both Postgres databases", "the run fails and retries; Notion is untouched"],
    ], [72, 168, CW - 240], M, y)


# ----- page 4: the code ----------------------------------------------------------------------
def page4(c):
    page_chrome(c, 4, "What each piece of code owns",
                "Small files with one job each. The boundary between them is the point.")
    y = TOP - 4

    y -= heading(c, "The thinking", M, y)
    y -= table(c, [
        ["File", "Owns"],
        ["<b>core/graph/engine.py</b>", "what blocks what; how late each thing will be; which goals are in trouble"],
        ["<b>core/priority/engine.py</b>", "the order of a person's day, and why each item is where it is"],
        ["<b>core/digest.py</b>", "turning that order into one message per person"],
        ["<b>core/followups/</b>", "when to chase, who to chase, and working hours so nobody is pinged at midnight"],
        ["<b>core/extractor/extract.py</b>", "the checked half of reading a note \u2014 the half a model never decides"],
        ["<b>core/meetings/speakers.py</b>", "turning \u201cSpeaker 2\u201d into a name, or leaving it blank"],
    ], [150, CW - 150], M, y) + 13

    y -= heading(c, "The plumbing", M, y)
    y -= table(c, [
        ["File", "Owns"],
        ["<b>core/notion/</b>", "pulling pages, mapping them to tasks, writing the four output columns back"],
        ["<b>core/slack/</b>", "the message layouts, the button meanings, the permission checks, the click drain"],
        ["<b>core/db.py</b>", "all the SQL. No ORM \u2014 Postgres is a cache and a log, not a model"],
        ["<b>core/services.py</b>", "orchestration: compare, alert, queue, deliver, sweep"],
        ["<b>core/poll.py</b>", "one cycle for one lane, wrapped so a failure in one cannot strand the other"],
        ["<b>core/runtime.py</b>", "which keys and which databases this process is allowed to hold"],
        ["<b>scripts/tick.py</b>", "the entry point every runner calls"],
        ["<b>edge/slack-doorbell/</b>", "the Worker (TypeScript, the only non-Python part)"],
    ], [150, CW - 150], M, y) + 13

    y -= heading(c, "core/lane.py \u2014 the wall", M, y)
    y -= para(c, "The founder separation is not a filter, a flag, or a WHERE clause. A lane <i>is</i> a different "
                 "Notion key, a different database, and a different Slack audience. Because the wall lives in the "
                 "wiring, the graph engine, the ranking and the alerting <b>have never heard of lanes at all</b> "
                 "\u2014 there is no rule in them that could be forgotten.", M, y, CW) + 9
    y -= bullets(c, [
        "A founder message has <b>no channel to fall back to</b>: if it cannot be delivered it is dropped, never "
        "broadcast to a shared channel.",
        "Approval comes from a named list of people, not from \u201cis a team lead\u201d.",
        "A half-configured founder lane is <b>not built at all</b>. It would read founder pages and have nowhere "
        "safe to put the result, which is worse than having no lane.",
        "<b>New:</b> <font face='%s' size='8.4'>--lane</font> narrows a run to one lane, and not by filtering "
        "afterwards \u2014 the other lane's database is never opened and its key is never created. That is what lets "
        "the reading step hold one lane's keys and nothing else." % MONO,
    ], M, y, CW, style="sbullet")


# ----- page 5: what moves --------------------------------------------------------------------
def page5(c):
    page_chrome(c, 5, "What moves between the parts",
                "Every connection in the system, what travels along it, and how often.")
    y = TOP - 4

    y -= heading(c, "The connections", M, y)
    y -= table(c, [
        ["From \u2192 To", "What starts it", "What actually travels", "How often"],
        ["Notion \u2192 Actions", "the 30-minute clock",
         "every Task and Project page, the user list, and the text of recent meeting notes", "48\u00d7 a day"],
        ["Actions \u2192 Notion", "the same run",
         "four computed columns, and only for pages whose values changed", "only what changed"],
        ["Actions \u2192 Slack", "a slip, 9am, a chase, an approval card",
         "a direct message to one person", "as needed"],
        ["Slack \u2192 Worker", "somebody taps a button",
         "a signed payload saying who tapped what, where", "instantly"],
        ["Worker \u2192 Postgres", "that same tap", "one row in <b>slack_clicks</b>", "one per tap"],
        ["Worker \u2192 GitHub", "that same tap",
         "<b>nothing but a knock.</b> No content, no names \u2014 just \u201cwake up\u201d", "at most 1 / 5 min"],
        ["Actions \u2194 Postgres", "every run", "everything the system remembers", "constantly"],
        ["Routine \u2192 Notion", "a run of the reading step",
         "reads one lane's meeting notes; writes nothing", "per note"],
        ["Routine \u2192 Postgres", "the same", "the proposed tasks, nothing else", "per note"],
    ], [92, 104, CW - 268, 72], M, y) + 13

    y -= heading(c, "Two details worth knowing", M, y)
    y -= bullets(c, [
        "<b>The knock carries nothing.</b> When the Worker wakes GitHub it sends a single word. No task, no name, no "
        "text ever passes through that hop \u2014 so the GitHub side of the system never sees content it did not "
        "fetch itself, with its own key.",
        "<b>The lane travels in the button, not in the content.</b> A button's name carries which lane it belongs to, "
        "and that is what decides which database the click is written to. Nothing is ever guessed from what a task "
        "says.",
    ], M, y, CW, style="sbullet") + 12

    y -= heading(c, "How long things take", M, y)
    y -= table(c, [
        ["Somebody does this\u2026", "\u2026and this happens", "Worst case"],
        ["edits a date in Notion", "anyone newly at risk is told", "30 minutes"],
        ["taps <b>Done</b> in Slack", "the task is marked done and the message updated",
         "~5 minutes, 30 if the knock was missed"],
        ["finishes a meeting note", "proposed tasks arrive for approval", "30 minutes"],
        ["\u2014", "the morning briefing", "9am, give or take GitHub's queue"],
    ], [128, CW - 128 - 118, 118], M, y) + 12

    note(c, M, y, CW, "None of this is instant, and that was the trade",
         "Removing the server removed the thing that could react in real time. Everything above is the price of "
         "having nothing to pay for, patch, or keep alive.")


# ----- page 6: failure ------------------------------------------------------------------------
def page6(c):
    page_chrome(c, 6, "When a part fails",
                "What each failure looks like from the outside, and what already covers it.")
    y = TOP - 4

    y -= heading(c, "Covered", M, y)
    y -= table(c, [
        ["If this happens", "What you would see", "What catches it"],
        ["<b>Slack is down</b>", "messages arrive late, marked <i>delayed: saved 2 h ago</i>",
         "they are saved before they are sent, and retried with growing gaps for up to 24 hours"],
        ["<b>Notion is down</b>", "one lane does nothing that cycle",
         "each lane is wrapped on its own, so the other carries on; the next run catches up"],
        ["<b>Two runs overlap</b>", "nothing unusual",
         "the second run sees the lock and skips; nobody is messaged twice"],
        ["<b>A click arrives twice</b>", "nothing unusual",
         "the second insert is discarded, so a retry cannot mark something Done twice"],
        ["<b>The Worker's knock is lost</b>", "the button takes longer to take effect",
         "the 30-minute run drains clicks too \u2014 late, never lost"],
        ["<b>The routine never runs</b>", "notes are read by a cheaper model instead",
         "the ordinary poll does the reading when no routine has"],
        ["<b>Tasks depend in a circle</b>", "the lead is told, in plain words, which ones",
         "the change is refused rather than half-applied"],
        ["<b>A voice cannot be named</b>", "the task arrives with the owner blank",
         "unassigned is a correct answer; wrongly assigned is not"],
    ], [104, 150, CW - 254], M, y) + 14

    y -= heading(c, "Not covered \u2014 worth knowing before it bites", M, y)
    y -= table(c, [
        ["If this happens", "What you would see", "What it needs"],
        ["<b>The month's Actions minutes<br/>run out</b>",
         "<b>nothing at all.</b> Ops Brain stops until the next billing cycle",
         "headroom or a spending limit. The 30-minute cycle alone is ~73% of the free allowance"],
        ["<b>The Worker is down</b>", "buttons visibly fail in Slack",
         "a transient blip retries itself; a real outage needs the Worker back"],
        ["<b>A Notion automation pauses itself</b><br/>after repeated failures",
         "that trigger stops firing, quietly", "the same: somebody noticing"],
        ["<b>A Notion workspace owner<br/>reads a founder page</b>", "nothing \u2014 it is allowed on every plan",
         "not a software problem. Check who holds that role"],
    ], [128, 142, CW - 270], M, y,
        [("BACKGROUND", (0, 1), (-1, 1), colors.HexColor("#fdecea"))]) + 14

    note(c, M, y, CW, "The pattern underneath all of this",
         "Every part is built to fail in the direction of <i>late</i> rather than <i>wrong</i>. A message waits "
         "rather than going to the wrong person; a task stays unassigned rather than guessing; a change is refused "
         "rather than half-applied. The one failure that breaks the pattern is the red row above — it fails in "
         "the direction of <i>nothing at all</i>, which is why it is the only thing here a person has to watch for.",
         stroke=LATEC)


def build():
    c = canvas.Canvas(str(OUT), pagesize=A4)
    c.setTitle("Ops Brain \u2014 how it is put together")
    for page in (page1, page2, page3, page4, page5, page6):
        page(c)
        c.showPage()
    c.save()
    print(f"wrote {OUT} ({TOTAL_PAGES} pages)")


if __name__ == "__main__":
    build()
