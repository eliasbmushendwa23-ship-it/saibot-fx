import os, math, sqlite3
from datetime import datetime

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None

REWARD, START, END, DB_FILE = 2, 11 * 60, 19 * 60, "saibot_fx.db"
PAIR_SPECS = {
    "EURUSD": {"pip": 0.0001, "stop_pips": 4.0, "digits": 5, "pipvalue": 10.0},
    "GBPUSD": {"pip": 0.0001, "stop_pips": 5.0, "digits": 5, "pipvalue": 10.0},
    "USDJPY": {"pip": 0.01, "stop_pips": 5.0, "digits": 3, "pipvalue": 6.8},
    "XAUUSD": {"pip": 0.10, "stop_pips": 15.0, "digits": 2, "pipvalue": 10.0},
    "NAS100": {"pip": 1.0, "stop_pips": 15.0, "digits": 2, "pipvalue": 1.0},
}

def _pg():
    u = os.environ.get("DATABASE_URL", "").strip()
    return ("postgresql://" + u[11:] if u.startswith("postgres://") else u) if (u and psycopg) else None

def init_db():
    pg = _pg()
    if pg:
        with psycopg.connect(pg) as conn:
            with conn.cursor() as c:
                c.execute("CREATE TABLE IF NOT EXISTS journal (id SERIAL PRIMARY KEY, date TEXT, pair TEXT DEFAULT 'EURUSD', side TEXT, entry DOUBLE PRECISION, stop DOUBLE PRECISION, target DOUBLE PRECISION, lots DOUBLE PRECISION, result TEXT DEFAULT 'OPEN')")
                c.execute("ALTER TABLE journal ADD COLUMN IF NOT EXISTS pair TEXT DEFAULT 'EURUSD'")
                c.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), balance DOUBLE PRECISION DEFAULT 5000.0, risk_pct DOUBLE PRECISION DEFAULT 0.5, pipvalue DOUBLE PRECISION DEFAULT 10.0, minlot DOUBLE PRECISION DEFAULT 0.01, step DOUBLE PRECISION DEFAULT 0.01)")
                c.execute("INSERT INTO settings (id) VALUES (1) ON CONFLICT (id) DO NOTHING")
            conn.commit()
        return
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("CREATE TABLE IF NOT EXISTS journal (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, pair TEXT DEFAULT 'EURUSD', side TEXT, entry REAL, stop REAL, target REAL, lots REAL, result TEXT DEFAULT 'OPEN')")
    if "pair" not in [r[1] for r in c.execute("PRAGMA table_info(journal)").fetchall()]:
        c.execute("ALTER TABLE journal ADD COLUMN pair TEXT DEFAULT 'EURUSD'")
    c.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), balance REAL DEFAULT 5000.0, risk_pct REAL DEFAULT 0.5, pipvalue REAL DEFAULT 10.0, minlot REAL DEFAULT 0.01, step REAL DEFAULT 0.01)")
    c.execute("INSERT OR IGNORE INTO settings (id) VALUES (1)")
    conn.commit()
    conn.close()

def get_settings():
    init_db()
    pg = _pg()
    if pg:
        with psycopg.connect(pg, row_factory=dict_row) as conn:
            return dict(conn.execute("SELECT * FROM settings WHERE id = 1").fetchone())
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM settings WHERE id = 1").fetchone()
    conn.close()
    return dict(row)

def update_settings(balance, risk_pct, pipvalue, minlot, step):
    init_db()
    pg = _pg()
    if pg:
        with psycopg.connect(pg) as conn:
            conn.execute("UPDATE settings SET balance=%s, risk_pct=%s, pipvalue=%s, minlot=%s, step=%s WHERE id=1", (balance, risk_pct, pipvalue, minlot, step))
            conn.commit()
        return
    conn = sqlite3.connect(DB_FILE)
    conn.execute("UPDATE settings SET balance=?, risk_pct=?, pipvalue=?, minlot=?, step=? WHERE id=1", (balance, risk_pct, pipvalue, minlot, step))
    conn.commit()
    conn.close()

