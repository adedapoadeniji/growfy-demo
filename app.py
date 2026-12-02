import hashlib
import json
import os
from datetime import datetime
from functools import wraps

from dotenv import load_dotenv
from flask import Flask, abort, flash, redirect, render_template, request, send_from_directory, session, url_for
from openai import AzureOpenAI
from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename

import market
from db import close_db, get_db, init_db

load_dotenv()

endpoint = os.environ["ENDPOINT"]
model_name = os.environ.get("MODEL_NAME", "gpt-6.1-sol")

api_key = os.environ["API_KEY"]
api_version = "2024-12-01-preview"

ai = AzureOpenAI(
    api_version=api_version,
    azure_endpoint=endpoint,
    api_key=api_key,
)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "growfy-dev-secret")
app.teardown_appcontext(close_db)
init_db()

UPLOAD_DIR = os.path.join(os.path.dirname(__file__), "uploads")
TAX_BANDS = ["Basic rate", "Higher rate", "Additional rate"]
LEVELS = ["Low", "Medium", "High"]
DOC_TYPES = ["Request", "Signed document", "Change request", "Contract", "Mandate"]
NEW_CLIENT = {"name": "", "bank": "", "age": 40, "horizon": 10, "tax_band": "Basic rate", "liquidity": "Medium",
              "risk": "Medium", "goal": "", "exclusions": "", "amount": 10000, "comments": ""}
LINKS = [
    ("MoneyHelper: investing basics", "https://www.moneyhelper.org.uk/en/savings/investing"),
    ("FCA: investing safely", "https://www.fca.org.uk/consumers/investing"),
    ("GOV.UK: Individual Savings Accounts (ISAs)", "https://www.gov.uk/individual-savings-accounts"),
]
DISCLAIMER = "Educational guidance, not financial advice. Past performance does not guarantee future results."

CHECK_PROMPT = """You review client profiles at a UK investment firm before any advice is given. Look for details
that contradict each other or do not make sense: between the profile fields, the manager's comments and the
client's documents (requests, contracts, mandates). Only flag real problems a human must resolve. Do not flag
missing optional details or matters of style.

Respond with ONLY a JSON object: {"issues": ["one sentence per problem"]}. Use an empty list if there are none."""

RECOMMEND_PROMPT = """You are an investment analyst at a UK wealth management firm. Using the client profile, the
client's documents and the market data provided, recommend how to split the client's money across these asset
classes only (use the names exactly):
{assets}

Rules:
- Mandates and exclusions in the profile and documents are hard rules. Never break them.
- Base your reasoning on the market data provided and quote figures from it in each reason.
- Fit the allocation to the client's horizon, risk tolerance, liquidity needs and goal.
- Consider UK tax wrappers (ISA, Lifetime ISA, pension/SIPP) that suit the client's tax band.
- Do not promise returns. Past performance does not guarantee future results.

Respond with ONLY a JSON object in exactly this shape:
{
  "summary": "3-4 sentence overview of the strategy",
  "allocations": [{"asset": "one of the names above", "percent": 40, "reason": "why it fits, citing the data"}],
  "tax_wrappers": "how to hold the investments tax-efficiently",
  "timeline": [{"when": "e.g. Now, Month 3, Every year", "action": "what to do"}],
  "risks": ["key risk"],
  "next_steps": ["practical step"],
  "compliance": [{"rule": "each mandate or exclusion", "followed": true, "explanation": "how the allocation respects it"}]
}
Percents must be whole numbers that add up to 100. Leave out asset classes at 0%."""

SUMMARY_PROMPT = """Write a one-page summary of an investment recommendation for the client to read. Use plain
English with no jargon, about 250 words, addressed to the client by first name and written by their investment
manager. Cover what we recommend and why, how the money is split (with £ amounts), the range of possible outcomes
over their horizon, the main risks and the next steps. Say that this is guidance and that past performance does
not guarantee future results. No markdown. Separate paragraphs with a blank line.

Respond with ONLY a JSON object: {"text": "the summary"}"""

