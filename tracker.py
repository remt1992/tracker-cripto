"""
Tracker de inversiones (crypto)
- Baja cierres diarios (Kraken; respaldo CoinGecko)
- Calcula indicadores: SMA 20/50/200, RSI 14, MACD, Bollinger, volatilidad, drawdown
- Evalúa alertas (cruces del último cierre vs el anterior) y P&L de tus posiciones
- Genera docs/index.html (dashboard) y manda resumen/alertas por Telegram y/o correo

Uso:
  python tracker.py            # datos reales
  python tracker.py --demo     # datos simulados, no manda mensajes
"""
import html as _html
import json
import math
import os
import re
import smtplib
import sys
import time
from datetime import datetime, timezone
from email.mime.text import MIMEText
from pathlib import Path

import numpy as np
import pandas as pd
import requests
import yaml

import analisis

RAIZ = Path(__file__).parent
DEMO = "--demo" in sys.argv
# Modo en vivo: incluye la vela del día en curso (precio actual). Solo para corridas manuales.
INTRADIA = "--intradia" in sys.argv or os.getenv("INTRADIA", "").lower() == "true"


# ---------------------------------------------------------------- datos
def _hoy_utc():
    return pd.Timestamp(datetime.now(timezone.utc).date())


def bajar_kraken(par):
    r = requests.get("https://api.kraken.com/0/public/OHLC",
                     params={"pair": par, "interval": 1440}, timeout=30)
    r.raise_for_status()
    j = r.json()
    if j.get("error"):
        raise RuntimeError(f"Kraken {par}: {j['error']}")
    clave = next(k for k in j["result"] if k != "last")
    filas = j["result"][clave]
    df = pd.DataFrame(filas, columns=["t", "open", "high", "low", "close", "vwap", "volume", "count"])
    df["fecha"] = pd.to_datetime(df["t"].astype(int), unit="s").dt.normalize()
    df = df.set_index("fecha")[["open", "high", "low", "close", "volume"]].astype(float)
    return df


def bajar_coingecko(cid):
    headers = {}
    if os.getenv("COINGECKO_API_KEY"):
        headers["x-cg-demo-api-key"] = os.getenv("COINGECKO_API_KEY")
    r = requests.get(f"https://api.coingecko.com/api/v3/coins/{cid}/ohlc",
                     params={"vs_currency": "usd", "days": 365}, headers=headers, timeout=30)
    r.raise_for_status()
    df = pd.DataFrame(r.json(), columns=["t", "open", "high", "low", "close"])
    df["fecha"] = pd.to_datetime(df["t"], unit="ms").dt.normalize()
    # CoinGecko marca la vela con su hora de cierre: la movemos al día que cubre
    df["fecha"] = df["fecha"] - pd.Timedelta(days=1)
    df = df.groupby("fecha").last()[["open", "high", "low", "close"]].astype(float)
    df["volume"] = np.nan
    return df


def bajar_demo(simbolo):
    semilla = sum(map(ord, simbolo))
    rng = np.random.default_rng(semilla)
    base = {"BTC": 60000, "SOL": 120, "RENDER": 6}.get(simbolo, 100)
    n = 720
    fechas = pd.date_range(end=_hoy_utc() - pd.Timedelta(days=1), periods=n, freq="D")
    ret = rng.normal(0.0015, 0.035, n)
    close = base * np.exp(np.cumsum(ret))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) * (1 + rng.uniform(0, 0.03, n))
    low = np.minimum(open_, close) * (1 - rng.uniform(0, 0.03, n))
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close,
                         "volume": rng.uniform(1e6, 5e6, n)}, index=fechas)


def bajar(activo):
    if DEMO:
        return bajar_demo(activo["simbolo"]), "demo"
    errores = []
    for fuente, fn, arg in (("Kraken", bajar_kraken, activo.get("kraken")),
                            ("CoinGecko", bajar_coingecko, activo.get("coingecko"))):
        if not arg:
            continue
        for intento in range(3):
            try:
                df = fn(arg)
                if not INTRADIA:
                    df = df[df.index < _hoy_utc()]      # solo velas cerradas
                df = df[~df.index.duplicated(keep="last")].sort_index()
                if len(df) < 30:
                    raise RuntimeError("muy pocos datos")
                return df, fuente
            except Exception as e:  # noqa: BLE001
                errores.append(f"{fuente}: {e}")
                time.sleep(3 * (intento + 1))
    raise RuntimeError(f"No pude bajar {activo['simbolo']}: {errores}")


