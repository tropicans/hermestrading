# -*- coding: utf-8 -*-
import os, io, sqlite3, datetime, ccxt
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.ticker as mticker
import pandas as pd

DB_PATH = "/app/data/trading.db"
DEFAULT_SYMBOL = os.getenv("TRADING_SYMBOL", "BTC/IDR").upper()
EXCHANGE_ID = os.getenv("EXCHANGE_ID", "indodax").lower()
WIB_TZ = datetime.timezone(datetime.timedelta(hours=7))

def _fetch_live_ohlc_15m(pair: str, limit: int = 100) -> pd.DataFrame:
    is_idr = "IDR" in pair
    try:
        ex_class = getattr(ccxt, EXCHANGE_ID, ccxt.indodax)
        ex = ex_class({'enableRateLimit': True})
        if ex.has.get('fetchOHLCV'):
            ohlcv = ex.fetch_ohlcv(pair, timeframe='15m', limit=limit)
            if ohlcv and len(ohlcv) >= 5:
                times = [datetime.datetime.fromtimestamp(row[0] / 1000.0, tz=WIB_TZ) for row in ohlcv]
                prices = [float(row[4]) for row in ohlcv]
                return pd.DataFrame({'created_at': times, 'fill_price': prices})
        ticker = ex.fetch_ticker(pair)
        base_price = float(ticker.get('last') or ticker.get('close') or (1000000.0 if is_idr else 100.0))
    except Exception:
        base_price = 1000000.0 if is_idr else 100.0

    now = datetime.datetime.now(WIB_TZ)
    times = [now - datetime.timedelta(minutes=i * 15) for i in reversed(range(12))]
    prices = [base_price for _ in range(12)]
    return pd.DataFrame({'created_at': times, 'fill_price': prices})

def _fetch_open_entries(pair: str):
    if not os.path.exists(DB_PATH):
        return []
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()
        cur.execute("SELECT fill_price, created_at FROM orders WHERE UPPER(pair) = ? AND status = 'OPEN' ORDER BY id ASC", (pair,))
        rows = cur.fetchall()
        entries = []
        for price, ts_str in rows:
            dt = pd.to_datetime(ts_str)
            if dt.tzinfo is None:
                dt = dt.tz_localize('UTC').tz_convert(WIB_TZ)
            else:
                dt = dt.tz_convert(WIB_TZ)
            entries.append((dt, float(price)))
        return entries
    except Exception:
        return []
    finally:
        conn.close()

def generate_paxg_chart(limit: int = 50, pair: str = None) -> io.BytesIO:
    target_pair = (pair or DEFAULT_SYMBOL).upper()
    is_idr = "IDR" in target_pair

    # Ambil 100 candle 15m agar perhitungan EMA 50 akurat, lalu tampilkan 50 candle terakhir
    df = _fetch_live_ohlc_15m(target_pair, limit=max(100, limit + 50))
    df['ema_fast'] = df['fill_price'].ewm(span=20, adjust=False).mean()
    df['ema_slow'] = df['fill_price'].ewm(span=50, adjust=False).mean()
    df = df.tail(limit).reset_index(drop=True)

    plt.style.use('dark_background')
    fig, ax = plt.subplots(figsize=(9.5, 5.0), dpi=150)
    fig.patch.set_facecolor('#131722')
    ax.set_facecolor('#131722')

    ax.plot(df['created_at'], df['fill_price'], label=f'{target_pair} Market (15m)', color='#d1d4dc', linewidth=1.6)
    ax.plot(df['created_at'], df['ema_fast'], label='EMA 20 (15m)', color='#2962ff', linewidth=1.5, linestyle='--')
    ax.plot(df['created_at'], df['ema_slow'], label='EMA 50 (15m)', color='#ff9800', linewidth=1.5, linestyle=':')

    last_price = float(df['fill_price'].iloc[-1])

    # Tandai posisi BUY aktif dalam radius ±8% agar sumbu-Y tidak tertarik tiket Hold Vault
    open_entries = _fetch_open_entries(target_pair)
    vault_count = 0
    if open_entries:
        min_t = df['created_at'].iloc[0]
        active_idx = 0
        for ent_t, ent_p in open_entries:
            if abs(ent_p - last_price) / last_price <= 0.08:
                active_idx += 1
                plot_t = max(ent_t, min_t)
                ax.axhline(ent_p, color='#00bcd4', linestyle='-.', linewidth=0.9, alpha=0.7)
                ax.scatter([plot_t], [ent_p], color='#00bcd4', marker='^', s=65, zorder=6,
                           label='Active Grid Entry' if active_idx == 1 else None)
            else:
                vault_count += 1

    # Fokuskan skala sumbu-Y pada rentang harga & EMA 50 candle terakhir (+15% margin ruang anotasi)
    y_series = list(df['fill_price']) + list(df['ema_fast']) + list(df['ema_slow'])
    y_min, y_max = min(y_series), max(y_series)
    y_span = max(y_max - y_min, last_price * 0.005)
    ax.set_ylim(y_min - y_span * 0.12, y_max + y_span * 0.22)
    last_time = df['created_at'].iloc[-1]
    price_label = f"Rp {last_price:,.0f}" if is_idr else f"${last_price:,.2f}"

    ax.scatter([last_time], [last_price], color='#00e676', s=70, zorder=5)
    ax.annotate(price_label, (last_time, last_price), textcoords="offset points", xytext=(-10, 10), ha='right',
                color='#00e676', fontweight='bold', fontsize=9,
                bbox=dict(boxstyle="round,pad=0.25", fc="#1e222d", ec="#00e676", lw=1))

    ax.xaxis.set_major_formatter(mdates.DateFormatter('%H:%M', tz=WIB_TZ))
    ax.yaxis.set_major_formatter(mticker.StrMethodFormatter('{x:,.0f}' if is_idr else '{x:,.2f}'))
    ax.grid(True, linestyle=':', alpha=0.3, color='#434651')

    quote_curr = target_pair.split("/")[-1] if "/" in target_pair else ("IDR" if is_idr else "USD")
    vault_tag = f" | Hold Vault: {vault_count}" if vault_count > 0 else ""
    ax.set_title(f"HERMES v3.1 - {target_pair} SPOT ({EXCHANGE_ID.upper()} - 15m GRID | WIB{vault_tag})", fontsize=11, color='#e0e3eb', fontweight='bold', pad=12)
    ax.set_ylabel(f"Price ({quote_curr})", fontsize=9, color='#787b86')
    ax.legend(loc='upper left', frameon=True, facecolor='#1e222d', edgecolor='#434651', fontsize=8)

    plt.tight_layout()
    buf = io.BytesIO()
    plt.savefig(buf, format='png', facecolor=fig.get_facecolor(), edgecolor='none')
    buf.seek(0)
    plt.close(fig)
    return buf
