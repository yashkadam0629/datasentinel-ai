"""Incident reports (JSON / CSV / PDF), built only from persisted facts."""
from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from database.models import Incident, Pipeline
from database.repositories import incident_detail
from services.pipeline_service import dependency_graph, iso


def build_report(db: Session, incident: Incident) -> dict[str, Any]:
    d = incident_detail(db, incident)
    pipe = db.get(Pipeline, incident.pipeline_id)
    fixes = d["fixes"]
    current = next((f for f in fixes if f["id"] == d["current_fix_id"]), None)
    graph = dependency_graph(db)
    node = next((n for n in graph["nodes"] if n["id"] == incident.pipeline_id), {})
    ex = d["execution"] or {}
    resolved = incident.status == "resolved"
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "incident": d["incident"],
        "pipeline": {"name": pipe.name, "run_source": ex.get("run_source"), "source": pipe.source, "destination": pipe.destination},
        "executive_summary": (f"{d['incident']['title']} was detected at {d['incident']['detected_at']}. "
                              f"Status: {incident.status}. "
                              + (f"Root cause: {incident.root_cause_summary}" if incident.root_cause_summary else "Root cause not established.")),
        "detection": d["anomalies"],
        "execution": {k: ex.get(k) for k in ("status", "records_in", "records_out", "duration_seconds", "quality_score",
                                              "failed_task", "scenario", "label")},
        "business_impact": {"downstream_pipelines_at_risk": node.get("at_risk_downstream", []),
                            "estimated_impact": (d["root_cause"] or {}).get("impact"),
                            "note": "Impact is derived from measured record counts and the dependency graph; no monetary value is assumed."},
        "root_cause": d["root_cause"], "log_findings": d["log_findings"], "data_quality": d["data_quality"],
        "documentation_evidence": [{"source": c.get("source"), "section": c.get("section"), "relevance": c.get("relevance")}
                                   for c in ((d["rag_evidence"] or {}).get("chunks") or [])],
        "fix": None if current is None else {k: current[k] for k in ("version", "stage", "target_file", "diff", "explanation",
                                                                      "confidence", "edited_by_human", "what_if")},
        "validation": None if current is None else current["validation"],
        "approvals": [] if current is None else current["approvals"],
        "post_execution": None if current is None else current["post_execution"],
        "escalation_reason": d["escalation_reason"],
        "timeline": d["timeline"],
        "resolution": {"resolved": resolved, "resolved_at": iso(incident.resolved_at),
                       "time_to_resolve_seconds": (incident.resolved_at - incident.detected_at).total_seconds() if resolved else None},
        "recommendations": _recommendations(incident, d),
    }


def _recommendations(inc: Incident, d: dict[str, Any]) -> list[str]:
    out = []
    if inc.status == "escalated":
        out.append("Resolve the upstream data issue described in the root cause, then re-run the pipeline.")
    if inc.status == "awaiting_approval":
        out.append("Review the diff and validation results, then approve or reject the proposed fix.")
    if inc.status == "resolved":
        out.append("Keep the data-quality and record-count monitors enabled to catch a recurrence.")
    if d["data_quality"] and d["data_quality"].get("row_loss"):
        out.append("Add an alert on row loss between pipeline stages.")
    return out


def to_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["section", "field", "value"])
    inc = report["incident"]
    for k in ("id", "title", "severity", "problem_type", "status", "detected_at", "resolved_at", "root_cause"):
        w.writerow(["incident", k, inc.get(k)])
    for k, v in report["execution"].items():
        w.writerow(["execution", k, v])
    for a in report["detection"]:
        w.writerow(["anomaly", a["type"], f"expected={a['expected']} actual={a['actual']} dev%={a['deviation_pct']} method={a['method']}"])
    if report["fix"]:
        for k in ("version", "stage", "target_file", "confidence"):
            w.writerow(["fix", k, report["fix"][k]])
    if report["validation"]:
        for c in report["validation"]["checks"]:
            w.writerow(["validation", c["name"], f"{'PASS' if c['passed'] else 'FAIL'}: {c.get('detail', '')}"])
    for a in report["approvals"]:
        w.writerow(["approval", a["decision"], f"{a['user']} @ {a['created_at']}: {a.get('reason') or ''}"])
    for t in report["timeline"]:
        w.writerow(["timeline", t["agent"], f"{t['created_at']} [{t['status']}] {t['message']}"])
    return buf.getvalue()


