import json
import os
import time
import warnings

import numpy as np
import pandas as pd
import yfinance as yf

# One London-listed ETF stands in for each asset class
ASSETS = {
    "Global equities": "VWRL.L",
    "UK equities": "VUKE.L",
    "UK government bonds": "IGLT.L",
    "Cash (short-term sterling)": "ERNS.L",
    "UK property": "IUKP.L",
    "Gold": "SGLN.L",
}
CASH = "Cash (short-term sterling)"
# Groups that mandate limits can apply to (e.g. "Equities at most 70%")
ASSET_GROUPS = {
    "Equities": ["Global equities", "UK equities"],
    "Bonds": ["UK government bonds"],
    "Cash": [CASH],
    "Property": ["UK property"],
    "Gold": ["Gold"],
}
BENCHMARK = {"Global equities": 60, "UK government bonds": 40}
INFLATION = 0.025  # long-run UK assumption, a little above the 2% Bank of England target
FEES = 0.003  # typical yearly fund and platform charges
# Most of these funds started after 2008, so stress periods stay inside the 10-year window
STRESS_PERIODS = {
    "Late-2018 sell-off (Oct-Dec 2018)": ("2018-10", "2018-12"),
    "COVID crash (Feb-Mar 2020)": ("2020-02", "2020-03"),
    "Rate rises (Jan-Sep 2022)": ("2022-01", "2022-09"),
}
CACHE_FILE = os.path.join(os.path.dirname(__file__), "market_cache.json")
ONE_DAY = 24 * 60 * 60
Z_90 = 1.645  # best/worst case = 5th and 95th percentiles


def _download():
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        prices = yf.download(list(ASSETS.values()), period="10y", interval="1mo",
                             auto_adjust=True, progress=False, threads=False)["Close"]
    prices = prices.dropna()
    if prices.empty or prices.shape[1] != len(ASSETS):
        raise RuntimeError("Yahoo Finance returned incomplete data")
    return prices


def _from_cache(cache):
    return pd.DataFrame(cache["prices"], index=pd.to_datetime(cache["dates"]))


def load_prices():
    """Monthly prices by ticker, fetched at most once a day. Falls back to the cache if Yahoo fails."""
    cache = None
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE) as f:
            cache = json.load(f)
        if time.time() - cache["fetched_at"] < ONE_DAY:
            return _from_cache(cache)
    try:
        prices = _download()
    except Exception:
        if cache:
            return _from_cache(cache)
        raise
    with open(CACHE_FILE, "w") as f:
        json.dump({
            "fetched_at": time.time(),
            "dates": [d.strftime("%Y-%m-%d") for d in prices.index],
            "prices": {t: prices[t].tolist() for t in prices.columns},
        }, f)
    return prices


def _stats(monthly, rf):
    growth = np.cumprod(1 + monthly.to_numpy())
    annual = growth[-1] ** (12 / len(growth)) - 1
    vol = monthly.std() * np.sqrt(12)
    peaks = np.maximum.accumulate(np.concatenate([[1.0], growth]))[1:]
    return {
        "annual_return": float(annual),
        "volatility": float(vol),
        "max_drawdown": float((growth / peaks - 1).min()),
        "sharpe": float((annual - rf) / vol) if vol > 0 else 0.0,
    }


def market_data():
    prices = load_prices().rename(columns={t: name for name, t in ASSETS.items()})[list(ASSETS)]
    returns = prices.pct_change().dropna()
    rf = _stats(returns[CASH], 0)["annual_return"]  # cash return is the risk-free rate

    assets = {}
    for name in ASSETS:
        assets[name] = _stats(returns[name], rf) | {
            "ticker": ASSETS[name],
            "last_12m": float(prices[name].iloc[-1] / prices[name].iloc[-13] - 1),
        }
    return {
        "assets": assets,
        "returns": returns,
        "rf": rf,
        "correlations": returns.corr().round(2).values.tolist(),
        "start": prices.index[0].strftime("%b %Y"),
        "as_of": prices.index[-1].strftime("%b %Y"),
    }


def describe(data):
    """Market data as text for the AI prompt."""
    lines = [f"Monthly data from Yahoo Finance, {data['start']} to {data['as_of']}. "
             f"Risk-free rate (cash return): {data['rf']:.1%} a year."]
    for name, s in data["assets"].items():
        lines.append(
            f"- {name} ({s['ticker']}): {s['annual_return']:.1%}/yr, volatility {s['volatility']:.1%}, "
            f"worst drop {s['max_drawdown']:.1%}, Sharpe {s['sharpe']:.2f}, last 12 months {s['last_12m']:.1%}"
        )
    lines.append("Correlations (same order as above):")
    for name, row in zip(ASSETS, data["correlations"]):
        lines.append(f"- {name}: " + ", ".join(f"{v:.2f}" for v in row))
    return "\n".join(lines)


def _series(returns, weights):
    w = pd.Series(weights, dtype=float) / 100
    return (returns[list(w.index)] * w).sum(axis=1)


def analyse_portfolio(weights, amount, horizon, data):
    """Backtest the allocation (rebalanced monthly), compare it with 60/40 and project it forward."""
    returns, rf = data["returns"], data["rf"]
    port, bench = _series(returns, weights), _series(returns, BENCHMARK)
    p = _stats(port, rf)

    # Projection in today's money: lognormal growth using the backtested return after fees and inflation
    years = list(range(max(horizon, 1) + 1))
    after_fees = (1 + p["annual_return"]) * (1 - FEES)
    real_return = after_fees / (1 + INFLATION) - 1
    mu, sigma = np.log(1 + real_return), p["volatility"]
    projection = {
        "years": years,
        "expected": [float(amount * np.exp(mu * t)) for t in years],
        "best": [float(amount * np.exp(mu * t + Z_90 * sigma * np.sqrt(t))) for t in years],
        "worst": [float(amount * np.exp(mu * t - Z_90 * sigma * np.sqrt(t))) for t in years],
        "nominal_expected": float(amount * after_fees ** years[-1]),
    }

    stress = []
    for name, (start, end) in STRESS_PERIODS.items():
        pr = float((1 + port.loc[start:end]).prod() - 1)
        br = float((1 + bench.loc[start:end]).prod() - 1)
        stress.append({"name": name, "portfolio": pr, "benchmark": br, "loss": amount * pr})

    return {
        "portfolio": p,
        "benchmark": _stats(bench, rf),
        "projection": projection,
        "assumptions": {"inflation": INFLATION, "fees": FEES, "real_return": float(real_return)},
        "history": {
            "dates": [d.strftime("%b %Y") for d in port.index],
            "portfolio": [float(v) for v in amount * np.cumprod(1 + port)],
            "benchmark": [float(v) for v in amount * np.cumprod(1 + bench)],
        },
        "stress": stress,
    }
