"""
Script to compile the complete, beautifully formatted Viva Presentation & Speech Guide PDF.
"""
import os
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak,
    KeepTogether, HRFlowable
)
from reportlab.pdfgen import canvas

class NumberedCanvas(canvas.Canvas):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self.draw_header_footer(num_pages)
            super().showPage()
        super().save()

    def draw_header_footer(self, page_count):
        if self._pageNumber == 1:
            return
        
        self.saveState()
        self.setFont("Helvetica", 8)
        self.setFillColor(colors.HexColor("#555555"))
        
        # Header
        self.drawString(54, 11 * inch - 36, "Viva Presentation Speech & Slide Guide | ChaosAgent BEng Thesis")
        self.drawRightString(8.5 * inch - 54, 11 * inch - 36, "K.G.M. Sachinthana (CB012038)")
        self.setStrokeColor(colors.HexColor("#CCCCCC"))
        self.setLineWidth(0.5)
        self.line(54, 11 * inch - 42, 8.5 * inch - 54, 11 * inch - 42)
        
        # Footer
        self.line(54, 45, 8.5 * inch - 54, 45)
        self.drawString(54, 32, "Staffordshire University / APIIT  •  Viva Voce Defense Guide")
        page_str = f"Page {self._pageNumber} of {page_count}"
        self.drawRightString(8.5 * inch - 54, 32, page_str)
        self.restoreState()


