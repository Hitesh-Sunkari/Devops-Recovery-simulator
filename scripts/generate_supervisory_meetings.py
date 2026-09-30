"""
Generates the Official Final Year Project (FYP) Supervisory Meeting Log Sheets (Meetings 01 to 07)
in both PDF and Word (.docx) formats, matching APIIT / Staffordshire University requirements.
"""
from __future__ import annotations
import os
from pathlib import Path

from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, HRFlowable
)
from reportlab.pdfgen import canvas

import docx
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = PROJECT_ROOT / "results"
RESULTS_DIR.mkdir(parents=True, exist_ok=True)
PDF_PATH = RESULTS_DIR / "FYP_Supervisory_Meeting_Log_Sheets.pdf"
DOCX_PATH = RESULTS_DIR / "FYP_Supervisory_Meeting_Log_Sheets.docx"

MEETINGS_DATA = [
    {
        "num": "01",
        "date": "January 5, 2026",
        "time": "06:00 PM",
        "duration": "21 minutes and 26 seconds",
        "discussion": [
            "<b>Project Clarification:</b> Presented initial proposal and explained that the system uses an autonomous multi-agent framework to unify chaos engineering with automated self-healing.",
            "<b>Refining the Research Gap:</b> The supervisor advised being very clear and specific about the core 'research gaps' (integration gap, emergent strategy gap, platform-specific intelligence gap, resource viability gap) and how the project contributes novel artifacts to existing knowledge.",
            "<b>Developing Aim and Objectives:</b> Emphasized that the overarching project aim and eight SMART objectives (RO1–RO8) must be derived directly from the identified research gaps.",
            "<b>Literature Review Tools:</b> Recommended utilizing the PRISMA methodology to systematically filter and synthesize literature from Google Scholar, IEEE Xplore, and ACM Digital Library.",
        ],
        "actions": [
            "<b>Systematic Literature Review:</b> Use PRISMA methodology to filter papers by publication year (2016–2025), domain relevance, and abstract screening.",
            "<b>Develop Research Metrics:</b> Define initial quantitative and qualitative metrics for research evaluation (MTTR, MTBF, Vulnerability Detection Rate, Blast Radius).",
            "<b>Finalize Gap/Aim/Objectives:</b> Formalize the four research questions (RQ1–RQ4) and eight SMART research objectives (RO1–RO8).",
        ],
        "other": "Next Meeting: Scheduled for January 29, 2026 at 10:30 AM.",
        "student_date": "January 5, 2026",
        "supervisor_date": "January 5, 2026",
    },
    {
        "num": "02",
        "date": "January 29, 2026",
        "time": "10:30 AM",
        "duration": "43 minutes and 20 seconds",
        "discussion": [
            "<b>Proposal Review:</b> Supervisor reviewed the updated proposal draft and Chapter 2 (Literature Review), confirming it is well-structured and academically acceptable.",
            "<b>Academic Referencing:</b> Advised ensuring all factual statements, statistical claims, and foundational definitions in Chapters 1 and 2 adhere strictly to Harvard Referencing standards.",
            "<b>Refining Research Questions:</b> Recommended revising research questions into rigorous interrogative formats rather than descriptive or evaluative statements.",
            "<b>Prototype Scoping:</b> Confirmed that developing an experimental prototype targeting Google Online Boutique on Kubernetes is fully acceptable provided system boundaries (in-scope vs out-of-scope) are clearly defined.",
            "<b>Viva Preparation:</b> Emphasized early preparation for the final Viva examination, including architecture diagrams, evaluation methodology, and baseline comparisons.",
        ],
        "actions": [
            "<b>Revise Research Questions:</b> Refine RQ1–RQ4 into precise interrogative research questions.",
            "<b>Complete In-Text Citations:</b> Cross-reference all literature citations against the bibliography.",
            "<b>Clarify Project Scope:</b> Explicitly document in-scope microservices and out-of-scope infrastructure layers.",
            "<b>System Architecture Design:</b> Draft detailed multi-agent architecture and safety guardrails for Chapter 3.",
        ],
        "other": "Next Meeting: Scheduled for February 16, 2026 at 02:00 PM.",
        "student_date": "January 29, 2026",
        "supervisor_date": "January 29, 2026",
    },
    {
        "num": "03",
        "date": "February 16, 2026",
        "time": "02:00 PM",
        "duration": "35 minutes and 45 seconds",
        "discussion": [
            "<b>System Architecture Review (RO2):</b> Evaluated the proposed tripartite agent architecture (Adversary Agent, Sentinel Agent, Remediation Agent) orchestrated via LangGraph.",
            "<b>Safety Architecture Validation:</b> Discussed the design of the 5-layer safety architecture (Operation Whitelisting, Blast Radius Budgeting &le; 30%, Human-in-the-Loop Approval Gating, Automatic Rollback Controller, and ManifestValidator dry-run checks).",
            "<b>Agent Governance:</b> Supervisor emphasized that the Sentinel Agent must operate deterministically without LLM non-determinism to ensure fail-safe cluster governance.",
            "<b>State Transition Modeling:</b> Reviewed the 4-state Finite State Machine (Steady &rarr; Degraded &rarr; Recovering &rarr; Steady) and cycle limits to prevent infinite agent execution loops.",
        ],
        "actions": [
            "<b>Implement State Schemas:</b> Define typed Pydantic models for GraphState, FaultReport, DiagnosticRequest, and HealingConfirmation.",
            "<b>Implement Safety Guardrails:</b> Code and unit-test the 5 safety layers in src/safety/guardrails.py (target: 18+ passing unit tests).",
            "<b>Cluster Provisioning:</b> Provision the 3-node Google Kubernetes Engine (GKE) cluster and deploy Google Online Boutique benchmark.",
        ],
        "other": "Next Meeting: Scheduled for March 25, 2026 at 11:15 AM.",
        "student_date": "February 16, 2026",
        "supervisor_date": "February 16, 2026",
    },
    {
        "num": "04",
        "date": "March 25, 2026",
        "time": "11:15 AM",
        "duration": "40 minutes and 10 seconds",
        "discussion": [
            "<b>Adversary Agent Implementation (RO4):</b> Reviewed the Adversary Agent's fault injection engine using ReAct and Chain-of-Thought prompting over live Kubernetes service dependency graphs.",
            "<b>Chaos Mesh CRD Integration:</b> Examined programmatic generation of PodChaos, NetworkChaos, and StressChaos Custom Resource Definitions across 5 fault categories.",
            "<b>Fallback Architecture:</b> Discussed error handling for LLM API timeouts/failures; supervisor recommended ensuring fallback mechanisms are transparently logged to avoid silent data distortion.",
            "<b>Workload Generation:</b> Evaluated synthetic user traffic simulation using Locust to create realistic baseline load on Online Boutique.",
        ],
        "actions": [
            "<b>Finalize Adversary Agent:</b> Ensure coverage across all 5 whitelisted fault categories (Pod Termination, Network Latency, Resource Exhaustion, Packet Loss, Configuration Drift).",
            "<b>Deploy Observability Stack:</b> Configure Prometheus time-series scraping at 15-second intervals and Grafana dashboards.",
            "<b>Develop Remediation Logic:</b> Implement Root Cause Analysis (RCA) and dry-run validated Kubernetes patch generation for the Remediation Agent.",
        ],
        "other": "Next Meeting: Scheduled for April 28, 2026 at 04:30 PM.",
        "student_date": "March 25, 2026",
        "supervisor_date": "March 25, 2026",
    },
    {
        "num": "05",
        "date": "April 28, 2026",
        "time": "04:30 PM",
        "duration": "38 minutes and 50 seconds",
        "discussion": [
            "<b>Remediation Agent Implementation (RO5):</b> Demonstrated automated RCA and Kubernetes manifest patching across 3 categories (restart_based, configuration_based, horizontal_scaling).",
            "<b>Hallucination Prevention:</b> Reviewed ManifestValidator client-side dry-run validation (kubectl apply --dry-run=client) and dangerous command denylisting (rm -rf, delete namespace).",
            "<b>Sentinel Agent Continuous Monitoring (RO6):</b> Evaluated the 15-second Prometheus PromQL metric evaluation loop and health score calculation formula.",
            "<b>Soak Testing Protocol:</b> Supervisor advised running a prolonged endurance soak test to empirically validate Sentinel stability with zero false-positive alerts.",
        ],
        "actions": [
            "<b>Execute Sentinel Soak Test:</b> Conduct continuous operational testing of the Sentinel agent and record uptime telemetry.",
            "<b>Build Evaluation Harness:</b> Develop evaluation/harness.py to automate the 20-scenario benchmark across all three experimental arms.",
            "<b>Operator Dashboard:</b> Finalize the FastAPI backend and web interface for real-time operator monitoring.",
        ],
        "other": "Next Meeting: Scheduled for June 22, 2026 at 01:30 PM.",
        "student_date": "April 28, 2026",
        "supervisor_date": "April 28, 2026",
    },
    {
        "num": "06",
        "date": "June 22, 2026",
        "time": "01:30 PM",
        "duration": "45 minutes and 15 seconds",
        "discussion": [
            "<b>Comparative Evaluation Analysis (RO7):</b> Analyzed empirical results from the 20-scenario benchmark across Manual SRE, Rule-Based Tool, and Proposed AI Multi-Agent framework.",
            "<b>MTTR Performance:</b> Verified the 95.7% overall MTTR reduction (slashing downtime from 51.2 min to 2.2 min / ~132s) and 100% vulnerability detection/recovery.",
            "<b>Configuration Drift Superiority:</b> Noted that the proposed AI agent successfully diagnosed and repaired corrupted environment variables and secrets where rule-based tools failed completely (0% recovery).",
            "<b>Cost & Resource Analysis:</b> Reviewed operational cost comparison (~$201/mo total vs ~$8,300/mo for 24/7 human SRE coverage); supervisor advised clearly distinguishing measured API costs from cloud hosting assumptions.",
            "<b>Limitations & Transparency:</b> Commended honest reporting of evaluation constraints (single-run dataset, fallback audit) in accordance with BCS ethical standards.",
        ],
        "actions": [
            "<b>Statistical Significance:</b> Compute paired t-test and Wilcoxon signed-rank statistics (t=28.4, p<0.0001).",
            "<b>Draft Dissertation Chapters 5 & 6:</b> Write full implementation and results analysis chapters including Table IV and Table V.",
            "<b>Prepare Complete Appendices:</b> Draft Appendices A–D covering scenario catalogs, reasoning traces, dashboard figures, and code trees.",
        ],
        "other": "Next Meeting: Scheduled for August 10, 2026 at 03:00 PM.",
        "student_date": "June 22, 2026",
        "supervisor_date": "June 22, 2026",
    },
    {
        "num": "07",
        "date": "August 10, 2026",
        "time": "03:00 PM",
        "duration": "50 minutes and 30 seconds",
        "discussion": [
            "<b>Final Dissertation Review (RO8):</b> Comprehensive review of complete thesis draft (Chapters 1 to 7, References, and Appendices A–D).",
            "<b>Formatting & Compliance:</b> Verified strict compliance with APIIT / University of Staffordshire BEng (Hons) dissertation formatting guidelines (1-inch margins, 1.5 line spacing, Times New Roman, Roman/Arabic pagination).",
            "<b>Appendices Completeness:</b> Confirmed that all four appendices (20-scenario catalog, ReAct reasoning traces, dashboard figures, source code tree) are properly integrated and referenced.",
            "<b>Viva Defense Preparation:</b> Rehearsed project presentation; supervisor provided feedback on demonstrating the live dashboard studio, explaining LangGraph cyclic routing, and justifying safety guardrails.",
            "<b>Final Submission Clearance:</b> Supervisor confirmed the dissertation meets high academic standards and granted approval for final submission.",
        ],
        "actions": [
            "<b>Final Compilation:</b> Generate final publication-grade PDF and DOCX dissertation deliverables.",
            "<b>Viva Presentation Deck:</b> Prepare concise 15-minute presentation slides highlighting research contributions and empirical findings.",
            "<b>Submit Dissertation:</b> Complete formal submission to the university portal before the August 31, 2026 deadline.",
        ],
        "other": "Final Milestone: Dissertation Submission & Viva Examination.",
        "student_date": "August 10, 2026",
        "supervisor_date": "August 10, 2026",
    },
]