# Words in a client's exclusions that rule out an asset class
EXCLUSION_WORDS = {
    "Global equities": ["equit"],
    "UK equities": ["equit"],
    "UK government bonds": ["bond", "gilt"],
    "UK property": ["property", "real estate", "reit"],
    "Gold": ["gold", "commodit"],
}


@app.template_filter("money")
def money(value):
    return f"£{value:,.0f}"


@app.template_filter("pct")
def pct(value):
    return f"{value:.1%}"


def now():
    return datetime.now().strftime("%d %b %Y %H:%M")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "manager_id" not in session:
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


def get_client(cid):
    """A client of the logged-in manager, or 404 so other managers' clients stay invisible."""
    c = get_db().execute("SELECT * FROM clients WHERE id = ? AND manager_id = ?",
                         (cid, session["manager_id"])).fetchone()
    if c is None:
        abort(404)
    return c


def get_documents(cid):
    return get_db().execute("SELECT * FROM documents WHERE client_id = ? ORDER BY date DESC", (cid,)).fetchall()


def get_limits(cid):
    return get_db().execute("SELECT * FROM mandate_limits WHERE client_id = ? ORDER BY asset_group, kind",
                            (cid,)).fetchall()


def limit_text(limit):
    return f"{limit['asset_group']} {'at most' if limit['kind'] == 'max' else 'at least'} {limit['percent']:g}%"


def log(cid, action, detail=""):
    db = get_db()
    db.execute("INSERT INTO activity (client_id, at, manager, action, detail) VALUES (?, ?, ?, ?, ?)",
               (cid, now(), session["manager_name"], action, detail))
    db.commit()


def clear_checks(cid):
    """Profile, records or limits changed, so the data checks must run again."""
    get_db().execute("UPDATE clients SET flags=NULL, override_reason=NULL, override_by=NULL, override_at=NULL "
                     "WHERE id=?", (cid,))


def latest_recommendation(cid):
    row = get_db().execute("SELECT * FROM recommendations WHERE client_id = ? ORDER BY id DESC LIMIT 1",
                           (cid,)).fetchone()
    return (row["id"], json.loads(row["data"])) if row else (None, None)


def read_client_form(form):
    data = {f: form.get(f, "").strip() for f in
            ["name", "bank", "tax_band", "liquidity", "risk", "goal", "exclusions", "comments"]}
    try:
        data["age"] = int(form["age"])
        data["horizon"] = int(form["horizon"])
        data["amount"] = float(form.get("amount") or 0)
    except (KeyError, ValueError):
        return None
    return data if data["name"] and data["bank"] else None


def ask_json(system, user, max_tokens=4000):
    response = ai.chat.completions.create(
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_completion_tokens=max_tokens,
        model=model_name,
    )
    content = response.choices[0].message.content.strip()
    # Tolerate the model wrapping its JSON in a ```json fence
    if content.startswith("```"):
        content = content.strip("`").removeprefix("json").strip()
    return json.loads(content)


def client_context(c, docs, limits):
    lines = [
        f"Client: {c['name']} (bank: {c['bank']})",
        f"Age: {c['age']}",
        f"Investment horizon: {c['horizon']} years",
        f"UK tax band: {c['tax_band']}",
        f"Liquidity needs: {c['liquidity']}",
        f"Risk tolerance: {c['risk']}",
        f"Primary goal: {c['goal'] or 'not specified'}",
        f"Exclusions: {c['exclusions'] or 'none'}",
        f"Amount to invest: £{c['amount']:,.2f}",
        f"Manager comments: {c['comments'] or 'none'}",
        "Mandate limits (hard rules, as % of the whole portfolio): "
        + ("; ".join(limit_text(l) for l in limits) or "none"),
        "Client documents:",
    ]
    for d in docs:
        lines.append(f"- [{d['type']}] {d['title']} ({d['date']}, {d['status']}): {d['details'] or 'no details'}")
    if not docs:
        lines.append("- none")
    return "\n".join(lines)


