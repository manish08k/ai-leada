"""
Lead Pipeline Dashboard
Local web UI over leads.db: funnel overview, review queue with one-click
approve, full lead list with status filter, win/loss marking.

Run:
    python dashboard.py
Then open http://127.0.0.1:5000
"""
from flask import Flask, render_template_string, redirect, url_for, request

from agents.lead_store import LeadStore
import freelance_pipeline as pipeline

app = Flask(__name__)
store = LeadStore()

BASE = """
<!doctype html>
<html>
<head>
<title>Lead Pipeline</title>
<style>
  body { font-family: -apple-system, sans-serif; max-width: 1000px; margin: 30px auto; padding: 0 20px; color: #1a1a1a; }
  h1 { font-size: 20px; margin-bottom: 4px; }
  nav a { margin-right: 16px; color: #2563eb; text-decoration: none; font-size: 14px; }
  nav { margin-bottom: 24px; border-bottom: 1px solid #e5e5e5; padding-bottom: 12px; }
  .stats { display: flex; gap: 12px; margin-bottom: 24px; flex-wrap: wrap; }
  .stat { background: #f5f5f5; border-radius: 8px; padding: 10px 16px; }
  .stat b { display: block; font-size: 22px; }
  .stat span { font-size: 12px; color: #666; text-transform: uppercase; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid #eee; }
  th { color: #666; font-weight: 600; font-size: 12px; text-transform: uppercase; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 11px; }
  .b-new, .b-drafted { background: #dbeafe; color: #1e40af; }
  .b-sent { background: #fef3c7; color: #92400e; }
  .b-replied { background: #d1fae5; color: #065f46; }
  .b-won { background: #d1fae5; color: #065f46; font-weight: 600; }
  .b-lost { background: #fee2e2; color: #991b1b; }
  .b-low_priority { background: #f3f4f6; color: #6b7280; }
  .btn { display: inline-block; padding: 4px 10px; border-radius: 6px; font-size: 12px; text-decoration: none; border: none; cursor: pointer; }
  .btn-approve { background: #16a34a; color: white; }
  .btn-won { background: #059669; color: white; }
  .btn-lost { background: #dc2626; color: white; }
  .body-box { white-space: pre-wrap; background: #fafafa; border: 1px solid #eee; border-radius: 6px; padding: 12px; font-size: 13px; margin-top: 8px; }
  .score { font-weight: 600; }
  .empty { color: #999; padding: 20px 0; }
</style>
</head>
<body>
<h1>Lead Pipeline Dashboard</h1>
<nav>
  <a href="/">Overview</a>
  <a href="/leads">All Leads</a>
  <a href="/leads?status=drafted">Review Queue</a>
</nav>
{{ content|safe }}
</body>
</html>
"""


def render(content):
    return render_template_string(BASE, content=content)


def status_badge(status):
    return f'<span class="badge b-{status}">{status}</span>'


@app.route("/")
def overview():
    counts = store.counts_by_status()
    sources = store.counts_by_source()
    top = [l for l in store.top_scored(10) if l["status"] not in ("won", "lost")][:8]

    stats_html = "".join(
        f'<div class="stat"><b>{v}</b><span>{k}</span></div>' for k, v in counts.items()
    )
    if not stats_html:
        stats_html = '<p class="empty">No leads tracked yet. Run discover from the CLI first.</p>'

    sources_rows = "".join(f"<tr><td>{s}</td><td>{n}</td></tr>" for s, n in sources.items())

    top_rows = "".join(
        f'<tr><td><a href="/leads/{l["id"]}">#{l["id"]}</a></td>'
        f'<td class="score">{l["score"]}</td>'
        f'<td>{l["budget"] or "-"}</td>'
        f'<td>{l["title"]}</td>'
        f'<td>{l["source"]}</td>'
        f'<td>{status_badge(l["status"])}</td></tr>'
        for l in top
    )
    if not top_rows:
        top_rows = '<tr><td colspan="6" class="empty">No open leads yet.</td></tr>'

    content = f"""
    <div class="stats">{stats_html}</div>
    <h3>Top open leads by score</h3>
    <table>
      <tr><th>ID</th><th>Score</th><th>Budget</th><th>Title</th><th>Source</th><th>Status</th></tr>
      {top_rows}
    </table>
    <h3 style="margin-top:24px">By source</h3>
    <table><tr><th>Source</th><th>Leads</th></tr>{sources_rows}</table>
    """
    return render(content)