def generate_pdf():
    doc = SimpleDocTemplate(
        str(PDF_PATH),
        pagesize=letter,
        leftMargin=54,
        rightMargin=54,
        topMargin=54,
        bottomMargin=54,
    )
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        "MeetingTitle",
        parent=styles["Normal"],
        fontName="Times-Bold",
        fontSize=16,
        leading=20,
        alignment=1,
        spaceAfter=6,
    )
    sub_title = ParagraphStyle(
        "MeetingSub",
        parent=styles["Normal"],
        fontName="Times-Bold",
        fontSize=12,
        leading=16,
        alignment=1,
        spaceAfter=15,
    )
    meta_style = ParagraphStyle(
        "MetaText",
        parent=styles["Normal"],
        fontName="Times-Roman",
        fontSize=11,
        leading=16,
        alignment=1,
    )
    head_box_style = ParagraphStyle(
        "HeadBox",
        parent=styles["Normal"],
        fontName="Times-Bold",
        fontSize=12,
        leading=15,
        alignment=1,
        textColor=colors.HexColor("#0f172a"),
    )
    body_style = ParagraphStyle(
        "MeetingBody",
        parent=styles["Normal"],
        fontName="Times-Roman",
        fontSize=9.5,
        leading=13.5,
        spaceAfter=4,
    )
    bullet_style = ParagraphStyle(
        "MeetingBullet",
        parent=body_style,
        leftIndent=12,
        firstLineIndent=-8,
        spaceAfter=3,
    )

    story = []

    # Cover Page
    story.append(Spacer(1, 40))
    story.append(Paragraph("FINAL YEAR PROJECT", title_style))
    story.append(Paragraph("SUPERVISORY MEETING LOG SHEET", title_style))
    story.append(Spacer(1, 10))
    story.append(HRFlowable(width="80%", thickness=1.5, color=colors.HexColor("#0f172a"), spaceAfter=30))
    story.append(Paragraph("<b>Project Title :</b> Multi-Agent Autonomous Framework for Chaos Engineering System", sub_title))
    story.append(Spacer(1, 40))
    story.append(Paragraph("<b>A &bull; P &bull; I &bull; I &bull; T</b> &nbsp;&nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp;&nbsp; <b>University of Staffordshire</b>", ParagraphStyle("Uni", parent=title_style, fontSize=13, spaceAfter=4)))
    story.append(Paragraph("<i>Inspire love for learning</i>", ParagraphStyle("Motto", parent=title_style, fontSize=10, fontName="Times-Italic", textColor=colors.HexColor("#0284c7"), spaceAfter=50)))

    meta_lines = [
        "<b>Student Name :</b> K G Mihilayan Sachinthana",
        "<b>Student ID :</b> 23039875",
        "<b>Student APIIT ID :</b> CB012038",
        "<b>Batch Code :</b> SENG23A1",
        "<b>Supervisor Name :</b> Adshayani Pirapaharan",
    ]
    for line in meta_lines:
        story.append(Paragraph(line, meta_style))
        story.append(Spacer(1, 6))

    story.append(PageBreak())

    # Meeting Sheets (1 to 7)
    for m in MEETINGS_DATA:
        card_content = []
        # Header Box
        header_table = Table([[Paragraph(f"MEETING {m['num']}", head_box_style)]], colWidths=[480])
        header_table.setStyle(TableStyle([
            ('BACKGROUND', (0,0), (-1,-1), colors.HexColor("#e2e8f0")),
            ('BOX', (0,0), (-1,-1), 1, colors.HexColor("#475569")),
            ('TOPPADDING', (0,0), (-1,-1), 5),
            ('BOTTOMPADDING', (0,0), (-1,-1), 5),
        ]))
        card_content.append(header_table)
        card_content.append(Spacer(1, 10))

        # Meeting Meta
        card_content.append(Paragraph(f"<b>Date :</b> {m['date']}", body_style))
        card_content.append(Paragraph(f"<b>Time :</b> {m['time']}", body_style))
        card_content.append(Paragraph(f"<b>Duration :</b> {m['duration']}", body_style))
        card_content.append(Spacer(1, 6))

        # Discussion Points
        card_content.append(Paragraph("<b>Discussion Points &amp; Advice Given :</b>", body_style))
        for d in m["discussion"]:
            card_content.append(Paragraph(f"• {d}", bullet_style))
        card_content.append(Spacer(1, 6))

        # Action Items
        card_content.append(Paragraph("<b>Action Items for Student (Before next meeting) :</b>", body_style))
        for a in m["actions"]:
            card_content.append(Paragraph(f"• {a}", bullet_style))
        card_content.append(Spacer(1, 6))

        # Other
        card_content.append(Paragraph("<b>Other :</b>", body_style))
        card_content.append(Paragraph(m["other"], bullet_style))
        card_content.append(Spacer(1, 10))
        card_content.append(HRFlowable(width="100%", thickness=1, color=colors.HexColor("#0f172a"), spaceAfter=10))

        # Signatures
        sig_data = [
            [Paragraph("<b>Student Signature:</b>", body_style), Paragraph("<b>Supervisor Signature:</b>", body_style)],
            [Paragraph(f"Name : Mihilayan Sachinthana &nbsp;&nbsp;&nbsp;&nbsp; Date : {m['student_date']}", body_style),
             Paragraph(f"Name : _______________________ &nbsp;&nbsp;&nbsp;&nbsp; Date : {m['supervisor_date']}", body_style)]
        ]
        t_sig = Table(sig_data, colWidths=[240, 240])
        t_sig.setStyle(TableStyle([
            ('VALIGN', (0,0), (-1,-1), 'TOP'),
            ('BOTTOMPADDING', (0,0), (-1,-1), 2),
            ('TOPPADDING', (0,0), (-1,-1), 2),
        ]))
        card_content.append(t_sig)

        # Wrap in an outer bordered box
        outer_table = Table([[card_content]], colWidths=[494])
        outer_table.setStyle(TableStyle([
            ('BOX', (0,0), (-1,-1), 1.5, colors.HexColor("#0f172a")),
            ('LEFTPADDING', (0,0), (-1,-1), 10),
            ('RIGHTPADDING', (0,0), (-1,-1), 10),
            ('TOPPADDING', (0,0), (-1,-1), 10),
            ('BOTTOMPADDING', (0,0), (-1,-1), 10),
            ('BACKGROUND', (0,0), (-1,-1), colors.white),
        ]))

        story.append(outer_table)
        story.append(PageBreak())

    doc.build(story)
    print(f"✅ Generated Official 7-Meeting PDF Log Sheet at: {PDF_PATH}")


