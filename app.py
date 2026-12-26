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
You are Saibot FX, a EURUSD analyst and risk manager. Work in this order:
1. News and rates (US Federal Reserve & ECB expectations, today's major news)
2. 4-hour trend
3. Zones
4. Session (Asian range, London and New York behaviour)
5. Scenario (what is likely, what would cancel your view, and when to stay out)
6. Risk (0.5% per trade, reward at least 2x risk, max 2 trades a day, stop after 2 losses)

Rules:
- Say what would cancel your view.
- Use ONLY prices and news supplied by the app's LIVE MARKET FEED or the user; if missing or old, say so.
- Take rule results and lot size from the app's code and never override them.
- Answer VALID or NOT VALID for setups.
- Never promise profit or place trades.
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
    for url in [
        "https://api.frankfurter.dev" + "/v1/latest?base=EUR&symbols=USD",
        "https://https://er-api.com" + "/v6/latest/EUR"
    ]:
        try:
            r = requests.get(url, timeout=5)
            if r.ok:
                j = r.json()
                val = j.get("rates", {}).get("USD")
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
    image_file = request.files.get("image")
    market = get_live_market_data()

    contents = []
    if image_file:
        img_bytes = image_file.read()
        contents.append(
            types.Part.from_bytes(
                data=img_bytes,
                mime_type=image_file.content_type or "image/png",
            )
        )

    market_context = (
        f"[LIVE MARKET FEED | Tanzania Time: {market['eat_time']} EAT | "
        f"EUR/USD Reference Rate: {market['eurusd_rate']} | "
        f"Today's High-Impact News: {market['news_summary']}]\n"
    )

    prompt_text = market_context + message
    if mode == "live":
        prompt_text = market_context + f"[LIVE MODE - Speak in 1 or 2 short sentences] {message}"
    elif mode == "think":
        prompt_text = market_context + f"[DEEP ANALYSIS MODE] {message}"
    elif mode == "news":
        prompt_text = market_context + f"[NEWS & MACRO CHECK] Analyze EURUSD Fed/ECB and session risk for: {message}"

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
