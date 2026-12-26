import math
import sqlite3
from datetime import datetime

PIP = 0.0001
STOP_PIPS = 4
REWARD = 2
START, END = 11 * 60, 19 * 60  # 11:00 to 19:00 Tanzania time
DB_FILE = "saibot_fx.db"


def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS journal (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date TEXT,
            side TEXT,
            entry REAL,
            stop REAL,
            target REAL,
            lots REAL,
            result TEXT DEFAULT 'OPEN'
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            balance REAL DEFAULT 5000.0,
            risk_pct REAL DEFAULT 0.5,
            pipvalue REAL DEFAULT 10.0,
            minlot REAL DEFAULT 0.01,
            step REAL DEFAULT 0.01
        )
    """)
    c.execute("INSERT OR IGNORE INTO settings (id) VALUES (1)")
    conn.commit()
    conn.close()


def get_settings():
    init_db()
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM settings WHERE id = 1").fetchone()
    conn.close()
    return dict(row)


def update_settings(balance, risk_pct, pipvalue, minlot, step):
    init_db()
    conn = sqlite3.connect(DB_FILE)
    conn.execute(
        "UPDATE settings SET balance=?, risk_pct=?, pipvalue=?, minlot=?, step=? WHERE id=1",
        (balance, risk_pct, pipvalue, minlot, step),
    )
    conn.commit()
    conn.close()


def save_trade(side, entry, stop, target, lots):
    init_db()
    conn = sqlite3.connect(DB_FILE)
    date_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    conn.execute(
        "INSERT INTO journal (date, side, entry, stop, target, lots) VALUES (?, ?, ?, ?, ?, ?)",
        (date_str, side, round(entry, 5), round(stop, 5), round(target, 5), lots),
    )
    conn.commit()
    conn.close()


def get_journal():
    init_db()
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM journal ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def pips(a, b):
    return round((a - b) / PIP, 1)


def signal(side, zlow, zhigh, c, prev):
    o, h, l, cl = c
    po, pcl = prev
    body, rng = abs(cl - o), h - l
    tol = 0.2 * PIP

    if rng < 2 * PIP:
        return False

    if side == "buy":
        touched = l <= zhigh and cl > zhigh
        wick = min(o, cl) - l >= 2 * body and (h - cl) <= rng / 3
        engulf = cl > o and pcl < po and o <= (pcl + tol) and cl >= po
    else:
        touched = h >= zlow and cl < zlow
        wick = h - max(o, cl) >= 2 * body and (cl - l) <= rng / 3
        engulf = cl < o and pcl > po and o >= (pcl - tol) and cl <= po

    return touched and (wick or engulf)


def check(d):
    settings = get_settings()
    buy = d["side"] == "buy"
    entry = float(d["candle"][3])
    zlow, zhigh = float(d["zlow"]), float(d["zhigh"])

    stop = zlow - STOP_PIPS * PIP if buy else zhigh + STOP_PIPS * PIP
    risk = abs(pips(entry, stop))
    target = entry + (1 if buy else -1) * REWARD * risk * PIP
    room = pips(float(d["next"]), entry) if buy else pips(entry, float(d["next"]))

    balance = float(d.get("balance", settings["balance"]))
    risk_decimal = float(d.get("risk_pct", settings["risk_pct"])) / 100.0
    pipvalue = float(d.get("pipvalue", settings["pipvalue"]))
    step = float(d.get("step", settings["step"]))
    minlot = float(d.get("minlot", settings["minlot"]))

    money = balance * risk_decimal
    raw = money / (risk * pipvalue) if risk else 0
    lots = round(math.floor(raw / step + 1e-9) * step, 4)

    news = d.get("news", [])
    time_mins = int(d["time"])

    rules = {
        "Trend matches direction": d["trend"] == ("up" if buy else "down"),
        "Zone has 2+ strong turns": bool(d["zone_ok"]),
        "Signal candle closed": bool(d["closed"]),
        "Rejection or engulfing": signal(d["side"], zlow, zhigh, d["candle"], d["prev"]),
        "Room for 2R target": room >= REWARD * risk - 1e-6,
        "Trading hours (11:00-19:00 EAT)": START <= time_mins < END,
        "Clear of news (30m buffer)": all(abs(time_mins - n) > 30 for n in news),
        "Under 2 trades today": int(d["trades"]) < 2,
        "Under 2 losses today": int(d["losses"]) < 2,
        "Lot size within risk": lots >= minlot,
    }

    result = {
        "valid": all(rules.values()),
        "rules": rules,
        "entry": round(entry, 5),
        "stop": round(stop, 5),
        "target": round(target, 5),
        "pips": risk,
        "lots": lots,
        "breakeven": round(entry + (entry - stop), 5),
    }
    return result


if __name__ == "__main__":
    init_db()
    print("saibot-fx folder and database are ready!")