def rule_checks(c, limits):
    flags = []
    if sum(l["percent"] for l in limits if l["kind"] == "min") > 100:
        flags.append("The minimum mandate limits add up to more than 100%, so no allocation can meet them all.")
    for group in market.ASSET_GROUPS:
        lows = [l["percent"] for l in limits if l["asset_group"] == group and l["kind"] == "min"]
        highs = [l["percent"] for l in limits if l["asset_group"] == group and l["kind"] == "max"]
        if lows and highs and max(lows) > min(highs):
            flags.append(f"The mandate limits for {group} contradict each other: "
                         f"at least {max(lows):g}% but at most {min(highs):g}%.")
    if c["age"] < 18:
        flags.append(f"Client age is {c['age']}. Clients must be 18 or over.")
    if c["age"] + c["horizon"] > 100:
        flags.append(f"A {c['horizon']}-year horizon takes the client to age {c['age'] + c['horizon']}.")
    if c["horizon"] <= 0:
        flags.append("The investment horizon must be at least 1 year.")
    if c["amount"] <= 0:
        flags.append("Enter an amount to invest greater than £0.")
    if c["liquidity"] == "High" and c["risk"] == "High" and c["horizon"] >= 10:
        flags.append("High liquidity needs don't fit with high risk and a long horizon: "
                     "the client may need cash just when markets are down.")
    if c["risk"] == "High" and 0 < c["horizon"] < 3:
        flags.append("High risk with a horizon under 3 years leaves little time to recover from a fall.")
    return flags


def run_checks(c, docs, limits):
    flags = rule_checks(c, limits)
    try:
        flags += ask_json(CHECK_PROMPT, client_context(c, docs, limits)).get("issues", [])
    except Exception as e:
        flags.append(f"The AI check could not run ({e}). Please review the profile yourself.")
    return flags


def clean_weights(allocations):
    """Keep only known asset classes and make the percents whole numbers adding up to 100."""
    weights = {}
    for a in allocations:
        if a.get("asset") in market.ASSETS:
            weights[a["asset"]] = weights.get(a["asset"], 0) + float(a.get("percent", 0))
    total = sum(weights.values())
    if total <= 0:
        raise ValueError("the model returned no usable allocation")
    weights = {k: round(v * 100 / total) for k, v in weights.items() if v > 0}
    weights[max(weights, key=weights.get)] += 100 - sum(weights.values())
    return weights


def exclusion_checks(exclusions, weights):
    results = []
    text = exclusions.lower()
    for asset, words in EXCLUSION_WORDS.items():
        word = next((w for w in words if w in text), None)
        if word:
            results.append({
                "rule": f"Exclusion \"{exclusions}\" rules out {asset}",
                "followed": weights.get(asset, 0) == 0,
                "explanation": f"{asset} is {weights.get(asset, 0)}% of the portfolio.",
                "source": "Python check",
            })
    return results


def limit_checks(limits, weights):
    results = []
    for l in limits:
        actual = sum(weights.get(a, 0) for a in market.ASSET_GROUPS[l["asset_group"]])
        results.append({
            "rule": f"Mandate limit: {limit_text(l)}",
            "followed": actual <= l["percent"] if l["kind"] == "max" else actual >= l["percent"],
            "explanation": f"{l['asset_group']} is {actual}% of the portfolio.",
            "source": "Python check",
        })
    return results


def python_checks(c, limits, weights):
    return limit_checks(limits, weights) + exclusion_checks(c["exclusions"], weights)