@app.route("/leads")
def leads_list():
    status_filter = request.args.get("status")
    all_leads = store.all_leads()
    if status_filter:
        all_leads = [l for l in all_leads if l["status"] == status_filter]

    rows = "".join(
        f'<tr><td><a href="/leads/{l["id"]}">#{l["id"]}</a></td>'
        f'<td class="score">{l["score"]}</td>'
        f'<td>{l["budget"] or "-"}</td>'
        f'<td>{l["title"]}</td>'
        f'<td>{l["company"] or "-"}</td>'
        f'<td>{l["source"]}</td>'
        f'<td>{status_badge(l["status"])}</td>'
        + (f'<td><form method="post" action="/leads/{l["id"]}/approve" style="display:inline">'
           f'<button class="btn btn-approve">Approve+Send</button></form></td>'
           if l["status"] == "drafted" else "<td></td>")
        + "</tr>"
        for l in all_leads
    )
    if not rows:
        rows = '<tr><td colspan="8" class="empty">No leads match this filter.</td></tr>'

    title = f"Leads: {status_filter}" if status_filter else "All Leads"
    content = f"""
    <h2>{title}</h2>
    <table>
      <tr><th>ID</th><th>Score</th><th>Budget</th><th>Title</th><th>Company</th><th>Source</th><th>Status</th><th></th></tr>
      {rows}
    </table>
    """
    return render(content)


@app.route("/leads/<int:lead_id>")
def lead_detail(lead_id):
    lead = store.get(lead_id)
    if not lead:
        return render(f'<p class="empty">No lead #{lead_id}</p>')

    actions = ""
    if lead["status"] == "drafted":
        actions += (f'<form method="post" action="/leads/{lead_id}/approve" style="display:inline">'
                     f'<button class="btn btn-approve">Approve + Send</button></form> ')
    if lead["status"] not in ("won", "lost"):
        actions += (f'<form method="post" action="/leads/{lead_id}/won" style="display:inline">'
                     f'<button class="btn btn-won">Mark Won</button></form> '
                     f'<form method="post" action="/leads/{lead_id}/lost" style="display:inline">'
                     f'<button class="btn btn-lost">Mark Lost</button></form>')

    content = f"""
    <h2>#{lead["id"]} {lead["title"]}</h2>
    <p>{status_badge(lead["status"])} &nbsp; Score: <b>{lead["score"]}</b>
       &nbsp; Budget: {lead["budget"] or "-"} &nbsp; Source: {lead["source"]}</p>
    <p>Company: {lead["company"] or "-"} &nbsp; Contact: {lead["contact_email"] or "(none — reply via platform)"}</p>
    <p><a href="{lead["source_url"]}" target="_blank">{lead["source_url"]}</a></p>
    <div style="margin: 16px 0">{actions}</div>
    <h4>Draft</h4>
    <p><b>Subject:</b> {lead["draft_subject"] or "-"}</p>
    <div class="body-box">{lead["draft_body"] or "(no draft yet)"}</div>
    <p style="margin-top:16px"><a href="/leads">&larr; back to all leads</a></p>
    """
    return render(content)


@app.route("/leads/<int:lead_id>/approve", methods=["POST"])
def approve(lead_id):
    pipeline.approve_and_send(lead_id)
    return redirect(url_for("lead_detail", lead_id=lead_id))


@app.route("/leads/<int:lead_id>/won", methods=["POST"])
def won(lead_id):
    store.mark_won(lead_id)
    return redirect(url_for("lead_detail", lead_id=lead_id))


@app.route("/leads/<int:lead_id>/lost", methods=["POST"])
def lost(lead_id):
    store.mark_lost(lead_id, request.form.get("reason", ""))
    return redirect(url_for("lead_detail", lead_id=lead_id))


if __name__ == "__main__":
    app.run(debug=False, port=5000)