def save_trade(side, entry, stop, target, lots, pair="EURUSD"):
    init_db()
    digits = PAIR_SPECS.get(pair, PAIR_SPECS["EURUSD"])["digits"]
    dt = datetime.now().strftime("%Y-%m-%d %H:%M")
    pg = _pg()
    if pg:
        with psycopg.connect(pg) as conn:
            conn.execute("INSERT INTO journal (date, pair, side, entry, stop, target, lots) VALUES (%s,%s,%s,%s,%s,%s,%s)", (dt, pair, side, round(entry, digits), round(stop, digits), round(target, digits), lots))
            conn.commit()
        return
    conn = sqlite3.connect(DB_FILE)
    conn.execute("INSERT INTO journal (date, pair, side, entry, stop, target, lots) VALUES (?,?,?,?,?,?,?)", (dt, pair, side, round(entry, digits), round(stop, digits), round(target, digits), lots))
    conn.commit()
    conn.close()

def get_journal():
    init_db()
    pg = _pg()
    if pg:
        with psycopg.connect(pg, row_factory=dict_row) as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM journal ORDER BY id DESC").fetchall()]
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM journal ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]

def pips(a, b, pip_size=0.0001):
    return round((a - b) / pip_size, 1)

def signal(side, zlow, zhigh, c, prev, pip_size=0.0001):
    o, h, l, cl = c
    po, pcl = prev
    body, rng = abs(cl - o), h - l
    tol = 0.2 * pip_size
    if rng < 2 * pip_size:
        return False
    if side == "buy":
        return (l <= zhigh and cl > zhigh) and ((min(o, cl) - l >= 2 * body and (h - cl) <= rng / 3) or (cl > o and pcl < po and o <= (pcl + tol) and cl >= po))
    return (h >= zlow and cl < zlow) and ((h - max(o, cl) >= 2 * body and (cl - l) <= rng / 3) or (cl < o and pcl > po and o >= (pcl - tol) and cl <= po))

def check(d):
    settings = get_settings()
    pair = str(d.get("pair", "EURUSD")).upper()
    spec = PAIR_SPECS.get(pair, PAIR_SPECS["EURUSD"])
    pip_size, stop_pips, digits = spec["pip"], spec["stop_pips"], spec["digits"]
    buy = d["side"] == "buy"
    entry, zlow, zhigh = float(d["candle"][3]), float(d["zlow"]), float(d["zhigh"])
    stop = zlow - stop_pips * pip_size if buy else zhigh + stop_pips * pip_size
    risk = abs(pips(entry, stop, pip_size))
    target = entry + (1 if buy else -1) * REWARD * risk * pip_size
    room = pips(float(d["next"]), entry, pip_size) if buy else pips(entry, float(d["next"]), pip_size)
    balance = float(d.get("balance", settings["balance"]))
    risk_decimal = float(d.get("risk_pct", settings["risk_pct"])) / 100.0
    pipvalue = float(d.get("pipvalue", spec["pipvalue"] if pair != "EURUSD" else settings["pipvalue"]))
    step, minlot = float(d.get("step", settings["step"])), float(d.get("minlot", settings["minlot"]))
    raw = (balance * risk_decimal) / (risk * pipvalue) if risk else 0
    lots = round(math.floor(raw / step + 1e-9) * step, 4)
    news, time_mins = d.get("news", []), int(d["time"])
    rules = {
        "Trend matches direction": d["trend"] == ("up" if buy else "down"),
        "Zone has 2+ strong turns": bool(d["zone_ok"]),
        "Signal candle closed": bool(d["closed"]),
        "Rejection or engulfing": signal(d["side"], zlow, zhigh, d["candle"], d["prev"], pip_size),
        "Room for 2R target": room >= REWARD * risk - 1e-6,
        "Trading hours (11:00-19:00 EAT)": START <= time_mins < END,
        "Clear of news (30m buffer)": all(abs(time_mins - n) > 30 for n in news),
        "Under 2 trades today": int(d["trades"]) < 2,
        "Under 2 losses today": int(d["losses"]) < 2,
        "Lot size within risk": lots >= minlot,
    }
    return {"valid": all(rules.values()), "rules": rules, "pair": pair, "entry": round(entry, digits), "stop": round(stop, digits), "target": round(target, digits), "pips": risk, "lots": lots, "breakeven": round(entry + (entry - stop), digits)}