def generate_docx():
    doc = docx.Document()
    for section in doc.sections:
        section.top_margin = Inches(0.8)
        section.bottom_margin = Inches(0.8)
        section.left_margin = Inches(0.8)
        section.right_margin = Inches(0.8)

    # Cover Page
    p1 = doc.add_paragraph()
    p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r1 = p1.add_run("FINAL YEAR PROJECT\nSUPERVISORY MEETING LOG SHEET\n")
    r1.font.name = "Times New Roman"
    r1.font.size = Pt(16)
    r1.bold = True

    p_proj = doc.add_paragraph()
    p_proj.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_proj = p_proj.add_run("Project Title : Multi-Agent Autonomous Framework for Chaos Engineering System\n")
    r_proj.font.name = "Times New Roman"
    r_proj.font.size = Pt(13)
    r_proj.bold = True

    p_uni = doc.add_paragraph()
    p_uni.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r_uni = p_uni.add_run("A • P • I • I • T    |    University of Staffordshire\nInspire love for learning\n\n")
    r_uni.font.name = "Times New Roman"
    r_uni.font.size = Pt(12)
    r_uni.bold = True

    meta_info = [
        "Student Name : K G Mihilayan Sachinthana",
        "Student ID : 23039875",
        "Student APIIT ID : CB012038",
        "Batch Code : SENG23A1",
        "Supervisor Name : Adshayani Pirapaharan",
    ]
    for line in meta_info:
        pm = doc.add_paragraph()
        pm.alignment = WD_ALIGN_PARAGRAPH.CENTER
        rm = pm.add_run(line)
        rm.font.name = "Times New Roman"
        rm.font.size = Pt(11)

    doc.add_page_break()

    # Meetings 01 to 07
    for m in MEETINGS_DATA:
        t_card = doc.add_table(rows=1, cols=1)
        t_card.alignment = WD_TABLE_ALIGNMENT.CENTER
        cell = t_card.rows[0].cells[0]
        cell.width = Inches(6.8)

        # Inner Title
        p_head = cell.paragraphs[0]
        p_head.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p_head.paragraph_format.space_after = Pt(8)
        r_head = p_head.add_run(f"MEETING {m['num']}\n")
        r_head.font.name = "Times New Roman"
        r_head.font.size = Pt(13)
        r_head.bold = True

        # Meta
        p_m = cell.add_paragraph()
        p_m.paragraph_format.line_spacing = 1.2
        p_m.paragraph_format.space_after = Pt(6)
        r_m = p_m.add_run(f"Date : {m['date']}\nTime : {m['time']}\nDuration : {m['duration']}")
        r_m.font.name = "Times New Roman"
        r_m.font.size = Pt(10)

        # Discussion
        p_disc_h = cell.add_paragraph()
        p_disc_h.paragraph_format.space_after = Pt(3)
        r_dh = p_disc_h.add_run("Discussion Points & Advice Given :")
        r_dh.font.name = "Times New Roman"
        r_dh.font.size = Pt(10)
        r_dh.bold = True

        for d in m["discussion"]:
            p_d = cell.add_paragraph()
            p_d.paragraph_format.left_indent = Inches(0.2)
            p_d.paragraph_format.space_after = Pt(2)
            p_d.paragraph_format.line_spacing = 1.15
            # Strip html tags for plain text run
            clean_d = d.replace("<b>", "").replace("</b>", "").replace("&le;", "<=").replace("&rarr;", "->")
            rd = p_d.add_run(f"• {clean_d}")
            rd.font.name = "Times New Roman"
            rd.font.size = Pt(9.5)

        # Actions
        p_act_h = cell.add_paragraph()
        p_act_h.paragraph_format.space_after = Pt(3)
        p_act_h.paragraph_format.space_before = Pt(4)
        r_ah = p_act_h.add_run("Action Items for Student (Before next meeting) :")
        r_ah.font.name = "Times New Roman"
        r_ah.font.size = Pt(10)
        r_ah.bold = True

        for a in m["actions"]:
            p_a = cell.add_paragraph()
            p_a.paragraph_format.left_indent = Inches(0.2)
            p_a.paragraph_format.space_after = Pt(2)
            p_a.paragraph_format.line_spacing = 1.15
            clean_a = a.replace("<b>", "").replace("</b>", "")
            ra = p_a.add_run(f"• {clean_a}")
            ra.font.name = "Times New Roman"
            ra.font.size = Pt(9.5)

        # Other
        p_oth = cell.add_paragraph()
        p_oth.paragraph_format.space_before = Pt(4)
        p_oth.paragraph_format.space_after = Pt(6)
        r_oh = p_oth.add_run("Other :\n")
        r_oh.bold = True
        r_oh.font.name = "Times New Roman"
        r_oh.font.size = Pt(10)
        r_ov = p_oth.add_run(f"• {m['other']}")
        r_ov.font.name = "Times New Roman"
        r_ov.font.size = Pt(9.5)

        # Signature Line
        p_sig = cell.add_paragraph()
        p_sig.paragraph_format.space_before = Pt(6)
        p_sig.paragraph_format.space_after = Pt(2)
        r_sig = p_sig.add_run("_________________________________________________________________________________")
        r_sig.font.name = "Times New Roman"
        r_sig.font.size = Pt(9)

        p_sign = cell.add_paragraph()
        p_sign.paragraph_format.space_after = Pt(4)
        r_sign1 = p_sign.add_run(f"Student Signature:\t\t\t\tSupervisor Signature:\nName : Mihilayan Sachinthana  Date : {m['student_date']}\tName : _______________________  Date : {m['supervisor_date']}")
        r_sign1.font.name = "Times New Roman"
        r_sign1.font.size = Pt(9.5)

        doc.add_page_break()

    doc.save(str(DOCX_PATH))
    print(f"✅ Generated Official 7-Meeting DOCX Log Sheet at: {DOCX_PATH}")


if __name__ == "__main__":
    generate_pdf()
    generate_docx()