def build_recommendation(c, docs, limits, flags):
    data = market.market_data()
    system = RECOMMEND_PROMPT.replace("{assets}", "\n".join(f"- {a}" for a in market.ASSETS))
    prompt = client_context(c, docs, limits) + "\n\nMarket data:\n" + market.describe(data)
    result = ask_json(system, prompt, max_tokens=8000)
    weights = clean_weights(result.get("allocations", []))

    # Give the AI one chance to fix any hard rule it broke
    broken = [x for x in python_checks(c, limits, weights) if not x["followed"]]
    if broken:
        prompt += "\n\nYour previous allocation broke these hard rules. Fix them:\n" + "\n".join(
            f"- {x['rule']} ({x['explanation']})" for x in broken)
        result = ask_json(system, prompt, max_tokens=8000)
        weights = clean_weights(result.get("allocations", []))

    reasons = {a.get("asset"): a.get("reason", "") for a in result.get("allocations", [])}
    allocations = [{
        "asset": asset,
        "ticker": market.ASSETS[asset],
        "percent": pct_,
        # Work out amounts here rather than trusting the model's arithmetic
        "amount": c["amount"] * pct_ / 100,
        "reason": reasons.get(asset, ""),
    } for asset, pct_ in sorted(weights.items(), key=lambda kv: -kv[1])]

    checks = python_checks(c, limits, weights)
    compliance = checks + [{**item, "source": "AI review"} for item in result.get("compliance", [])]

    return {
        "created_at": now(),
        "inputs": {k: c[k] for k in NEW_CLIENT},
        "summary": result.get("summary", ""),
        "allocations": allocations,
        "tax_wrappers": result.get("tax_wrappers", ""),
        "timeline": result.get("timeline", []),
        "risks": result.get("risks", []),
        "next_steps": result.get("next_steps", []),
        "compliance": compliance,
        "breaches": [x["rule"] for x in checks if not x["followed"]],
        "analysis": market.analyse_portfolio(weights, c["amount"], c["horizon"], data),
        "market": data["assets"],
        "correlations": data["correlations"],
        "rf": data["rf"],
        "period": f"{data['start']} to {data['as_of']}",
        "flags": flags,
        "override": {"reason": c["override_reason"], "by": c["override_by"], "at": c["override_at"]}
        if c["override_reason"] else None,
    }


def signature_code(text):
    return hashlib.sha256(text.encode()).hexdigest()[:16].upper()


# ---------- Pages ----------

@app.route("/")
def landing():
    return render_template("landing.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        m = get_db().execute("SELECT * FROM managers WHERE username = ?",
                             (request.form.get("username", "").strip(),)).fetchone()
        if m and check_password_hash(m["password_hash"], request.form.get("password", "")):
            session.clear()
            session["manager_id"], session["manager_name"] = m["id"], m["name"]
            return redirect(url_for("clients"))
        flash("Wrong username or password.")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("landing"))


@app.route("/clients")
@login_required
def clients():
    rows = get_db().execute("SELECT * FROM clients WHERE manager_id = ? ORDER BY name",
                            (session["manager_id"],)).fetchall()
    return render_template("clients.html", clients=rows)


