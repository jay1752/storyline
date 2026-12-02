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


# ---- Marketing landing pages: one shared template, distinct copy and intent per page ----
SHOT = "/static/img/marketing/"
GET = "Get Started Free"

PAGES = {
    "portfolio-analysis": {
        "title": "AI Portfolio Analysis for Indian and US Stocks | Tenetfolio",
        "desc": "AI portfolio analysis that shows your returns, allocation and concentration risk, and checks every holding against your own rules. Import a statement and start free.",
        "eyebrow": "Portfolio analysis", "h1": "Analyse Your Investment Portfolio with AI",
        "lede": "See what you own, what it has earned and where the risk sits. Import a broker statement, and Tenetfolio shows returns, allocation and concentration, then checks each holding against the rules you set.",
        "hero": (SHOT + "portfolio.jpg", "Tenetfolio portfolio dashboard showing current value, returns, allocation and movers for an example portfolio"),
        "hero_cap": "Example portfolio with made-up holdings and real market prices.",
        "problem": ("The problem: a portfolio you cannot see clearly",
                    ["Holdings sit across broker apps and old statements. Returns are hard to compare, one stock quietly grows to a third of the money, and nobody tells you when a company you own stops meeting the standard you bought it for.",
                     "Tenetfolio puts the holdings in one place and answers three questions: how am I doing, what am I exposed to, and has anything I own changed?"]),
        "sections": [
            {"id": "import", "eyebrow": "Import", "h2": "Bring your portfolio in <em>without typing it all.</em>",
             "p": "Attach a broker statement and the AI assistant reads it and proposes your positions. You check each line, fix anything that is off and confirm. Nothing is saved until you do.",
             "ticks": ["Excel, CSV and text-based PDFs are read on our own server, and the file is not kept.", "Prices on each line are checked against the market price so a wrong column is caught.", "Or add holdings one by one, with the date you bought."],
             "shot": (SHOT + "chat.jpg", "The Tenetfolio assistant reading a holdings file and proposing positions to review before saving")},
            {"id": "returns", "eyebrow": "Returns and allocation", "h2": "Know what you have earned <em>and what you own.</em>",
             "p": "Current value, invested amount, total and one-day returns, and your allocation by asset, sector or single holding. Movers show what moved over a day, a week or a month.",
             "ticks": ["Dated buys and sells give returns, realised gains and a comparison with an index.", "Delete a trade or download them all as a CSV.", "Prices are end-of-day, with the as-of date shown on the page."],
             "shot": (SHOT + "portfolio.jpg", "Portfolio dashboard with allocation chart and movers"), "rev": True},
            {"id": "risk", "eyebrow": "Risk", "h2": "See concentration <em>before it hurts.</em>",
             "p": "The Risk and diversification panel shows how much of your money is in each stock and sector. Set a size limit, and a holding above it is flagged as one to trim.",
             "ticks": ["Position-size and sector limits are your own numbers.", "Each holding is judged against your rules every night: within your rules, a rule triggered, or not enough data.", "A weekly email, on Mondays, lists holdings with an exit, trim or add rule triggered. You can switch it off."]},
        ],
        "example": ("Example: how one holding is flagged", "Illustrative. The numbers are the user's own rules, not advice.",
                    [("Rule", "Promoter pledge below 10%"), ("Latest filing", "Pledge is 24.9%"), ("Status", "Exit rule triggered"), ("Why shown", "Your own limit is breached; the status is worked out by code, not by AI"), ("Share of book", "17.4% against a size limit of 8%")]),
        "faq": [("What is AI portfolio analysis?", "It means software reads your holdings, works out returns, allocation and risk, and uses AI to explain and answer questions. In Tenetfolio the status of each holding against your rules is calculated by code, and AI is used to read statements, write research and answer questions."),
                ("How do I add my portfolio?", "Attach a broker statement (Excel, CSV or PDF) to the assistant, check the proposed positions and confirm. You can also add holdings by hand."),
                ("Is my statement stored?", "No. The file itself is not kept, and the rows read from it are held only until you confirm or cancel. Scanned PDFs and photos are sent whole to the AI provider you chose, which can include personal details on the statement. You see a notice before you send one."),
                ("Does it tell me what to buy or sell?", "No. It shows where each holding stands against your own rules and the measurable triggers that would change the view. It is not investment advice and the decision is yours."),
                ("Which markets are covered?", "Indian stocks on NSE and BSE and US-listed stocks."),
                ("Is it free?", "Yes. The platform is free and includes an AI allowance. You can add your own AI key to use more. See how AI usage works.")],
        "related": [("/stock-screener", "Stock screener"), ("/ai-stock-analysis", "AI stock analysis"), ("/features", "All features"), ("/blog/how-to-analyse-stocks", "How to analyse a stock")],
    },
    "stock-screener": {
        "title": "Stock Screener India: Find Stocks That Pass Your Rules | Tenetfolio",
        "desc": "A free stock screener for India and US stocks. Filter on ROCE, debt, growth and valuation, start from ready-made screens, and see only the stocks that pass your own rules.",
        "eyebrow": "Stock screener", "h1": "Find the Right Stocks with a Powerful Stock Screener",
        "lede": "Start from plain-words screens such as debt-free, steady compounders or cheap against its own history, or build your own. Tenetfolio ranks stocks by how many of your rules they pass.",
        "hero": (SHOT + "screener.jpg", "Tenetfolio stock screener listing stocks that pass the user's rules, with market cap, P/E, ROCE, sales growth and debt to equity"),
        "hero_cap": "Real screener on live market data, as of the date the data was last updated.",
        "problem": ("The problem: thousands of stocks, no way in",
                    ["There are thousands of listed companies and most screeners ask you to know which ratios and thresholds to type. Beginners do not know where to start, and experienced investors keep re-entering the same numbers.",
                     "Write your tests once as investment rules. The screener, every stock page and your portfolio all use them, so a change in one place changes them all."]),
        "sections": [
            {"id": "ready", "eyebrow": "Ready-made screens", "h2": "Start with what you want, <em>in plain words.</em>",
             "p": "Pick a screen such as Safe, low-debt businesses, Steady compounders, Fast growers, Dividend payers or Cash-rich. Each one is a filter you can open and change.",
             "ticks": ["Banks and insurers get their own screen and are judged on measures that fit them, such as return on equity.", "Browse by size (large, mid, small cap) or by industry.", "Switch between India, US or both."]},
            {"id": "rules", "eyebrow": "Your rules", "h2": "Filter on <em>your numbers.</em>",
             "p": "Set limits for return on capital (ROCE), return on equity, debt to equity, interest cover, sales growth, margins, cash flow against profit, promoter pledge and valuation. The Passes your rules screen lists only stocks that clear them.",
             "ticks": ["Each row shows how many of your rules it passes, with market cap, P/E, ROCE, growth and debt.", "Stocks with too little data to judge most rules are left out, not guessed at.", "Track any result to watch it against your rules over time."],
             "shot": (SHOT + "screener.jpg", "Screener results table"), "rev": True},
            {"id": "next", "eyebrow": "After the screen", "h2": "Go from a list <em>to a reading.</em>",
             "p": "A screen only narrows the field. Open any stock for its snapshot against your rules, or run a deep research report that reads the filings and earnings calls and cites its sources.",
             "ticks": ["Snapshot of ownership, growth and profit versus cash.", "Deep research with every quote checked against the document.", "Add the stock to your watchlist and get told when a rule triggers."],
             "shot": ("/static/img/home/snapshot.jpg", "Stock snapshot showing the user's rules as bars against the market")},
        ],
        "example": ("Example: a quality screen written as rules", "Illustrative thresholds. Change every number to your own.",
                    [("ROCE", "above 15%"), ("Debt to equity", "below 0.5"), ("Interest cover", "above 4 times"), ("Sales growth, 3 years", "above 10%"), ("Cash flow over profit", "above 0.8 times")]),
        "faq": [("Is the stock screener free?", "Yes. The screener is part of the free platform."),
                ("Which stocks can I screen?", "Indian stocks on NSE and BSE and US-listed stocks, with the counts of stocks that have reported data shown on this page."),
                ("Which filters can I use?", "Return on capital and equity, debt, interest cover, margins, sales and profit growth, cash flow against profit, promoter holding and pledge, size, industry and valuation against the stock's own history."),
                ("How is this different from other screeners?", "Your thresholds are saved as investment rules and reused everywhere: on the screener, on each stock page, in research reports and in portfolio monitoring."),
                ("How fresh is the data?", "Prices are end-of-day. Fundamentals come from company filings and data providers, and a new quarter appears after the company files and the provider has it, which can take some days."),
                ("Is a screener result a recommendation?", "No. A screen shows which stocks meet the limits you set. It is not investment advice, so read the filings before you act.")],
        "related": [("/portfolio-analysis", "Portfolio analysis"), ("/ai-stock-analysis", "AI stock analysis"), ("/features", "All features"), ("/blog/how-to-analyse-stocks", "How to analyse a stock")],
        "coverage": True,
    },
    "features": {
        "title": "Stock Analysis Platform: Research and Monitor Stocks | Tenetfolio",
        "desc": "Everything in one free stock analysis platform: AI research with cited sources, a rules-based stock screener, portfolio analysis and monitoring for India and US stocks.",
        "eyebrow": "Features", "h1": "Everything You Need to Research and Monitor Stocks",
        "lede": "One platform to find stocks, read them in depth, track your portfolio and be told when something you own stops meeting your standard. Free to start.",
        "hero": ("/static/img/home/snapshot.jpg", "Tenetfolio stock snapshot with the user's rules shown as bars, ownership and profit versus cash"),
        "hero_cap": "",
        "problem": ("Why one platform", ["Research tools, portfolio trackers and alert apps usually live in different places, each with its own numbers. Tenetfolio uses the same rules in all of them, so what you screen, read and monitor is judged by one standard."]),
        "sections": [
            {"id": "research", "eyebrow": "AI research", "h2": "Deep research that <em>shows its work.</em>",
             "p": "Press Deep research on a stock. It reads filings, earnings-call transcripts, investor presentations and years of financials, then writes a report where every claim cites a numbered source.",
             "ticks": ["Every management quote is searched for word for word in the document, and marked if not found.", "The report lists what it could not read and what is still unknown.", "Measurable triggers that would improve or weaken the read, never price targets."],
             "shot": ("/static/img/home/guidance.jpg", "Guidance log with quotes, dates and verified marks"), "link": ("/ai-stock-analysis", "More on AI stock analysis")},
            {"id": "screener", "eyebrow": "Discover", "h2": "Stock screener <em>built on your rules.</em>",
             "p": "Ready-made screens in plain words, or your own limits on returns, debt, growth, cash flow and valuation. India and US.",
             "ticks": ["Ranked by how many of your rules each stock passes.", "Banks and insurers judged on fitting measures."],
             "shot": (SHOT + "screener.jpg", "Stock screener results"), "rev": True, "link": ("/stock-screener", "More on the stock screener")},
            {"id": "portfolio", "eyebrow": "Portfolio", "h2": "Portfolio analysis <em>in one dashboard.</em>",
             "p": "Returns, allocation, movers and concentration, from a statement you import or holdings you add.",
             "ticks": ["Statement files are not kept.", "Position-size and sector limits you set yourself."],
             "shot": (SHOT + "portfolio.jpg", "Portfolio dashboard"), "link": ("/portfolio-analysis", "More on portfolio analysis")},
            {"id": "monitor", "eyebrow": "Monitor", "h2": "Know when something <em>changes.</em>",
             "p": "Track holdings and a watchlist. Each stock is judged against your rules every night and shows one status: within your rules, a rule triggered, or not enough data.",
             "ticks": ["A weekly email on Mondays when any stock has an exit, trim or add rule triggered. Switch it off any time.", "An optional immediate email for exit rules.", "The status needs no AI: it comes from your rules and the filed figures."],
             "shot": (SHOT + "chat.jpg", "AI assistant in the portfolio page"), "rev": True},
            {"id": "assistant", "eyebrow": "AI assistant", "h2": "Ask about <em>your own data.</em>",
             "p": "The assistant sits on every page. Ask about a stock or your portfolio, or attach a statement and let it propose your positions for you to confirm.",
             "ticks": ["Answers use your Tenetfolio data, and it reminds you to verify numbers.", "Use the included AI allowance or your own key."], "link": ("/how-ai-usage-works", "How AI usage works")},
        ],
        "example": None,
        "faq": [("What is Tenetfolio?", "A free stock analysis platform for India and US stocks. It combines AI research with cited sources, a rules-based stock screener, portfolio analysis and monitoring."),
                ("Is it free?", "Yes. The platform is free to use, there is no subscription and no credit card is needed. An AI allowance is included, and you can add your own AI key to use more."),
                ("Does it give investment advice?", "No. It is research software, not a SEBI-registered investment adviser or research analyst. It gives no price targets and no buy or sell calls."),
                ("Where does the data come from?", "Company filings and exchange data (NSE and SEC), shareholding filings and market-data providers. Prices are end-of-day and reports list their sources and dates."),
                ("Do I need to know how to code or use formulas?", "No. Rules are numbers you edit, and screens are written in plain words."),
                ("Is my portfolio private?", "Yes. Your portfolio is visible only to your account, and public pages show public company data only.")],
        "related": [("/portfolio-analysis", "Portfolio analysis"), ("/stock-screener", "Stock screener"), ("/ai-stock-analysis", "AI stock analysis"), ("/how-ai-usage-works", "How AI usage works")],
        "coverage": True,
    },
}