# ---------------------------------------------------------------- indicadores
def indicadores(df):
    c = df["close"]
    df["sma20"] = c.rolling(20).mean()
    df["sma50"] = c.rolling(50).mean()
    df["sma200"] = c.rolling(200).mean()
    # RSI de Wilder
    delta = c.diff()
    gan = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    per = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    rs = gan / per
    df["rsi"] = 100 - 100 / (1 + rs)
    # MACD 12/26/9
    df["macd"] = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    df["macd_senal"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["macd_hist"] = df["macd"] - df["macd_senal"]
    # Bollinger 20, 2σ
    std = c.rolling(20).std()
    df["bb_sup"] = df["sma20"] + 2 * std
    df["bb_inf"] = df["sma20"] - 2 * std
    # Volatilidad anualizada 30d (crypto: 365 días) y drawdown
    df["vol30"] = np.log(c).diff().rolling(30).std() * math.sqrt(365) * 100
    df["drawdown"] = (c / c.cummax() - 1) * 100
    return df


def rendimiento(df, dias=None, ytd=False):
    c = df["close"]
    ultimo = c.index[-1]
    if ytd:
        previos = c[c.index < pd.Timestamp(ultimo.year, 1, 1)]
        ref = previos.iloc[-1] if len(previos) else None
    else:
        previos = c[c.index <= ultimo - pd.Timedelta(days=dias)]
        ref = previos.iloc[-1] if len(previos) else None
    return None if ref is None else (c.iloc[-1] / ref - 1) * 100


def senal(u):
    puntos, notas = 0, []
    if pd.notna(u.sma50):
        puntos += 1 if u.close > u.sma50 else 0
    if pd.notna(u.sma200):
        puntos += 1 if u.close > u.sma200 else 0
        if pd.notna(u.sma50):
            puntos += 1 if u.sma50 > u.sma200 else 0
    puntos += 1 if u.macd > u.macd_senal else 0
    if u.rsi >= 70:
        notas.append("sobrecompra")
    elif u.rsi <= 30:
        notas.append("sobreventa")
    estado = "Alcista" if puntos >= 3 else "Bajista" if puntos <= 1 else "Neutral"
    return estado, puntos, notas


# ---------------------------------------------------------------- posiciones
def cargar_posiciones():
    """Secret POSICIONES (JSON) o archivo local posiciones.json (no se sube a GitHub).
    Formato: {"BTC": [{"entrada": 58000, "invertido_usd": 1000}], "SOL": [{"entrada": 140, "cantidad": 5}]}
    Cada activo acepta varias compras. Campos opcionales: stop_loss, take_profit, fecha.
    """
    crudo = os.getenv("POSICIONES")
    if not crudo:
        p = RAIZ / ("posiciones.ejemplo.json" if DEMO else "posiciones.json")
        crudo = p.read_text() if p.exists() else "{}"
    datos = json.loads(crudo)
    salida = {}
    for sim, compras in datos.items():
        compras = compras if isinstance(compras, list) else [compras]
        lotes = []
        for x in compras:
            entrada = float(x["entrada"])
            cantidad = float(x["cantidad"]) if "cantidad" in x else float(x["invertido_usd"]) / entrada
            lotes.append({**x, "entrada": entrada, "cantidad": cantidad})
        salida[sim.upper()] = lotes
    return salida


def resumen_posicion(lotes, precio, precio_prev):
    cant = sum(l["cantidad"] for l in lotes)
    costo = sum(l["cantidad"] * l["entrada"] for l in lotes)
    valor = cant * precio
    valor_prev = cant * precio_prev
    return {
        "cantidad": cant, "costo": costo, "entrada_prom": costo / cant if cant else 0,
        "valor": valor, "pnl": valor - costo, "pnl_pct": (valor / costo - 1) * 100 if costo else 0,
        "pnl_pct_prev": (valor_prev / costo - 1) * 100 if costo else 0,
        "stop_loss": next((l["stop_loss"] for l in lotes if "stop_loss" in l), None),
        "take_profit": next((l["take_profit"] for l in lotes if "take_profit" in l), None),
    }


# ---------------------------------------------------------------- alertas
def cruce(a_prev, b_prev, a, b):
    """+1 si a cruzó hacia arriba de b, -1 si hacia abajo, 0 si no."""
    if any(pd.isna(v) for v in (a_prev, b_prev, a, b)):
        return 0
    if a_prev <= b_prev and a > b:
        return 1
    if a_prev >= b_prev and a < b:
        return -1
    return 0


def evaluar_alertas(sim, df, cfg, pos):
    p, u = df.iloc[-2], df.iloc[-1]
    al = []
    # RSI
    if cruce(p.rsi, cfg["rsi_sobrecompra"], u.rsi, cfg["rsi_sobrecompra"]) == 1:
        al.append(f"🔥 {sim}: RSI entró en sobrecompra ({u.rsi:.0f})")
    if cruce(p.rsi, cfg["rsi_sobreventa"], u.rsi, cfg["rsi_sobreventa"]) == -1:
        al.append(f"🧊 {sim}: RSI entró en sobreventa ({u.rsi:.0f})")
    # Movimiento diario
    mov = (u.close / p.close - 1) * 100
    if abs(mov) >= cfg["movimiento_diario_pct"]:
        al.append(f"{'🚀' if mov > 0 else '📉'} {sim}: movimiento de {mov:+.1f}% en el día")
    # Medias
    if cfg.get("cruces_medias", True):
        for col, nom in (("sma50", "SMA50"), ("sma200", "SMA200")):
            x = cruce(p.close, p[col], u.close, u[col])
            if x:
                al.append(f"{'⬆️' if x > 0 else '⬇️'} {sim}: el precio cruzó {'arriba' if x > 0 else 'abajo'} de la {nom}")
        x = cruce(p.sma50, p.sma200, u.sma50, u.sma200)
        if x:
            al.append(f"{'✨ Golden cross' if x > 0 else '☠️ Death cross'} en {sim} (SMA50 vs SMA200)")
    if cfg.get("cruce_macd"):
        x = cruce(p.macd, p.macd_senal, u.macd, u.macd_senal)
        if x:
            al.append(f"{'🟢' if x > 0 else '🔴'} {sim}: MACD cruzó {'al alza' if x > 0 else 'a la baja'}")
    # Posición
    if pos:
        for nivel in cfg.get("pnl_umbrales_pct", []):
            x = cruce(pos["pnl_pct_prev"], nivel, pos["pnl_pct"], nivel)
            if (nivel > 0 and x == 1) or (nivel < 0 and x == -1):
                al.append(f"💰 {sim}: tu P&L cruzó {nivel:+d}% (va {pos['pnl_pct']:+.1f}%)")
        if pos["stop_loss"] and cruce(p.close, pos["stop_loss"], u.close, pos["stop_loss"]) == -1:
            al.append(f"🛑 {sim}: cerró debajo de tu stop loss ({fmt_precio(pos['stop_loss'])})")
        if pos["take_profit"] and cruce(p.close, pos["take_profit"], u.close, pos["take_profit"]) == 1:
            al.append(f"🎯 {sim}: cerró arriba de tu take profit ({fmt_precio(pos['take_profit'])})")
    return al


def alertas_publicas(alertas):
    return [a for a in alertas if not a.startswith(("💰", "🛑", "🎯"))]


# ---------------------------------------------------------------- formato
def fmt_precio(x):
    if x is None or pd.isna(x):
        return "—"
    signo = "-" if x < 0 else ""
    x = abs(x)
    return f"{signo}${x:,.2f}" if x >= 1 or x == 0 else f"{signo}${x:,.4f}"


def fmt_pct(x):
    return "—" if x is None or pd.isna(x) else f"{x:+.1f}%"


def armar_mensaje(fecha, filas, alertas, posiciones, an=None, mtf=None):
    titulo = (f"⏱️ Precio actual ({datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')} UTC, vela en curso)"
              if INTRADIA else f"📊 Cierre {fecha}")
    lineas = [f"<b>{titulo}</b>"]
    total_costo = total_valor = 0
    for f in filas:
        lineas.append(f"\n<b>{f['simbolo']}</b> {fmt_precio(f['precio'])} ({fmt_pct(f['r1d'])} día, "
                      f"{fmt_pct(f['r30d'])} mes) · RSI {f['rsi']:.0f}")
        if mtf and f["simbolo"] in mtf:
            e = {k: mtf[f["simbolo"]][k]["estado"] for k in ("diario", "semanal", "mensual", "largo")}
            ic = {"Alcista": "🟢", "Neutral": "🟡", "Bajista": "🔴"}
            lineas.append(f"   D {ic[e['diario']]} · S {ic[e['semanal']]} · M {ic[e['mensual']]} · LP {ic[e['largo']]}")
        if an and an["activos"].get(f["simbolo"], {}).get("resumen"):
            lineas.append(f"   <i>{_html.escape(an['activos'][f['simbolo']]['resumen'])}</i>")
        pos = posiciones.get(f["simbolo"])
        if pos:
            total_costo += pos["costo"]
            total_valor += pos["valor"]
            lineas.append(f"   Tu posición: {fmt_precio(pos['valor'])} · P&L {fmt_precio(pos['pnl'])} "
                          f"({fmt_pct(pos['pnl_pct'])}) · entrada prom. {fmt_precio(pos['entrada_prom'])}")
    if total_costo:
        lineas.append(f"\n<b>Portafolio:</b> {fmt_precio(total_valor)} · P&L "
                      f"{fmt_precio(total_valor - total_costo)} ({fmt_pct((total_valor / total_costo - 1) * 100)})")
    if an and an.get("mercado"):
        lineas.append(f"\n<b>🧠 Lectura general</b>\n{_html.escape(an['mercado'])}")
    if alertas:
        lineas.append("\n<b>⚠️ Alertas</b>")
        lineas += alertas
    return "\n".join(lineas)


# ---------------------------------------------------------------- envíos
def enviar_telegram(texto):
    token, chat = os.getenv("TELEGRAM_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        return False
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": texto, "parse_mode": "HTML",
                            "disable_web_page_preview": True}, timeout=30)
    r.raise_for_status()
    return True


