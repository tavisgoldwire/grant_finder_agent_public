"""
report.py - HTML email report builder with tiered layout.

Generates a polished email digest with:
  - Grant Finder mascot header (embedded base64 PNG)
  - Summary stats bar (top picks, deadlines, available funding)
  - Deadline alert banner for grants due within 30 days
  - Tiered sections: Top Picks (>=75%), Good Matches (60-74%), Worth a Look (50-59%)
  - Color-coded match score badges
  - Clean metadata badges (amount, deadline, source)

Integration:
  html = build_report(grants, profile, mascot_path="assets/Grant_Finder.png")
"""

import base64
import os
import logging
from datetime import datetime
from typing import Optional

logger = logging.getLogger(__name__)


# ── Source label humanizer ───────────────────────────────────────────────

SOURCE_LABELS = {
    "grants_gov": "Grants.gov",
    "nsf": "NSF",
    "nih_reporter": "NIH Reporter",
    "newsletter_inbox": "Email Newsletter",
    "uf_biology": "UF Biology Dept",
    "uf_clas": "UF CLAS",
    "uf_graduate_school": "UF Grad School",
    "esa_awards": "Ecological Society of America",
    "asm_awards": "ASM Awards",
    "wildlife_society": "The Wildlife Society",
    "scb_awards": "Soc. for Conservation Biology",
    "sigma_xi": "Sigma Xi",
    "animal_behavior_society": "Animal Behavior Society",
    "aza_cgf": "AZA Conservation Grants",
    "aza_other_funding": "AZA Funding List",
    "zoo_miami": "Zoo Miami",
    "disney_conservation": "Disney Conservation Fund",
    "san_diego_zoo": "San Diego Zoo Wildlife",
    "terra_viva": "Terra Viva Grants Directory",
    "microbiome_grants_list": "Microbiome Insights",
    "duke_ecology_funding": "Duke Ecology Funding List",
    "montana_state_funding": "MSU Ecology Funding List",
    "explorers_club": "Explorers Club",
    "national_geographic": "National Geographic",
    "garden_club_america": "Garden Club of America",
    "florida_wildlife_commission": "FL Fish & Wildlife",
    "noster_prize": "NOSTER/Science Prize",
    "oxford_nanopore_grants": "Oxford Nanopore",
    "chester_zoo": "Chester Zoo",
    "smithsonian_fellowships": "Smithsonian",
}


def humanize_source(source_name: str) -> str:
    """Convert internal source keys to human-readable labels."""
    if source_name in SOURCE_LABELS:
        return SOURCE_LABELS[source_name]
    if source_name.startswith("auto_"):
        return "Web Discovery"
    return source_name.replace("_", " ").title()


# ── Template fragments ───────────────────────────────────────────────────

EMAIL_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Grant Finder Weekly Digest</title>
</head>
<body style="margin:0; padding:0; background-color:#f4f1ec; font-family: 'Georgia', 'Times New Roman', serif;">
<table role="presentation" width="100%%" cellspacing="0" cellpadding="0" border="0" style="background-color:#f4f1ec;">
<tr><td align="center" style="padding: 20px 10px;">
<table role="presentation" width="640" cellspacing="0" cellpadding="0" border="0" style="background-color:#ffffff; border-radius:12px; overflow:hidden; box-shadow: 0 2px 12px rgba(0,0,0,0.08);">

%(mascot_section)s

<tr>
<td style="background-color: #1a1a2e; padding: 24px 32px;">
  <table role="presentation" width="100%%" cellspacing="0" cellpadding="0" border="0">
  <tr>
  <td>
    <h1 style="margin:0; font-size:26px; font-weight:700; color:#f5e6d3; font-family: 'Georgia', serif; letter-spacing: 0.5px;">Grant Finder Weekly Digest</h1>
    <p style="margin:6px 0 0 0; font-size:14px; color:#a89882; font-family: 'Helvetica Neue', Arial, sans-serif;">Generated %(date)s for <strong style="color:#d4a574;">%(researcher_name)s</strong></p>
  </td>
  <td align="right" valign="top" style="padding-top:4px;">
    <table role="presentation" cellspacing="0" cellpadding="0" border="0">
    <tr><td style="background-color:#d4a574; border-radius:20px; padding: 8px 16px;">
      <span style="font-size:13px; font-weight:600; color:#1a1a2e; font-family: 'Helvetica Neue', Arial, sans-serif;">%(total_matches)s matches</span>
    </td></tr>
    </table>
  </td>
  </tr>
  </table>
</td>
</tr>

