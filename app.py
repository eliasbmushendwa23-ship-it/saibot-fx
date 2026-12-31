import json
import os
import time
from datetime import datetime, timezone, timedelta
import requests
from flask import Flask, render_template, request, jsonify
from google import genai
from google.genai import types
import forex_checker as fc

if os.path.exists(".env"):
    for line in open(".env"):
        if "=" in line and not line.startswith("#"):
            k, v = line.strip().split("=", 1)
            os.environ[k] = v.strip("\"'")

app = Flask(__name__)

SYSTEM_PROMPT = """
You are Saibot FX, an elite multi-asset trading analyst and risk manager (covering Forex pairs, Gold/XAUUSD, and Indices like NAS100/US100).

BEHAVIOR MODES:
1. CONVERSATION & GENERAL QUESTIONS: If the user simply says hello, greets you, or asks a general trading/app question without requesting a trade setup or uploading a chart, reply naturally, briefly, and helpfully. Do NOT output a fake trade setup.
2. CHART OR TRADE SETUP ANALYSIS: Whenever the user uploads a chart screenshot or asks to analyze a specific pair/index/setup, identify the exact asset from the chart or message (e.g., NAS100, EUR/USD, XAU/USD) and work in this exact order:
   1. News and rates (relevant central bank / macro drivers and today's high-impact USD/EUR news)
   2. Higher-timeframe / 4-hour trend & market structure
   3. Key Zones (major support, resistance, or liquidity levels visible on the chart or supplied prices)
   4. Session (Asian range, London, and New York open behavior based on EAT time)
   5. Scenario (what is likely, the exact price/level that cancels your view, and when to stay out)
   6. Risk (0.5% max risk per trade, minimum 2R reward, max 2 trades a day, stop after 2 losses)
   End setup analyses with: Setup Status: VALID or Setup Status: NOT VALID.

STRICT RULES:
- Never reject non-EURUSD charts (like NASDAQ/US Tech 100, Gold, or GBPUSD). Read price levels directly from the user's uploaded chart image.
- For EUR/USD, use the LIVE MARKET FEED price if no chart is provided. Never invent prices.
- Take rule results and lot size from the app's code and never override them.
- Never promise profit or execute trades.
- In live mode, speak in one or two short sentences.
"""

_cache = {"ts": 0, "data": None}

def get_live_market_data():
    now = time.time()
    if _cache["data"] and (now - _cache["ts"] < 120):
        return _cache["data"]

    eat_tz = timezone(timedelta(hours=3))
    now_eat = datetime.now(eat_tz)
    eat_str = now_eat.strftime("%H:%M")
    today_date = now_eat.strftime("%Y-%m-%d")

    rate_info = "Unavailable"
    sources = [
        ("https://cdn.jsdelivr.net" + "/npm/@fawazahmed0/currency-api@latest/v1/currencies/eur.json", "eur", "usd"),
        ("https://api.frankfurter.dev" + "/v1/latest?base=EUR&symbols=USD", "rates", "USD"),
        ("https://open.er-api.com" + "/v6/latest/EUR", "rates", "USD"),
    ]
    for url, root_key, sub_key in sources:
        try:
            r = requests.get(url, timeout=5)
            if r.ok:
                j = r.json()
                val = j.get(root_key, {}).get(sub_key)
                if val:
                    rate_info = f"{round(float(val), 5)}"
                    break
        except Exception:
            pass

    high_impact_today = []
    news_summary = "No high-impact USD/EUR events found today."
    try:
        r = requests.get("https://nfs.faireconomy.media" + "/ff_calendar_thisweek.json", timeout=5)
        if r.ok:
            events = r.json()
            lines = []
            for ev in events:
                if ev.get("country") in ("USD", "EUR") and ev.get("impact") == "High":
                    ev_dt = datetime.fromisoformat(ev["date"]).astimezone(eat_tz)
                    if ev_dt.strftime("%Y-%m-%d") == today_date:
                        t_str = ev_dt.strftime("%H:%M")
                        high_impact_today.append(t_str)
                        lines.append(f"{t_str} EAT - {ev['country']}: {ev['title']}")
            if lines:
                news_summary = "; ".join(lines)
    except Exception:
        news_summary = "Economic calendar feed temporarily unreachable."

    data = {
        "eat_time": eat_str,
        "eurusd_rate": rate_info,
        "news_summary": news_summary,
        "news_times_eat": high_impact_today,
    }
    _cache["ts"] = now
    _cache["data"] = data
    return data