def build_presentation_pdf(output_filename="docs/Viva_Presentation_Speech_and_Slide_Deck.pdf"):
    os.makedirs(os.path.dirname(output_filename), exist_ok=True)
    
    doc = SimpleDocTemplate(
        output_filename,
        pagesize=letter,
        leftMargin=54,
        rightMargin=54,
        topMargin=54,
        bottomMargin=54,
    )

    styles = getSampleStyleSheet()
    
    title_style = ParagraphStyle(
        'CoverTitle',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=18,
        leading=24,
        alignment=1,
        textColor=colors.HexColor('#0F172A'),
        spaceAfter=12,
    )
    
    subtitle_style = ParagraphStyle(
        'CoverSubtitle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=12,
        leading=16,
        alignment=1,
        textColor=colors.HexColor('#334155'),
        spaceAfter=25,
    )

    slide_title_style = ParagraphStyle(
        'SlideTitle',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=12,
        leading=16,
        textColor=colors.HexColor('#1E3A8A'),
        spaceBefore=14,
        spaceAfter=4,
        keepWithNext=True,
    )

    visual_style = ParagraphStyle(
        'SlideVisual',
        parent=styles['Normal'],
        fontName='Helvetica-Oblique',
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor('#475569'),
        spaceAfter=6,
    )

    speech_box_style = ParagraphStyle(
        'SpeechBox',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9.5,
        leading=14,
        textColor=colors.HexColor('#0F172A'),
        backColor=colors.HexColor('#F8FAFC'),
        borderColor=colors.HexColor('#CBD5E1'),
        borderWidth=1,
        borderPadding=10,
        spaceBefore=4,
        spaceAfter=12,
        borderRadius=4,
    )

    tip_box_style = ParagraphStyle(
        'TipBox',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9,
        leading=13,
        textColor=colors.HexColor('#166534'),
        backColor=colors.HexColor('#F0FDF4'),
        borderColor=colors.HexColor('#86EFAC'),
        borderWidth=1,
        borderPadding=8,
        spaceBefore=6,
        spaceAfter=10,
        borderRadius=4,
    )

    story = []

    # Title Banner
    story.append(Spacer(1, 20))
    story.append(Paragraph("Viva Voce Presentation & Simple-English Speaking Script", title_style))
    story.append(HRFlowable(width="60%", thickness=2, color=colors.HexColor('#2563EB'), spaceAfter=15, spaceBefore=5))
    story.append(Paragraph("<b>Candidate:</b> K.G. Mihilayan Sachinthana (CB012038)<br/><b>Project:</b> ChaosAgent — Multi-Agent Autonomous Framework for Chaos Engineering & Self-Healing", subtitle_style))
    story.append(Paragraph(
        "<b>Presentation Strategy:</b> Engaging storytelling, clear simple English, relatable real-world analogies (the 3:00 AM problem), "
        "and direct explanation of the new <b>Unpredictable Failure Detection & Self-Healing capability</b>.", tip_box_style
    ))
    story.append(Spacer(1, 10))

    slides = [
        ("SLIDE 1 — Title Slide & The Hook (~1 min)",
         "<b>Visual:</b> Dark blue title slide with author, supervisor, and subtitle: 'A 24/7 AI Cloud Doctor that Heals Unpredictable Outages in 2 Minutes.'",
         "\"Good morning, respected supervisor Ms. Adshayani, assessor Mr. Muthushan, and members of the panel.<br/><br/>"
         "My name is Mihilayan Sachinthana, and today I am presenting my final year project: <b>ChaosAgent</b>.<br/><br/>"
         "Let me start with a very simple question: <b>Why do cloud companies need this tool?</b><br/><br/>"
         "Right now, tech companies pay cloud engineers thousands of dollars to sit in front of monitors 24 hours a day, waiting for something to break. When a server crashes at 3:00 AM, it takes humans nearly an hour to find and fix it.<br/><br/>"
         "I built an autonomous AI system that acts like an <b>expert Cloud Doctor that never sleeps</b>. It finds hidden weaknesses, catches unpredictable failures in real-time, and automatically heals the system in <b>just 2 minutes for 3 cents</b>. Let's see how.\""),

        ("SLIDE 2 — The Real-World Problem: The 3:00 AM Crisis (~1.5 min)",
         "<b>Visual:</b> Comparison graphic: Manual SRE (51.2 min, $450k lost) vs ChaosAgent (2.2 min, $0.03 cost, zero human wake-up).",
         "\"Let's look at the real-world problem every cloud company faces: <b>The 3:00 AM Problem</b>.<br/><br/>"
         "Imagine an online shopping platform like Amazon. At 3:00 AM, a payment server fails. In traditional companies, PagerDuty wakes a sleepy engineer who spends an average of <b>51.2 minutes</b> digging through logs across 11 services. At $9,000 lost per minute, that single outage costs <b>$450,000</b>.<br/><br/>"
         "With <b>ChaosAgent</b>, our AI Sentinel catches abnormal metrics within 15 seconds. In 30 seconds, Remediation diagnoses the root cause. By <b>2 minutes 12 seconds</b>, a safe Kubernetes patch is applied and the cluster is 100% healthy again. No human was woken up, and the AI token cost was less than three cents.\""),

        ("SLIDE 3 — The Big Research Gap: Unpredictable Failures (~2 min)",
         "<b>Visual:</b> 4 Research Gaps with Gap 2 highlighted: 'Old tools only test 5 obvious faults; real outages are unpredictable.'",
         "\"Existing tools like Netflix Chaos Monkey or Chaos Mesh are <b>blind script runners</b>. They only test 5 predictable things like killing a container or adding simple ping delay.<br/><br/>"
         "But in the real world, production outages are <b>unpredictable</b>: What if an API returns an HTTP 503 error? What if DNS randomly fails? What if storage queues stall?<br/><br/>"
         "Traditional rule-based scripts fail <b>100% of the time</b> on these issues because they lack a pre-written rule. My core research aim was: <b>Can we use LLM reasoning so AI agents can discover, diagnose, and heal unpredictable failures they have never seen before?</b>\""),

        ("SLIDE 4 — System Architecture: The 4-Agent Team (~2.5 min)",
         "<b>Visual:</b> LangGraph Orchestration Layer ➔ 4 AI Agents ➔ Kubernetes Online Boutique Infrastructure.",
         "\"To solve this, I designed a multi-agent team orchestrated using <b>LangGraph</b> on Kubernetes, consisting of 4 specialized AI roles:<br/><br/>"
         "1. <b>⚔️ Adversary Agent:</b> The proactive tester. It explores the microservice dependency graph and generates creative chaos tests (Pod, Network, Stress, HTTP, DNS, IO, Time).<br/>"
         "2. <b>🔍 Anomaly Discovery Agent (NEW):</b> The detective. It analyzes telemetry across all 11 microservices simultaneously to spot subtle cross-service correlations.<br/>"
         "3. <b>🛡️ Sentinel Agent:</b> The safety supervisor. It maintains a 4-state health FSM (Steady, Degraded, Critical, Recovering). Its gatekeeping is 100% deterministic — zero LLM hallucination risk.<br/>"
         "4. <b>🩺 Remediation Agent:</b> The cloud surgeon. It performs Root Cause Analysis via Chain-of-Thought and synthesizes tailored Kubernetes repair commands.<br/><br/>"
         "They work in a continuous <b>Attack ➔ Monitor ➔ Discover ➔ Heal</b> closed loop.\""),

        ("SLIDE 5 — Safety Architecture: 5-Tier Deterministic Guardrails (~1.5 min)",
         "<b>Visual:</b> 5-layer shield diagram (Blast Radius <= 0.30, Human Gate, Auto-Rollback, AST & DynamicCommandValidator).",
         "\"If you let an AI run commands on a live cluster, how do you prevent damage? I built a <b>5-Layer Deterministic Safety Architecture</b>:<br/><br/>"
         "• <b>Blast Radius Limits:</b> No experiment can touch more than 30% of cluster capacity.<br/>"
         "• <b>Automatic Rollback:</b> If cluster health drops below 40/100, the system immediately purges chaos without waiting for LLM permission.<br/>"
         "• <b>DynamicCommandValidator (NEW):</b> When the AI writes custom commands for novel issues, every command is vetted through an AST validator. It enforces namespace scoping, allows only safe verbs (rollout restart, scale, set env), and strictly blocks destructive patterns like delete namespace or rm -rf.<br/><br/>"
         "<b>Agents can propose solutions, but they can never bypass deterministic safety walls.</b>\""),

        ("SLIDE 6 — Experimental Setup: 28 Benchmark Scenarios (~1.5 min)",
         "<b>Visual:</b> 11-service Online Boutique topology + 28 scenario matrix (20 standard + 8 emergent).",
         "\"I evaluated the system on Google's <b>Online Boutique</b> — an 11-microservice polyglot e-commerce application in Go, C#, Java, Python, and Node.js.<br/><br/>"
         "The benchmark consists of <b>28 standardized scenarios</b>:<br/>"
         "• 20 standard scenarios across the 5 classic categories.<br/>"
         "• <b>8 completely novel emergent scenarios</b> (HTTP 503 aborts, corrupted JSON payloads, DNS failures, storage I/O delay, clock skew, and 429 throttling).<br/><br/>"
         "We evaluated three arms side-by-side: Manual Human SRE, Rule-Based Tool, and our proposed ChaosAgent.\""),

        ("SLIDE 7 — Empirical Results: 95.9% Faster Recovery (~2 min)",
         "<b>Visual:</b> Bar chart showing MTTR by category. KPI cards: 95.9% faster recovery, 100% recovery parity, ~$1/month AI cost.",
         "\"Here are the key findings from our live GKE evaluation:<br/><br/>"
         "1. <b>95.9% MTTR Reduction:</b> Manual SRE recovery took an average of <b>53.8 minutes</b>. ChaosAgent healed the system in <b>2.20 minutes (~132 seconds)</b>.<br/>"
         "2. <b>100% Success on Unpredictable Failures:</b> On the 8 emergent scenarios, the rule-based baseline suffered a <b>100% failure rate</b>. ChaosAgent achieved <b>100% autonomous recovery</b>.<br/>"
         "3. <b>Economic Viability:</b> Average token cost per incident was just <b>$0.0288</b> (~$1.00/month vs $8,300/month for human on-call rotation).<br/><br/>"
         "The entire framework is validated by <b>101 passing automated tests</b> with zero regressions.\""),

        ("SLIDE 8 — Live Dashboard & Auditability (~1.5 min)",
         "<b>Visual:</b> Screenshots of Multi-Agent Studio, Topology View, and Evaluation Breakdown.",
         "\"The Web Operator Dashboard gives human engineers full transparency:<br/>"
         "• The top status strip tracks real-time FSM state, blast radius, and dry-run validation.<br/>"
         "• The Multi-Agent Studio streams live Chain-of-Thought reasoning from the agents.<br/>"
         "• The Evaluation Breakdown provides an automated human-readable incident narrative explaining what happened, why, and how it was fixed.\""),

        ("SLIDE 9 — Conclusion & Takeaway (~1 min)",
         "<b>Visual:</b> Core takeaway box and acknowledgements.",
         "\"To conclude: This research proves that <b>multi-agent AI systems, bounded by deterministic safety guardrails, can autonomously detect, diagnose, and heal both standard and unpredictable cloud failures 95.9% faster than manual operations, at a fraction of the cost</b>.<br/><br/>"
         "Instead of replacing human engineers, ChaosAgent eliminates repetitive 3:00 AM fire-fighting and democratizes enterprise-grade resilience.<br/><br/>"
         "I want to thank my supervisor Ms. Adshayani and assessor Mr. Muthushan for their continuous guidance. Thank you all, and I am now very happy to take your questions.\"")
    ]

    for title, visual, speech in slides:
        story.append(Paragraph(title, slide_title_style))
        story.append(Paragraph(visual, visual_style))
        story.append(Paragraph(speech, speech_box_style))

    doc.build(story, canvasmaker=NumberedCanvas)
    print(f"Successfully generated presentation PDF at: {output_filename}")


if __name__ == "__main__":
    build_presentation_pdf()