<tr>
<td style="background-color:#f8f5f0; padding: 16px 32px; border-bottom: 1px solid #e8e0d5;">
  <table role="presentation" width="100%%" cellspacing="0" cellpadding="0" border="0">
  <tr>
  <td width="33%%" align="center" style="padding: 8px;">
    <p style="margin:0; font-size:28px; font-weight:700; color:#1a1a2e; font-family: 'Georgia', serif;">%(top_picks_count)s</p>
    <p style="margin:2px 0 0 0; font-size:11px; color:#8a7a6a; font-family: 'Helvetica Neue', Arial, sans-serif; text-transform:uppercase; letter-spacing:1px;">Top Picks</p>
  </td>
  <td width="33%%" align="center" style="padding: 8px; border-left: 1px solid #e0d5c8; border-right: 1px solid #e0d5c8;">
    <p style="margin:0; font-size:28px; font-weight:700; color:#1a1a2e; font-family: 'Georgia', serif;">%(deadline_soon_count)s</p>
    <p style="margin:2px 0 0 0; font-size:11px; color:#8a7a6a; font-family: 'Helvetica Neue', Arial, sans-serif; text-transform:uppercase; letter-spacing:1px;">Deadlines Soon</p>
  </td>
  <td width="33%%" align="center" style="padding: 8px;">
    <p style="margin:0; font-size:28px; font-weight:700; color:#1a1a2e; font-family: 'Georgia', serif;">%(total_amount_str)s</p>
    <p style="margin:2px 0 0 0; font-size:11px; color:#8a7a6a; font-family: 'Helvetica Neue', Arial, sans-serif; text-transform:uppercase; letter-spacing:1px;">Available Funding</p>
  </td>
  </tr>
  </table>
</td>
</tr>

%(deadline_alerts_section)s

%(new_finds_section)s

<tr>
<td style="padding: 28px 32px 8px 32px;">
  <h2 style="margin:0; font-size:18px; font-weight:700; color:#1a1a2e; font-family: 'Georgia', serif;">&#11088; Top Picks</h2>
  <p style="margin:4px 0 0 0; font-size:12px; color:#8a7a6a; font-family: 'Helvetica Neue', Arial, sans-serif;">Strongest matches for your research profile (&ge;75%% confidence)</p>
</td>
</tr>
%(top_picks_rows)s

<tr>
<td style="padding: 28px 32px 8px 32px;">
  <h2 style="margin:0; font-size:18px; font-weight:700; color:#1a1a2e; font-family: 'Georgia', serif;">&#128270; Good Matches</h2>
  <p style="margin:4px 0 0 0; font-size:12px; color:#8a7a6a; font-family: 'Helvetica Neue', Arial, sans-serif;">Worth exploring (60&ndash;74%% confidence)</p>
</td>
</tr>
%(good_matches_rows)s

%(worth_a_look_section)s

<tr>
<td style="background-color:#1a1a2e; padding: 24px 32px;">
  <p style="margin:0; font-size:11px; color:#a89882; font-family: 'Helvetica Neue', Arial, sans-serif; line-height:1.6;">
    Generated by <strong style="color:#d4a574;">Grant Finder</strong> &mdash; your AI research funding agent.<br>
    Confidence scores are estimated relevance to your profile. Always verify eligibility before applying.<br>
    <span style="color:#6a5a4a;">%(source_count)s sources searched</span>
  </p>
</td>
</tr>

