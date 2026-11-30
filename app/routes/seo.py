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


# A real report Tenetfolio generated on 2026-10-16 for Titan Company (a listed company), trimmed for the page. Public company data only: the
# report's "your rules" panel, the position/journal source and the analyst price target are left out, and the second takeaway is reworded so it
# no longer refers to a user. Figures and quotes are as the report had them, with its own source ids (S2, S8, S9, S10, S11).
SAMPLE = {
    "company": "Titan Company Limited", "symbol": "NSE:TITAN", "sector": "Consumer Durables", "as_of": "16 October 2026", "model": "Google Gemini 2.5 Flash",
    "summary": "Titan is a diversified lifestyle company, best known for jewellery (Tanishq) and watches, whose growth is driven by the shift from unorganised to organised retail and by premiumisation in India.",
    "takeaways": [
        "The core jewellery and watches businesses delivered strong revenue growth in Q1 FY27 (quarter ended June 2026), helped by healthy demand and its own store and product initiatives.",
        "Despite the strong top line, the quick ratio sits below 0.4x, the limit in this example's rules, which points to a thinner short-term liquidity cushion.",
        "Double-digit growth in jewellery EBIT margin that holds up, and a reversal of the geopolitical drag on the international businesses, would strengthen the outlook.",
    ],
    "figures": [
        ("Revenue, FY2021 to FY2026", "Rs 21,644 Cr to Rs 87,584 Cr", "S2"),
        ("Net profit, FY2021 to FY2026", "Rs 974 Cr to Rs 5,073 Cr", "S2"),
        ("Operating margin, FY2021 to FY2026", "8.0% to 9.5%", "S2"),
        ("Operating cash flow, FY2025 to FY2026", "minus Rs 541 Cr to Rs 5,590 Cr", "S2"),
        ("Total income, Q1 FY27", "Rs 20,753 Cr, up 40% on the year", "S11"),
        ("Net profit, Q1 FY27", "Rs 1,777 Cr, up 63% on the year", "S11"),
        ("Return on capital employed, FY2026", "21.0%", "Tenetfolio data"),
        ("Operating cash flow over net profit, FY2026", "1.10x", "Tenetfolio data"),
    ],
    "guidance": [
        {"date": "7 Aug 2026", "who": "Ashok Sonthalia", "topic": "Jewellery EBIT margin", "quote": "the normalized EBIT margin for our Tanishq Mia Zoya business would be 10.9%, the number for this quarter.",
         "found": True, "result": "The reported Q1 FY27 EBIT margin was 14.2%, or 11.7% after removing custom-duty gains.", "status": "beat", "src": "S8, S11"},
        {"date": "8 May 2026", "who": "Arun Narayan", "topic": "Jewellery sales growth", "quote": "in the past, we have said between 15% to 20%. So, in a sense, that holds good and we hope to do that and maybe do a bit better.",
         "found": True, "result": "Jewellery grew 43% on the year in Q1 FY27, excluding bullion and digi-gold.", "status": "beat", "src": "S9, S11"},
        {"date": "8 May 2026", "who": "Saumen Bhaumik", "topic": "CaratLane EBIT margin", "quote": "CaratLane should inch towards double-digit EBIT margin.",
         "found": True, "result": "CaratLane reported an 11.5% EBIT margin in Q1 FY27, or 10.1% after custom-duty gains.", "status": "met", "src": "S9, S11"},
        {"date": "7 Aug 2026", "who": "Ashok Sonthalia", "topic": "International business", "quote": "overall international business would still turn out to be positive EBIT performance for the full year.",
         "found": False, "result": "International jewellery lost Rs 8 Cr in Q1 FY27, including a Rs 67 Cr loss at Damas. Too early to judge the full year.", "status": "pending", "src": "S8, S11"},
    ],
    "improve": ["Jewellery EBIT margin, adjusted for one-offs, stays above 12% for two quarters in a row.",
                "Operating cash flow stays above 1.2 times net profit for two years in a row.",
                "International jewellery reports a positive EBIT for two quarters in a row.",
                "The quick ratio rises above 0.4x in the next balance sheet."],
    "weaken": ["Operating cash flow turns negative for two quarters in a row.",
               "Jewellery EBIT margin, adjusted for one-offs, stays below 10% for two quarters.",
               "Sales growth on the year falls below 15% for two quarters in a row.",
               "The quick ratio stays below 0.4x for two more quarters."],
    "unknown": ["Volume growth for each business, as opposed to value growth.",
                "Average selling price trends for plain gold versus studded jewellery.",
                "The split of 'other expenses', which hides the real cost structure."],
    "sources": [
        ("S8", "Earnings call transcript, Q1 FY27", "Titan, filed with NSE 11 Aug 2026", "https://nsearchives.nseindia.com/corporate/TITAN_11082026225424_SEanalystcalltranscriptQ1.pdf"),
        ("S9", "Earnings call transcript, Q4 FY26", "Titan, filed with NSE 14 May 2026", "https://nsearchives.nseindia.com/corporate/TITAN_14052026233103_SEIntimationtranscriptq4.pdf"),
        ("S10", "Investor presentation, Q1 FY27", "Titan, filed with NSE 7 Aug 2026", "https://nsearchives.nseindia.com/corporate/TITAN_07082026165728_SEearningpresentationQ127.pdf"),
        ("S11", "Financial results, Q1 FY27", "Titan, filed with NSE 7 Aug 2026", "https://nsearchives.nseindia.com/corporate/TITAN_07082026160159_SEresultQ127.pdf"),
        ("S2", "Annual results, cash flow and balance sheet", "Company filings via IndianAPI, to March 2026", None),
    ],
    "checks": [("Sources cited in the full report", "17"), ("Documents read in full", "4"), ("Figures not traceable to a source figure", "1 of 230"),
               ("Guidance quotes found in the document", "5 of 6 (4 shown below)"), ("Annual report", "not read, and the report says so")],
}


@router.get("/ai-stock-analysis", response_class=HTMLResponse)
def ai_stock_analysis(request: Request):
    from app.routes.google_auth import google_enabled
    ld = {"@context": "https://schema.org", "@type": "FAQPage",
          "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in FAQ]}
    return templates.TemplateResponse("ai_stock_analysis.html", {
        "request": request, "cta_href": "/auth/google" if google_enabled() else "/login", "active_nav": "",
        "faq": FAQ, "sample": SAMPLE, "faq_jsonld": json.dumps(ld, ensure_ascii=False).replace("</", "<\\/"), "cov": _coverage(), "site": SITE})



@router.get("/blog/how-to-analyse-stocks", response_class=HTMLResponse)
def blog_how_to_analyse_stocks(request: Request):
    from app.routes.google_auth import google_enabled
    ld = {"@context": "https://schema.org", "@type": "Article", "headline": "How to Analyse a Stock Before Investing in India: A Practical Guide",
          "datePublished": "2026-11-30", "dateModified": "2026-11-30", "author": {"@type": "Organization", "name": "Tenetfolio"},
          "publisher": {"@type": "Organization", "name": "Tenetfolio", "url": SITE}, "mainEntityOfPage": f"{SITE}/blog/how-to-analyse-stocks",
          "description": "A practical six-step guide to analysing an Indian stock: business model, growth, debt and cash flow, ROE and ROCE, annual reports and earnings calls, and the risks that would change your thesis."}
    return templates.TemplateResponse("blog_how_to_analyse_stocks.html", {
        "request": request, "cta_href": "/auth/google" if google_enabled() else "/login", "active_nav": "", "site": SITE,
        "article_jsonld": json.dumps(ld, ensure_ascii=False).replace("</", "<\\/")})