@app.route("/clients/new", methods=["GET", "POST"])
@login_required
def new_client():
    c = NEW_CLIENT
    if request.method == "POST":
        data = read_client_form(request.form)
        if data is None:
            flash("Please fill in the name, bank, age and horizon.")
            c = NEW_CLIENT | request.form.to_dict()
        else:
            db = get_db()
            cur = db.execute(
                """INSERT INTO clients (manager_id, name, bank, age, horizon, tax_band, liquidity, risk, goal,
                   exclusions, amount, comments) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (session["manager_id"], *(data[k] for k in NEW_CLIENT)),
            )
            db.commit()
            log(cur.lastrowid, "Created client")
            return redirect(url_for("profile", cid=cur.lastrowid))
    return render_template("client_new.html", c=c, tax_bands=TAX_BANDS, levels=LEVELS)


@app.post("/clients/<int:cid>/delete")
@login_required
def delete_client(cid):
    c = get_client(cid)
    db = get_db()
    db.execute("DELETE FROM clients WHERE id = ?", (cid,))
    db.commit()
    flash(f"Removed {c['name']}.")
    return redirect(url_for("clients"))


@app.route("/clients/<int:cid>")
@login_required
def profile(cid):
    c = get_client(cid)
    rec_id, rec = latest_recommendation(cid)
    activity = get_db().execute("SELECT * FROM activity WHERE client_id = ? ORDER BY id DESC LIMIT 50",
                                (cid,)).fetchall()
    return render_template("profile.html", c=c, docs=get_documents(cid), rec=rec, limits=get_limits(cid),
                           activity=activity, asset_groups=market.ASSET_GROUPS, limit_text=limit_text,
                           flags=json.loads(c["flags"]) if c["flags"] else [],
                           tax_bands=TAX_BANDS, levels=LEVELS, doc_types=DOC_TYPES)


@app.post("/clients/<int:cid>/edit")
@login_required
def edit_client(cid):
    get_client(cid)
    data = read_client_form(request.form)
    if data is None:
        flash("Please fill in the name, bank, age and horizon.")
    else:
        db = get_db()
        db.execute(
            """UPDATE clients SET name=?, bank=?, age=?, horizon=?, tax_band=?, liquidity=?, risk=?, goal=?,
               exclusions=?, amount=?, comments=? WHERE id=?""",
            (*(data[k] for k in NEW_CLIENT), cid),
        )
        clear_checks(cid)
        db.commit()
        log(cid, "Edited profile")
        flash("Profile saved.")
    return redirect(url_for("profile", cid=cid))


@app.post("/clients/<int:cid>/documents")
@login_required
def add_document(cid):
    get_client(cid)
    form = request.form
    if not form.get("title", "").strip() or form.get("type") not in DOC_TYPES:
        flash("A document needs a type and a title.")
        return redirect(url_for("profile", cid=cid))

    filename = None
    upload = request.files.get("file")
    if upload and upload.filename:
        os.makedirs(UPLOAD_DIR, exist_ok=True)
        filename = f"{cid}_{datetime.now():%Y%m%d%H%M%S}_{secure_filename(upload.filename)}"
        upload.save(os.path.join(UPLOAD_DIR, filename))

    db = get_db()
    db.execute(
        "INSERT INTO documents (client_id, type, title, date, status, details, filename) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (cid, form["type"], form["title"].strip(), form.get("date") or datetime.now().strftime("%Y-%m-%d"),
         form.get("status", "").strip() or "Open", form.get("details", "").strip(), filename),
    )
    clear_checks(cid)
    db.commit()
    log(cid, "Added record", f"{form['type']}: {form['title'].strip()}")
    return redirect(url_for("profile", cid=cid))


@app.post("/clients/<int:cid>/limits")
@login_required
def add_limit(cid):
    get_client(cid)
    form = request.form
    try:
        percent = float(form["percent"])
    except (KeyError, ValueError):
        percent = -1
    if form.get("asset_group") not in market.ASSET_GROUPS or form.get("kind") not in ("max", "min") \
            or not 0 <= percent <= 100:
        flash("A mandate limit needs an asset group, at most/at least, and a percent from 0 to 100.")
        return redirect(url_for("profile", cid=cid))
    db = get_db()
    db.execute("INSERT INTO mandate_limits (client_id, asset_group, kind, percent) VALUES (?, ?, ?, ?)",
               (cid, form["asset_group"], form["kind"], percent))
    clear_checks(cid)
    db.commit()
    log(cid, "Added mandate limit", limit_text({"asset_group": form["asset_group"], "kind": form["kind"],
                                                 "percent": percent}))
    return redirect(url_for("profile", cid=cid))


@app.post("/clients/<int:cid>/limits/<int:limit_id>/delete")
@login_required
def delete_limit(cid, limit_id):
    get_client(cid)
    db = get_db()
    limit = db.execute("SELECT * FROM mandate_limits WHERE id = ? AND client_id = ?", (limit_id, cid)).fetchone()
    if limit:
        db.execute("DELETE FROM mandate_limits WHERE id = ?", (limit_id,))
        clear_checks(cid)
        db.commit()
        log(cid, "Removed mandate limit", limit_text(limit))
    return redirect(url_for("profile", cid=cid))


@app.route("/clients/<int:cid>/documents/<int:doc_id>/file")
@login_required
def document_file(cid, doc_id):
    get_client(cid)
    doc = get_db().execute("SELECT * FROM documents WHERE id = ? AND client_id = ?", (doc_id, cid)).fetchone()
    if doc is None or not doc["filename"]:
        abort(404)
    return send_from_directory(UPLOAD_DIR, doc["filename"])


@app.post("/clients/<int:cid>/recommend")
@login_required
def recommend(cid):
    c = get_client(cid)
    docs = get_documents(cid)
    limits = get_limits(cid)
    db = get_db()

    if c["override_reason"]:
        flags = json.loads(c["flags"] or "[]")
    else:
        flags = run_checks(c, docs, limits)
        db.execute("UPDATE clients SET flags = ? WHERE id = ?", (json.dumps(flags), cid))
        db.commit()
        log(cid, "Ran data checks", f"{len(flags)} issue(s) found" if flags else "No issues found")
        if flags:
            flash("Needs human review: fix the issues below, or override them with a reason.")
            return redirect(url_for("profile", cid=cid))

    try:
        rec = build_recommendation(c, docs, limits, flags)
    except json.JSONDecodeError:
        flash("The model returned an unexpected response. Please try again.")
        return redirect(url_for("profile", cid=cid))
    except Exception as e:
        flash(f"Could not create a recommendation: {e}")
        return redirect(url_for("profile", cid=cid))

    db.execute("INSERT INTO recommendations (client_id, created_at, data) VALUES (?, ?, ?)",
               (cid, rec["created_at"], json.dumps(rec)))
    db.commit()
    detail = ", ".join(f"{a['asset']} {a['percent']}%" for a in rec["allocations"])
    if rec["breaches"]:
        detail += f". Breaks {len(rec['breaches'])} hard rule(s)"
    log(cid, "Generated recommendation", detail)
    return redirect(url_for("recommendation", cid=cid))


@app.post("/clients/<int:cid>/override")
@login_required
def override(cid):
    get_client(cid)
    reason = request.form.get("reason", "").strip()
    if not reason:
        flash("Please give a reason for the override.")
        return redirect(url_for("profile", cid=cid))
    db = get_db()
    db.execute("UPDATE clients SET override_reason=?, override_by=?, override_at=? WHERE id=?",
               (reason, session["manager_name"], now(), cid))
    db.commit()
    log(cid, "Overrode review flags", reason)
    return recommend(cid)


@app.route("/clients/<int:cid>/recommendation")
@login_required
def recommendation(cid):
    c = get_client(cid)
    rec_id, rec = latest_recommendation(cid)
    if rec is None:
        return redirect(url_for("profile", cid=cid))
    summary = get_db().execute("SELECT * FROM summaries WHERE recommendation_id = ?", (rec_id,)).fetchone()
    return render_template("recommendation.html", c=c, rec=rec, summary=summary, links=LINKS,
                           disclaimer=DISCLAIMER)


def get_summary(cid):
    rec_id, rec = latest_recommendation(cid)
    if rec is None:
        abort(404)
    summary = get_db().execute("SELECT * FROM summaries WHERE recommendation_id = ?", (rec_id,)).fetchone()
    return rec_id, rec, summary


@app.post("/clients/<int:cid>/summary/create")
@login_required
def create_summary(cid):
    c = get_client(cid)
    rec_id, rec, summary = get_summary(cid)
    if rec.get("breaches"):
        flash("This recommendation breaks a hard rule, so it can't go to the client. "
              "Fix the profile or limits and generate a new one.")
        return redirect(url_for("recommendation", cid=cid))
    if summary is None:
        p = rec["analysis"]["projection"]
        money_basis = "in today's money, after fees and inflation" if "assumptions" in rec["analysis"] else ""
        facts = "\n".join([
            f"Client first name: {c['name'].split()[0]}",
            f"Manager: {session['manager_name']}",
            f"Amount: £{c['amount']:,.0f}, horizon: {c['horizon']} years, goal: {c['goal']}",
            "Allocation: " + "; ".join(f"{a['asset']} {a['percent']}% (£{a['amount']:,.0f})"
                                       for a in rec["allocations"]),
            f"Projected value after {p['years'][-1]} years {money_basis}: worst case £{p['worst'][-1]:,.0f}, "
            f"expected £{p['expected'][-1]:,.0f}, best case £{p['best'][-1]:,.0f}",
            f"Strategy: {rec['summary']}",
            f"Tax wrappers: {rec['tax_wrappers']}",
            "Risks: " + "; ".join(rec["risks"]),
            "Next steps: " + "; ".join(rec["next_steps"]),
        ])
        try:
            text = ask_json(SUMMARY_PROMPT, facts)["text"].strip()
        except Exception as e:
            flash(f"Could not write the summary: {e}")
            return redirect(url_for("recommendation", cid=cid))
        db = get_db()
        db.execute("INSERT INTO summaries (recommendation_id, text) VALUES (?, ?)", (rec_id, text))
        db.commit()
        log(cid, "Created client summary", "Draft")
    return redirect(url_for("summary", cid=cid))


@app.route("/clients/<int:cid>/summary")
@login_required
def summary(cid):
    c = get_client(cid)
    rec_id, rec, s = get_summary(cid)
    if s is None:
        return redirect(url_for("recommendation", cid=cid))
    return render_template("summary.html", c=c, rec=rec, s=s)


@app.post("/clients/<int:cid>/summary/edit")
@login_required
def edit_summary(cid):
    get_client(cid)
    rec_id, rec, s = get_summary(cid)
    text = request.form.get("text", "").replace("\r\n", "\n").strip()
    if s and text:
        db = get_db()
        # Editing removes any signature: the manager must approve the new text
        db.execute("UPDATE summaries SET text=?, status='Draft', signature=NULL, signed_by=NULL, signed_at=NULL, "
                   "code=NULL WHERE id=?", (text, s["id"]))
        db.commit()
        log(cid, "Edited client summary", "Signature removed" if s["signature"] else "")
        flash("Summary saved as a draft." + (" The signature was removed." if s["signature"] else ""))
    return redirect(url_for("summary", cid=cid))


@app.post("/clients/<int:cid>/summary/sign")
@login_required
def sign_summary(cid):
    get_client(cid)
    rec_id, rec, s = get_summary(cid)
    signature = request.form.get("signature", "")
    if s is None or not signature.startswith("data:image/png;base64,"):
        flash("Please draw your signature before approving.")
        return redirect(url_for("summary", cid=cid))
    db = get_db()
    code = signature_code(s["text"])
    db.execute("UPDATE summaries SET status='Approved', signature=?, signed_by=?, signed_at=?, code=? WHERE id=?",
               (signature, session["manager_name"], now(), code, s["id"]))
    db.commit()
    log(cid, "Approved and signed client summary", f"Verification code {code}")
    flash("Summary approved and signed. You can now download it.")
    return redirect(url_for("summary", cid=cid))


@app.route("/clients/<int:cid>/summary/print")
@login_required
def print_summary(cid):
    c = get_client(cid)
    rec_id, rec, s = get_summary(cid)
    if s is None or s["status"] != "Approved":
        flash("The summary must be approved and signed before it can be downloaded.")
        return redirect(url_for("summary", cid=cid))
    log(cid, "Opened client summary for download", f"Verification code {s['code']}")
    return render_template("summary_print.html", c=c, rec=rec, s=s, links=LINKS, disclaimer=DISCLAIMER,
                           verified=signature_code(s["text"]) == s["code"])


if __name__ == "__main__":
    app.run(debug=False)