</table>
</td></tr>
</table>
</body>
</html>"""


def _days_until(deadline_str) -> Optional[int]:
    if not deadline_str:
        return None
    try:
        dt = datetime.fromisoformat(deadline_str)
        return (dt - datetime.now()).days
    except (ValueError, TypeError):
        return None


def _score_colors(score):
    if score >= 80: return "#e8f5e9", "#1b5e20", "#4caf50"
    if score >= 70: return "#e8f5e9", "#2e7d32", "#66bb6a"
    if score >= 60: return "#fff8e1", "#f57f17", "#ffa000"
    if score >= 50: return "#fff3e0", "#e65100", "#ff8f00"
    return "#fafafa", "#757575", "#bdbdbd"


def _format_amount(amt_min, amt_max):
    def fmt(n):
        if n >= 1_000_000: return "${:.1f}M".format(n / 1_000_000)
        return "${:,.0f}".format(n)
    if amt_max:
        if amt_min and amt_min != amt_max:
            return fmt(amt_min) + " - " + fmt(amt_max)
        return fmt(amt_max)
    if amt_min:
        return fmt(amt_min)
    return None


def _render_grant_row(g):
    score = g.get("confidence", 0)
    sc_bg, sc_color, sc_label = _score_colors(score)
    title = (g.get("title") or "Unknown")[:80]
    url = g.get("url", "#")
    rationale = g.get("rationale", "")

    # Amount badge
    amt_str = _format_amount(g.get("amount_min"), g.get("amount_max"))
    amt_html = ('<td style="padding-right:8px;"><span style="display:inline-block; '
                'background-color:#e8f5e9; color:#2e7d32; font-size:11px; font-weight:600; '
                'padding:3px 10px; border-radius:12px; font-family:\'Helvetica Neue\', '
                'Arial, sans-serif;">' + amt_str + '</span></td>') if amt_str else ""

    # Deadline badge
    days = _days_until(g.get("deadline"))
    if days is not None:
        dl_text = g["deadline"][:10]
        if days <= 14:
            dl_bg, dl_color = "#ffebee", "#c62828"
            dl_text += " (" + str(days) + "d left)"
        elif days <= 30:
            dl_bg, dl_color = "#fff3e0", "#e65100"
            dl_text += " (" + str(days) + "d)"
        else:
            dl_bg, dl_color = "#f5f5f5", "#616161"
    else:
        dl_text = "Rolling / TBD"
        dl_bg, dl_color = "#e3f2fd", "#1565c0"

    dl_html = ('<td style="padding-right:8px;"><span style="display:inline-block; '
               'background-color:' + dl_bg + '; color:' + dl_color + '; font-size:11px; '
               'font-weight:600; padding:3px 10px; border-radius:12px; '
               'font-family:\'Helvetica Neue\', Arial, sans-serif;">' + dl_text + '</span></td>')

    # Source badge
    src_display = humanize_source(g.get("source_name", ""))
    src_html = ('<td><span style="display:inline-block; background-color:#f0ebe4; '
                'color:#6a5a4a; font-size:10px; padding:3px 10px; border-radius:12px; '
                'font-family:\'Helvetica Neue\', Arial, sans-serif;">via '
                + src_display + '</span></td>') if src_display else ""

    return (
        '<tr><td style="padding: 8px 32px;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
        'style="background-color:#fdfcfa; border:1px solid #ede7df; border-radius:8px; overflow:hidden;">'
        '<tr><td style="padding: 16px 20px;">'
        '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0"><tr>'
        '<td width="56" valign="top" style="padding-right:16px;">'
        '<table role="presentation" cellspacing="0" cellpadding="0" border="0">'
        '<tr><td align="center" style="background-color:' + sc_bg + '; border-radius:8px; padding:8px 4px; width:52px;">'
        '<p style="margin:0; font-size:20px; font-weight:700; color:' + sc_color + '; '
        'font-family:\'Helvetica Neue\', Arial, sans-serif;">' + str(score) + '%</p>'
        '<p style="margin:1px 0 0 0; font-size:8px; color:' + sc_label + '; '
        'font-family:\'Helvetica Neue\', Arial, sans-serif; text-transform:uppercase; '
        'letter-spacing:0.5px;">match</p>'
        '</td></tr></table></td>'
        '<td valign="top">'
        '<p style="margin:0; font-size:15px; font-weight:700; color:#1a1a2e; '
        'font-family:\'Georgia\', serif; line-height:1.3;">'
        '<a href="' + url + '" style="color:#1a1a2e; text-decoration:none;">' + title + '</a></p>'
        '<p style="margin:6px 0 0 0; font-size:12px; color:#6a5a4a; '
        'font-family:\'Helvetica Neue\', Arial, sans-serif; line-height:1.5;">'
        + rationale + '</p>'
        '<table role="presentation" cellspacing="0" cellpadding="0" border="0" style="margin-top:10px;">'
        '<tr>' + amt_html + dl_html + src_html + '</tr></table>'
        '</td></tr></table>'
        '</td></tr></table></td></tr>'
        '<tr><td style="height:4px;"></td></tr>'
    )


def _render_deadline_alerts(grants):
    urgent = []
    for g in grants:
        days = _days_until(g.get("deadline"))
        if days is not None and 0 < days <= 30:
            urgent.append((g, days))
    if not urgent:
        return ""
    urgent.sort(key=lambda x: x[1])
    items = ""
    for g, days in urgent[:5]:
        label = str(days) + " day" + ("s" if days != 1 else "") + " left"
        items += ('<p style="margin:6px 0 0 0; font-size:13px; color:#4e342e; '
                  'font-family:\'Helvetica Neue\', Arial, sans-serif;">'
                  '<strong>' + g.get("title", "")[:60] + '</strong> &mdash; '
                  + g.get("deadline", "")[:10] + ' (' + label + ')</p>')
    return ('<tr><td style="padding: 20px 32px 0 32px;">'
            '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" border="0" '
            'style="background-color:#fff3e0; border:1px solid #ffcc80; border-radius:8px;">'
            '<tr><td style="padding: 14px 20px;">'
            '<p style="margin:0; font-size:14px; font-weight:700; color:#e65100; '
            'font-family:\'Helvetica Neue\', Arial, sans-serif;">&#9200; Upcoming Deadlines</p>'
            + items + '</td></tr></table></td></tr>')


def _load_mascot(mascot_path):
    if not mascot_path:
        # Try default location
        project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        mascot_path = os.path.join(project_root, "assets", "Grant_Finder.png")

    if os.path.exists(mascot_path):
        try:
            with open(mascot_path, "rb") as f:
                b64 = base64.b64encode(f.read()).decode()
            return ('<tr><td style="padding: 0;">'
                    '<img src="data:image/png;base64,' + b64 + '" alt="Grant Finder" '
                    'width="640" style="display:block; width:100%%; max-width:640px; '
                    'height:auto; border-radius: 12px 12px 0 0;" />'
                    '</td></tr>')
        except Exception as e:
            logger.warning("Failed to load mascot: %s", e)
    return ""


def _no_results(message):
    return ('<tr><td style="padding: 8px 32px;">'
            '<p style="font-size:13px; color:#8a7a6a; font-family:\'Helvetica Neue\', '
            'Arial, sans-serif; font-style:italic;">' + message + '</p></td></tr>')


# ── Public API ───────────────────────────────────────────────────────────

def build_report(grants, profile, mascot_path=None, source_count=0):
    """
    Build the full HTML email report.

    Args:
        grants: list of grant dicts with is_new flag for new finds
        profile: researcher profile dict
        mascot_path: path to Grant_Finder.png (auto-detected if None)
        source_count: number of sources searched
    """
    name = profile.get("name", "Researcher")
    date = datetime.now().strftime("%B %d, %Y")

    grants_sorted = sorted(grants, key=lambda g: g.get("confidence", 0), reverse=True)

    # Separate new finds (discovered this run)
    new_finds = [g for g in grants_sorted if g.get("is_new")]
    
    top_picks = [g for g in grants_sorted if g.get("confidence", 0) >= 75]
    good_matches = [g for g in grants_sorted if 60 <= g.get("confidence", 0) < 75]
    worth_a_look = [g for g in grants_sorted if 50 <= g.get("confidence", 0) < 60]
    all_shown = top_picks + good_matches + worth_a_look

    # New Finds section
    if new_finds:
        nf_rows = "".join(_render_grant_row(g) for g in new_finds[:10])
        new_finds_section = (
            '<tr><td style="padding: 28px 32px 8px 32px;">'
            '<h2 style="margin:0; font-size:18px; font-weight:700; color:#1a1a2e; '
            'font-family: \'Georgia\', serif;">&#9889; New Finds This Week</h2>'
            '<p style="margin:4px 0 0 0; font-size:12px; color:#8a7a6a; '
            'font-family: \'Helvetica Neue\', Arial, sans-serif;">'
            'Freshly discovered grants added to your library</p>'
            '</td></tr>' + nf_rows
        )
    else:
        new_finds_section = ""

    # Stats
    dl_soon = sum(1 for g in all_shown
                  if _days_until(g.get("deadline")) is not None
                  and 0 < _days_until(g.get("deadline")) <= 30)

    amts = []
    for g in top_picks + good_matches:
        a = g.get("amount_max") or g.get("amount_min")
        if a and isinstance(a, (int, float)) and a > 0:
            amts.append(a)
    total_amt = sum(amts)
    total_amt_str = _format_amount(total_amt, None) if total_amt > 0 else chr(8212)

    # Render
    top_rows = "".join(_render_grant_row(g) for g in top_picks) if top_picks else \
        _no_results("No top picks this week. Check back next digest!")
    good_rows = "".join(_render_grant_row(g) for g in good_matches) if good_matches else \
        _no_results("No additional matches this week.")

    if worth_a_look:
        wal_rows = "".join(_render_grant_row(g) for g in worth_a_look[:10])
        wal_section = ('<tr><td style="padding: 28px 32px 8px 32px;">'
                       '<h2 style="margin:0; font-size:18px; font-weight:700; color:#1a1a2e; '
                       'font-family: \'Georgia\', serif;">&#128218; Worth a Look</h2>'
                       '<p style="margin:4px 0 0 0; font-size:12px; color:#8a7a6a; '
                       'font-family: \'Helvetica Neue\', Arial, sans-serif;">'
                       'Possible fits (50-59%% confidence)</p>'
                       '</td></tr>' + wal_rows)
    else:
        wal_section = ""

    if source_count == 0:
        source_count = len(set(g.get("source_name", "") for g in grants))

    return EMAIL_TEMPLATE % {
        "mascot_section": _load_mascot(mascot_path),
        "date": date,
        "researcher_name": name,
        "total_matches": len(all_shown),
        "top_picks_count": len(top_picks),
        "deadline_soon_count": dl_soon,
        "total_amount_str": total_amt_str,
        "deadline_alerts_section": _render_deadline_alerts(all_shown),
        "new_finds_section": new_finds_section,
        "top_picks_rows": top_rows,
        "good_matches_rows": good_rows,
        "worth_a_look_section": wal_section,
        "source_count": source_count,
    }