def _ai_usage_page():
    from app.ai import limits
    from app.ai.providers import PROVIDERS
    provs = [p["label"].split(" (")[0] for p in PROVIDERS.values()]
    return {
        "title": "How AI Usage Works | Tenetfolio",
        "desc": "Tenetfolio is free to use and includes a fair-use AI allowance. See exactly what is included and how to use your own AI key for more.",
        "eyebrow": "Free access", "h1": "How AI usage works",
        "lede": "The platform is free. AI features run on a shared key with a fair-use allowance, so the service stays free for everyone. Add your own key and the limits no longer apply.",
        "hero": None, "hero_cap": "",
        "problem": ("Free to use, with a fair allowance", ["Features that call an AI model cost real money per use, so the included allowance is limited. Everything else on the platform, such as the screener, rules, portfolio and monitoring, does not use AI and is not limited this way."]),
        "sections": [{"id": "byok", "eyebrow": "Your own key", "h2": "Use your own key <em>for more.</em>",
                      "p": "Add an API key from any supported provider in AI settings. Usage then goes to your provider account, at their prices, and the allowance below does not apply to you. Your key is stored encrypted and never shown again.",
                      "ticks": ["Supported providers: " + ", ".join(provs) + ".", "Some providers have free tiers, and Ollama runs on your own computer.", "Heavy users can also upgrade inside the app for a bigger allowance."]}],
        "example": ("Included AI allowance (when using the shared key)", "The numbers shown are the limits the app applies today to a free account. They can change, and the app shows your usage.",
                    [("AI assistant (chat)", f"{limits.PLANS['free']['chat_week']:,} tokens per week"), ("Deep research report", f"{limits.PLANS['free']['research_month']} per month"),
                     ("Stock story, run by hand", f"{limits.PLANS['free']['story_manual_month']} per month"),
                     ("Stock story, automatic", f"Monthly, up to {limits.PLANS['free']['story_auto_max']} stocks"),
                     ("Community briefing", "Weekly"),
                     ("Screener, rules, portfolio, monitoring and alerts", "No AI used, no limit from this allowance")]),
        "faq": [("What is a token?", "A token is a small piece of text, roughly three-quarters of a word. Both your question and the answer count."),
                ("What happens when I reach the limit?", "The app tells you which limit you reached and when it resets, and points you to the upgrade or to AI settings, where you can add your own key. Your data and the non-AI features keep working."),
                ("Does an own key cost me?", "Your provider bills you at its own prices. Tenetfolio adds no charge for it."),
                ("Is my data sent to the AI provider?", "Yes, the text of your request and the relevant stock, portfolio or statement data goes to the provider you use, under that provider's privacy terms. See the Privacy policy."),
                ("Is there a paid plan?", "An optional upgrade for heavy AI use is available inside the app once you sign in. Everything without AI stays free.")],
        "related": [("/features", "All features"), ("/privacy", "Privacy"), ("/terms", "Terms")],
    }


def _render_page(request: Request, slug: str, page: dict):
    from app.routes.google_auth import google_enabled
    ld = {"@context": "https://schema.org", "@type": "FAQPage",
          "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in page["faq"]]}
    return templates.TemplateResponse("seo_page.html", {
        "request": request, "cta_href": "/auth/google" if google_enabled() else "/login", "active_nav": "", "site": SITE, "slug": slug, "p": page,
        "faq_jsonld": json.dumps(ld, ensure_ascii=False).replace("</", "<\\/"), "cov": _coverage() if page.get("coverage") else None})


@router.get("/portfolio-analysis", response_class=HTMLResponse)
def portfolio_analysis(request: Request):
    return _render_page(request, "portfolio-analysis", PAGES["portfolio-analysis"])


@router.get("/stock-screener", response_class=HTMLResponse)
def stock_screener(request: Request):
    return _render_page(request, "stock-screener", PAGES["stock-screener"])


@router.get("/features", response_class=HTMLResponse)
def features(request: Request):
    return _render_page(request, "features", PAGES["features"])


@router.get("/how-ai-usage-works", response_class=HTMLResponse)
def how_ai_usage_works(request: Request):
    return _render_page(request, "how-ai-usage-works", _ai_usage_page())