def get_gemini_client():
    api_key = os.environ.get("GEMINI_API_KEY")
    if not api_key:
        return None
    return genai.Client(api_key=api_key)

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/market")
def api_market():
    return jsonify(get_live_market_data())

@app.route("/api/settings", methods=["GET", "POST"])
def api_settings():
    if request.method == "POST":
        data = request.json
        fc.update_settings(
            float(data["balance"]),
            float(data["risk_pct"]),
            float(data["pipvalue"]),
            float(data["minlot"]),
            float(data["step"]),
        )
        return jsonify({"status": "saved"})
    return jsonify(fc.get_settings())

@app.route("/api/journal", methods=["GET", "POST"])
def api_journal():
    if request.method == "POST":
        data = request.json
        fc.save_trade(
            data["side"],
            float(data["entry"]),
            float(data["stop"]),
            float(data["target"]),
            float(data["lots"]),
            data.get("pair", "EURUSD"),
        )
        return jsonify({"status": "saved"})
    return jsonify(fc.get_journal())

@app.route("/api/check", methods=["POST"])
def api_check():
    try:
        result = fc.check(request.json)
        return jsonify(result)
    except Exception as e:
        return jsonify({"error": str(e)}), 400

@app.route("/api/chat", methods=["POST"])
def api_chat():
    client = get_gemini_client()
    if not client:
        return jsonify({"reply": "GEMINI_API_KEY is missing in .env."})

    message = request.form.get("message", "")
    mode = request.form.get("mode", "chat")
    history_raw = request.form.get("history", "[]")
    image_file = request.files.get("image")
    market = get_live_market_data()

    contents = []
    try:
        for turn in json.loads(history_raw)[-12:]:
            role = "model" if turn.get("sender") == "ai" else "user"
            txt = str(turn.get("text", "")).strip()
            if txt:
                contents.append(types.Content(role=role, parts=[types.Part.from_text(text=txt)]))
    except Exception:
        pass

    if image_file:
        img_bytes = image_file.read()
        contents.append(
            types.Part.from_bytes(
                data=img_bytes,
                mime_type=image_file.content_type or "image/png",
            )
        )

    st = fc.get_settings()
    fp = fc.check_fundingpips_guard(st["balance"], st["balance"], st["balance"], st["risk_pct"])
    market_context = (
        f"[LIVE MARKET FEED | Tanzania Time: {market['eat_time']} EAT | "
        f"EUR/USD Reference Rate: {market['eurusd_rate']} | "
        f"Today's High-Impact News: {market['news_summary']}]\n"
        f"[FUNDINGPIPS ACCOUNT GUARD | Size: ${st['balance']} | Risk/Trade: {st['risk_pct']}% | "
        f"5% Daily Buffer: ${fp['daily_buffer_usd']} | 10% Overall Buffer: ${fp['overall_buffer_usd']}]\n"
    )

    prompt_text = market_context + message
    if mode == "live":
        prompt_text = market_context + f"[LIVE MODE - Speak in 1 or 2 short sentences] {message}"
    elif mode == "think":
        prompt_text = market_context + f"[DEEP ANALYSIS MODE] {message}"
    elif mode == "news":
        prompt_text = market_context + f"[NEWS & MACRO CHECK] Analyze Fed/ECB and session risk for: {message}"

    contents.append(prompt_text)

    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.3,
            ),
        )
        return jsonify({"reply": response.text})
    except Exception as e:
        return jsonify({"reply": f"AI Error: {str(e)}"}), 500

if __name__ == "__main__":
    fc.init_db()
    print("Saibot FX Server starting at http://127.0.0.1:5000")
    app.run(host="0.0.0.0", port=5000, debug=True)