def enviar_correo(asunto, texto):
    usuario, clave, destino = os.getenv("GMAIL_USUARIO"), os.getenv("GMAIL_APP_PASSWORD"), os.getenv("CORREO_DESTINO")
    if not (usuario and clave):
        return False
    html = texto.replace("\n", "<br>")
    msg = MIMEText(f"<div style='font-family:Arial,sans-serif;font-size:14px'>{html}</div>", "html", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = asunto, usuario, destino or usuario
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(usuario, clave)
        s.send_message(msg)
    return True


# ---------------------------------------------------------------- dashboard
def a_serie(s):
    return [None if pd.isna(v) else round(float(v), 8) for v in s]


def generar_dashboard(series, filas, posiciones, mostrar_pos, fecha, an=None, mtf=None, url=None):
    datos = {
        "fecha": fecha,
        "generado": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "intradia": INTRADIA,
        "filas": filas,
        "posiciones": posiciones if mostrar_pos else {},
        "analisis": an, "mtf": mtf,
        "series": {
            sim: {"fechas": [d.strftime("%Y-%m-%d") for d in df.index],
                  **{k: a_serie(df[k]) for k in ("open", "high", "low", "close", "sma20", "sma50", "sma200",
                                                  "bb_sup", "bb_inf", "rsi", "macd", "macd_senal", "macd_hist")}}
            for sim, df in series.items()
        },
    }
    plantilla = (RAIZ / "plantilla.html").read_text(encoding="utf-8")
    html = plantilla.replace("/*__DATOS__*/null", json.dumps(datos, ensure_ascii=False))
    (RAIZ / "docs").mkdir(exist_ok=True)
    (RAIZ / "docs" / "index.html").write_text(html, encoding="utf-8")
    (RAIZ / "index.html").write_text(html, encoding="utf-8")   # GitHub Pages desde la raíz


def ya_publicado(fecha):
    """True si el dashboard publicado ya tiene este cierre (y no es una lectura en vivo)."""
    p = RAIZ / "docs" / "index.html"
    if not p.exists():
        return False
    m = re.search(r'const D = \{"fecha": "([0-9-]+)", "generado": "[^"]*", "intradia": (true|false)', p.read_text(encoding="utf-8"))
    return bool(m and m.group(1) == fecha and m.group(2) == "false")


# ---------------------------------------------------------------- main
def main():
    cfg = yaml.safe_load((RAIZ / "config.yaml").read_text(encoding="utf-8"))
    cfg_al = cfg.get("alertas", {})
    posiciones_raw = cargar_posiciones()
    series, filas, alertas, posiciones, mtf = {}, [], [], {}, {}
    fallas = []

    for activo in cfg["activos"]:
        sim = activo["simbolo"].upper()
        try:
            df, fuente = bajar(activo)
        except Exception as e:  # noqa: BLE001
            fallas.append(str(e))
            print("ERROR", e)
            continue
        df = indicadores(df)
        series[sim] = df
        mtf[sim] = analisis.metricas(df)
        u, p = df.iloc[-1], df.iloc[-2]
        estado, puntos, notas = senal(u)
        pos = None
        if sim in posiciones_raw:
            pos = resumen_posicion(posiciones_raw[sim], u.close, p.close)
            posiciones[sim] = {k: (round(v, 8) if isinstance(v, float) else v) for k, v in pos.items()}
        filas.append({
            "simbolo": sim, "nombre": activo.get("nombre", sim), "fuente": fuente,
            "fecha": df.index[-1].strftime("%Y-%m-%d"), "precio": float(u.close),
            "r1d": rendimiento(df, 1), "r7d": rendimiento(df, 7), "r30d": rendimiento(df, 30),
            "r90d": rendimiento(df, 90), "rytd": rendimiento(df, ytd=True), "r365d": rendimiento(df, 365),
            "rsi": float(u.rsi), "vs_sma50": (u.close / u.sma50 - 1) * 100 if pd.notna(u.sma50) else None,
            "vs_sma200": (u.close / u.sma200 - 1) * 100 if pd.notna(u.sma200) else None,
            "vol30": float(u.vol30) if pd.notna(u.vol30) else None, "drawdown": float(u.drawdown),
            "estado": estado, "puntos": puntos, "notas": notas,
        })
        if not INTRADIA:   # las alertas se evalúan solo con cierres
            alertas += evaluar_alertas(sim, df, cfg_al, pos)

    if not filas:
        raise SystemExit("No se pudo bajar ningún activo: " + "; ".join(fallas))
    if fallas:
        alertas.append("❗ Fallas al bajar datos: " + "; ".join(fallas))

    fecha = max(f["fecha"] for f in filas)
    forzar = os.getenv("FORZAR", "").lower() == "true"
    if os.getenv("GITHUB_ACTIONS") and not INTRADIA and not forzar and ya_publicado(fecha):
        print(f"El cierre {fecha} ya se procesó en una corrida anterior; nada que hacer.")
        return
    cfg_an = dict(cfg.get("analisis", {}))
    if DEMO:
        cfg_an["usar_claude"] = cfg_an.get("usar_claude", True) and bool(os.getenv("ANTHROPIC_API_KEY"))
    an = analisis.generar(mtf, cfg_an)
    generar_dashboard(series, filas, posiciones, cfg.get("dashboard", {}).get("mostrar_posiciones", False), fecha, an, mtf)
    texto = armar_mensaje(fecha, filas, alertas, posiciones, an, mtf)
    url = cfg.get("dashboard", {}).get("url")
    if url:
        texto += f"\n\n<a href=\"{url}\">Ver dashboard y análisis completo</a>"
    if os.getenv("GITHUB_ACTIONS"):
        # Los logs de un repo público son visibles para cualquiera: nunca imprimir montos ni P&L
        print(armar_mensaje(fecha, filas, alertas_publicas(alertas), {}, an, mtf))
        print("Posiciones cargadas:", ", ".join(f"{k} ({len(v)} compras)" for k, v in posiciones_raw.items()) or "ninguna")
    else:
        print(texto)

    if DEMO:
        print("\n[demo] No se mandan mensajes.")
        return
    if alertas or cfg_al.get("resumen_diario", True):
        asunto = f"{'⚠️ ' if alertas else ''}Tracker cripto · {'precio actual' if INTRADIA else 'cierre ' + fecha}"
        enviado = False
        for fn, args in ((enviar_telegram, (texto,)), (enviar_correo, (asunto, texto))):
            try:
                enviado |= fn(*args)
            except Exception as e:  # noqa: BLE001
                print(f"Error enviando con {fn.__name__}: {e}")
        if not enviado:
            print("Aviso: no hay Telegram ni correo configurados; solo se actualizó el dashboard.")


if __name__ == "__main__":
    main()