def to_pdf(report: dict[str, Any]) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, Preformatted, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    ss = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"Incident report {report['incident']['id']}")
    P = lambda t, s="BodyText": Paragraph(escape(str(t)), ss[s])  # noqa: E731
    story = [P("DataSentinel AI - Incident Report", "Title"), P(report["incident"]["title"], "Heading2"),
             P(f"Generated {report['generated_at']}"), Spacer(1, 6), P("Executive summary", "Heading3"), P(report["executive_summary"])]

    def table(rows, widths=None):
        t = Table([[Paragraph(escape(str(c)), ss["BodyText"]) for c in r] for r in rows], colWidths=widths, repeatRows=1)
        t.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.grey), ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E5E7EB")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        return t

    inc = report["incident"]
    story += [P("Incident", "Heading3"), table([["Field", "Value"], ["Severity", inc["severity"]], ["Status", inc["status"]],
                                                ["Pipeline", report["pipeline"]["name"]], ["Run source", report["pipeline"]["run_source"]],
                                                ["Detected", inc["detected_at"]], ["Resolved", inc["resolved_at"] or "not resolved"]],
                                               [40 * mm, 130 * mm])]
    if report["detection"]:
        story += [P("Detection", "Heading3"), table([["Type", "Method", "Expected", "Actual", "Deviation %"]] + [
            [a["type"], a["method"], a["expected"], a["actual"], a["deviation_pct"]] for a in report["detection"]])]
    rc = report["root_cause"]
    if rc:
        story += [P("Root cause", "Heading3"), P(f"{rc['root_cause']} (confidence {rc['confidence']:.0%})")]
        if rc.get("confirmed_facts"):
            story += [P("Confirmed facts: " + "; ".join(map(str, rc["confirmed_facts"])))]
        if rc.get("hypotheses"):
            story += [P("Hypotheses (unconfirmed): " + "; ".join(map(str, rc["hypotheses"])))]
    imp = report["business_impact"]
    story += [P("Impact", "Heading3"), P(imp.get("estimated_impact") or "Not quantified."),
              P("Downstream at risk: " + (", ".join(imp["downstream_pipelines_at_risk"]) or "none"))]
    if report["fix"]:
        f = report["fix"]
        story += [P(f"Proposed fix v{f['version']} ({f['stage']}, confidence {f['confidence']:.0%})", "Heading3"),
                  P(f["explanation"]), Preformatted((f["diff"] or "")[:4000], ss["Code"])]
    if report["validation"]:
        story += [P("Validation", "Heading3"), table([["Check", "Result", "Detail"]] + [
            [c["name"], "PASS" if c["passed"] else "FAIL", c.get("detail", "")] for c in report["validation"]["checks"]],
            [55 * mm, 20 * mm, 95 * mm])]
    if report["approvals"]:
        story += [P("Approvals", "Heading3"), table([["Decision", "User", "When", "Reason"]] + [
            [a["decision"], a["user"], a["created_at"], a.get("reason") or ""] for a in report["approvals"]])]
    if report["post_execution"]:
        story += [P("Post-execution verification", "Heading3"), P(report["post_execution"].get("summary") or "")]
    if report["timeline"]:
        story += [P("Agent timeline", "Heading3"), table([["Time", "Agent", "Status", "Message"]] + [
            [t["created_at"], t["agent"], t["status"], t["message"]] for t in report["timeline"]], [38 * mm, 32 * mm, 18 * mm, 82 * mm])]
    if report["recommendations"]:
        story += [P("Recommendations", "Heading3")] + [P("- " + r) for r in report["recommendations"]]
    doc.build(story)
    return buf.getvalue()
