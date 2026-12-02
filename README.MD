<p align="center">
  <img src="static/growfy_logo.jpeg" alt="GROWFY logo" width="160">
</p>

<h1 align="center">GROWFY</h1>
<p align="center"><strong>Smarter money decisions, backed by data.</strong></p>

GROWFY is a web app for bank investment managers. A manager picks a client, enters an amount to invest and gets
a detailed recommendation for where to put the money. The recommendation is based on the client's profile,
documents and mandates, plus 10 years of real market data. The manager reviews and signs everything before
anything reaches the client.

> Built at a hackathon. This is a demo: it is educational guidance, not financial advice.

## Features

- **Manager logins:** each manager sees only their own clients.
- **Client profiles:** age, horizon, UK tax band, liquidity needs, risk tolerance, goal, exclusions and comments.
- **Client history:** requests, signed documents, change requests, contracts and mandates, with file uploads.
- **Mandate limits:** hard rules such as "Equities at most 70%", checked in code rather than by the AI.
- **Data checks:** Python rules and an AI review flag profiles that don't make sense. Flags block progress until
  a manager fixes them or overrides them with a reason.
- **Data-backed recommendations:**
  - allocation with £ amounts and a reason for each part
  - backtest against a 60/40 benchmark
  - stress tests (2018 sell-off, 2020 COVID crash, 2022 rate rises)
  - growth projections in today's money, after fees and inflation
  - correlations between asset classes
  - a "How we got here" section showing every input and formula
- **Client summary:** a plain-English, one-page version. The manager edits it, approves it and signs it by
  drawing on screen, then downloads it as a PDF with a verification code.
- **Activity log:** a record of who did what and when, for every client.

## How it works

```
Client profile + documents + mandate limits
        │
        ▼
Data checks (Python rules + AI review) ──► flags? ──► manager fixes or overrides
        │
        ▼
AI chooses an allocation using Yahoo Finance data
        │
        ▼
Python checks limits and exclusions (one AI retry, then block)
        │
        ▼
Python calculates: amounts, backtest, benchmark, stress tests, projections
        │
        ▼
Client summary ──► manager approves and signs ──► PDF download
```

The AI chooses and explains the allocation. **All calculations are done in Python**, so the numbers can be checked.

## Getting started

Requirements: Python 3.10 or later, and an Azure OpenAI endpoint and API key.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env              # macOS/Linux: cp .env.example .env
```

Fill in `API_KEY` and `ENDPOINT` (your Azure OpenAI endpoint) in `.env` (and set `SECRET_KEY` to any random text), then run:

```powershell
python app.py
```

Open http://127.0.0.1:5000. The database is created with demo data on the first run. Delete `growfy.db` to reset it.

### Demo logins

| Username | Password | Clients |
|---|---|---|
| `demo` | `demo123` | Sarah Thompson, David Okafor, Emma Clarke |
| `demo2` | `demo123` | Michael Brown, Aisha Khan |

Try **Sarah** for a clean recommendation, and **David** to see the data checks flag a profile that contradicts
his mandate.

## Data

| Asset class | Fund used for data |
|---|---|
| Global equities | Vanguard FTSE All-World (`VWRL.L`) |
| UK equities | Vanguard FTSE 100 (`VUKE.L`) |
| UK government bonds | iShares Core UK Gilts (`IGLT.L`) |
| Cash | iShares £ Ultrashort Bond (`ERNS.L`) |
| UK property | iShares UK Property (`IUKP.L`) |
| Gold | iShares Physical Gold (`SGLN.L`) |

- 10 years of monthly prices, adjusted for dividends, from Yahoo Finance via `yfinance`. The data is cached for a day.
- London-listed funds priced in pounds, so returns match what a UK investor would get.
- Assumptions: 2.5% yearly inflation and 0.3% yearly fees.

## Tech stack

Python, Flask, SQLite, Azure OpenAI, yfinance, pandas/numpy and Chart.js.

## Project structure

```
app.py            Routes, data checks, AI prompts, mandate checks, activity log
market.py         Yahoo Finance data, stats, backtest, stress tests, projections
db.py             Database tables and demo data
make_qr.py        Makes a branded QR code for a link (needs: pip install "qrcode[pil]")
templates/        HTML pages
static/           Logo
```

## Limitations

- Only 10 years of data, one fund per asset class. That period was strong for shares and weak for gilts.
- Projections use a simple statistical model and don't include regular contributions or tax.
- It doesn't cover FCA suitability, KYC/AML or capacity-for-loss assessment.
- The signature is a basic e-signature, not a legally binding one.
- Yahoo Finance data is unofficial and intended for personal use.

**Disclaimer:** GROWFY is a hackathon demo. It gives educational guidance, not financial advice. Past
performance does not guarantee future results.
