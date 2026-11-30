"""Public SEO landing pages (no login). One page for now: /ai-stock-analysis.

The copy describes only what the product does today (see the home page); the FAQ list drives both the visible answers and the FAQPage JSON-LD,
so the two can never differ."""
import json

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from app.routes.home import _coverage
from app.templates_config import templates

router = APIRouter()

SITE = "https://tenetfolio.com"

FAQ = [
    ("What is AI stock analysis?",
     "It means software reads the material an analyst would read (filings, earnings-call transcripts, investor presentations and years of financial statements) and writes a summary you can check. "
     "In Tenetfolio the AI does the reading and the writing. The numbers come from filings and exchange data, and every claim in a report cites a numbered source."),
    ("Is Tenetfolio investment advice, or does it tell me what to buy?",
     "No. Tenetfolio is a research tool. It gives no price targets and no buy or sell calls, and it is not a SEBI-registered investment adviser or research analyst. "
     "It shows where a stock stands against the rules you set and the measurable triggers that would change that reading. The decision stays with you."),
    ("Which stocks and markets does it cover?",
     "Indian stocks listed on NSE and BSE, and US-listed stocks. Banks, insurers and other financial companies are judged on the measures that fit them, such as return on equity, rather than industrial ratios."),
    ("How does it analyse financial statements?",
     "It works from up to twelve years of annual figures plus the quarterly results: sales growth, margins, return on capital, debt, interest cover and how well profit turns into cash. "
     "You see these as bars against your own limits instead of a wall of numbers."),
    ("Can the AI make things up? How do I know a quote is real?",
     "Language models can get things wrong, so Tenetfolio checks its own work with code after the AI writes. Every quote from management is searched for word for word in the source document, "
     "and a quote that is not found is marked as not found. Figures that do not trace to a source figure are counted and shown at the foot of the report, and the report lists what it could not read."),
    ("Where does the data come from?",
     "Company filings and exchange data (NSE and SEC), shareholding filings, and market data providers. Each report lists its sources with dates. Data can contain errors or lag a filing, so check important figures against the filing itself."),
    ("How does portfolio monitoring work?",
     "Add the stocks you hold or follow. Tenetfolio judges each one against your rules every night and shows its status: within your rules, a rule triggered, or not enough data. "
     "You can get one email a week, on Mondays, when any stock has an exit, trim or add rule triggered, and you can switch it off in your profile."),
    ("How do I get started?",
     "Sign in with your Google account, start from the default set of rules or change the numbers to your own, then search any stock to see where it stands. Add the ones you hold or follow to watch them over time."),
    ("Does it replace my own research?",
     "It replaces the reading, not the judgement. It helps you get through filings and numbers faster and shows what it could not read, but what the numbers mean for you is still your call."),
]


@router.get("/ai-stock-analysis", response_class=HTMLResponse)
def ai_stock_analysis(request: Request):
    from app.routes.google_auth import google_enabled
    ld = {"@context": "https://schema.org", "@type": "FAQPage",
          "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in FAQ]}
    return templates.TemplateResponse("ai_stock_analysis.html", {
        "request": request, "cta_href": "/auth/google" if google_enabled() else "/login", "active_nav": "",
        "faq": FAQ, "faq_jsonld": json.dumps(ld, ensure_ascii=False).replace("</", "<\\/"), "cov": _coverage(), "site": SITE})

