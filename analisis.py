"""
Análisis multi-timeframe: diario, semanal, mensual y largo plazo.
1) Calcula métricas por marco de tiempo (velas reagrupadas).
2) Pide a Claude (API de Anthropic) un análisis escrito con esos números.
3) Si no hay API key o falla, arma un análisis con reglas fijas.
Las posiciones del usuario NO se mandan a Claude ni se publican.
"""
import json
import math
import os
import re

import numpy as np
import pandas as pd
import requests

MARCOS = [
    ("diario", "Diario", "días a 2 semanas"),
    ("semanal", "Semanal", "semanas a 2–3 meses"),
    ("mensual", "Mensual", "varios meses"),
    ("largo", "Largo plazo", "más de 6 meses"),
]


# ---------------------------------------------------------------- métricas
def _velas(df, regla):
    return df.resample(regla).agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()


def _rsi(c, n=14):
    d = c.diff()
    g = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    p = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + g / p)


def _macd(c):
    if len(c) < 35:
        return None, None
    m = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
    return m, m.ewm(span=9, adjust=False).mean()


def _num(x, dec=2):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), dec)


def _pct(a, b):
    return None if a is None or b is None or pd.isna(a) or pd.isna(b) or b == 0 else (a / b - 1) * 100


def _bloque(c, rapida, lenta, n_rapida, n_lenta, unidad, ret_n, ret_label):
    """Métricas de un marco de tiempo a partir de la serie de cierres c."""
    precio = c.iloc[-1]
    sf = c.rolling(n_rapida).mean().iloc[-1] if len(c) >= n_rapida else np.nan
    ss = c.rolling(n_lenta).mean().iloc[-1] if len(c) >= n_lenta else np.nan
    rsi = _rsi(c)
    m, s = _macd(c)
    puntos, total, lectura = 0, 0, []
    for cond, txt in ((precio > sf if pd.notna(sf) else None, f"precio {'>' if precio > sf else '<'} {rapida}" if pd.notna(sf) else None),
                      (precio > ss if pd.notna(ss) else None, f"precio {'>' if precio > ss else '<'} {lenta}" if pd.notna(ss) else None),
                      (sf > ss if pd.notna(sf) and pd.notna(ss) else None, f"{rapida} {'>' if sf > ss else '<'} {lenta}" if pd.notna(sf) and pd.notna(ss) else None)):
        if cond is not None:
            total += 1
            puntos += int(bool(cond))
            lectura.append(txt)
    macd_v = macd_s = None
    if m is not None:
        macd_v, macd_s = m.iloc[-1], s.iloc[-1]
        total += 1
        puntos += int(macd_v > macd_s)
        lectura.append(f"MACD {'sobre' if macd_v > macd_s else 'bajo'} su señal")
    else:
        mom = _pct(precio, c.iloc[-4]) if len(c) >= 4 else None
        if mom is not None:
            total += 1
            puntos += int(mom > 0)
            lectura.append(f"momentum 3 {unidad} {mom:+.1f}%")
    rsi_v = rsi.iloc[-1] if len(rsi.dropna()) else np.nan
    rsi_prev = rsi.iloc[-2] if len(rsi.dropna()) > 1 else np.nan
    ratio = puntos / total if total else 0.5
    estado = "Alcista" if ratio >= 0.75 else "Bajista" if ratio <= 0.25 else "Neutral"
    return {
        "estado": estado, "puntos": puntos, "total": total, "lectura": lectura,
        "precio": _num(precio, 6),
        f"{rapida}": _num(sf, 6), f"{lenta}": _num(ss, 6),
        "vs_rapida_pct": _num(_pct(precio, sf), 1), "vs_lenta_pct": _num(_pct(precio, ss), 1),
        "rsi": _num(rsi_v, 1), "rsi_anterior": _num(rsi_prev, 1),
        "macd": _num(macd_v, 6), "macd_senal": _num(macd_s, 6),
        "macd_histograma_creciente": (None if m is None else bool((m - s).iloc[-1] > (m - s).iloc[-2])),
        ret_label: _num(_pct(precio, c.iloc[-1 - ret_n]) if len(c) > ret_n else None, 1),
        "velas_analizadas": int(len(c)), "medias": [rapida, lenta],
    }


def metricas(df):
    """df: velas diarias cerradas con columnas open/high/low/close."""
    c = df["close"]
    precio = c.iloc[-1]
    hoy = df.index[-1]

    # Diario: SMA20/50, RSI14, MACD, Bollinger %B
    d = _bloque(c, "SMA20", "SMA50", 20, 50, "días", 7, "ret_7d_pct")
    sma20, std20 = c.rolling(20).mean().iloc[-1], c.rolling(20).std().iloc[-1]
    d["bollinger_pctB"] = _num((precio - (sma20 - 2 * std20)) / (4 * std20) if std20 else None, 2)
    d["ret_1d_pct"] = _num(_pct(precio, c.iloc[-2]), 1)

    # Semanal: velas semanales (lunes–domingo), SMA10/20 semanas
    w = _velas(df, "W-SUN")
    s = _bloque(w["close"], "SMA10s", "SMA20s", 10, 20, "semanas", 4, "ret_4s_pct")
    s["semana_en_curso"] = bool(w.index[-1] > hoy)

    # Mensual: velas mensuales, SMA6/12 meses
    mo = _velas(df, "ME")
    m = _bloque(mo["close"], "SMA6m", "SMA12m", 6, 12, "meses", 3, "ret_3m_pct")
    m["ret_6m_pct"] = _num(_pct(precio, mo["close"].iloc[-7]) if len(mo) > 6 else None, 1)
    m["mes_en_curso"] = bool(mo.index[-1] > hoy)

    # Largo plazo: SMA200 diaria, cruce 50/200, distancia a máximos/mínimos
    sma50 = c.rolling(50).mean()
    sma200 = c.rolling(200).mean()
    lp_puntos, lp_total, lp_lect = 0, 0, []
    if pd.notna(sma200.iloc[-1]):
        lp_total += 2
        lp_puntos += int(precio > sma200.iloc[-1]) + int(sma50.iloc[-1] > sma200.iloc[-1])
        lp_lect += [f"precio {'>' if precio > sma200.iloc[-1] else '<'} SMA200",
                    f"SMA50 {'>' if sma50.iloc[-1] > sma200.iloc[-1] else '<'} SMA200"]
        pend = _pct(sma200.iloc[-1], sma200.iloc[-21])
        lp_total += 1
        lp_puntos += int(pend > 0)
        lp_lect.append(f"SMA200 {'subiendo' if pend > 0 else 'bajando'} ({pend:+.1f}% en 20 días)")
    ret_1a = _pct(precio, c[c.index <= hoy - pd.Timedelta(days=365)].iloc[-1]) if (hoy - c.index[0]).days >= 365 else None
    if ret_1a is not None:
        lp_total += 1
        lp_puntos += int(ret_1a > 0)
        lp_lect.append(f"rendimiento 1 año {ret_1a:+.1f}%")
    ratio = lp_puntos / lp_total if lp_total else 0.5
    ultimo_cruce = None
    dif = np.sign(sma50 - sma200).dropna()
    cambios = dif[dif.diff() != 0].iloc[1:]
    if len(cambios):
        ultimo_cruce = {"tipo": "golden cross" if cambios.iloc[-1] > 0 else "death cross",
                        "fecha": cambios.index[-1].strftime("%Y-%m-%d")}
    ventana = c[c.index > hoy - pd.Timedelta(days=365)]
    lp = {
        "estado": "Alcista" if ratio >= 0.75 else "Bajista" if ratio <= 0.25 else "Neutral",
        "puntos": lp_puntos, "total": lp_total, "lectura": lp_lect,
        "SMA200": _num(sma200.iloc[-1], 6), "vs_sma200_pct": _num(_pct(precio, sma200.iloc[-1]), 1),
        "ret_1a_pct": _num(ret_1a, 1), "ultimo_cruce_50_200": ultimo_cruce,
        "max_52s": _num(ventana.max(), 6), "dist_max_52s_pct": _num(_pct(precio, ventana.max()), 1),
        "min_52s": _num(ventana.min(), 6), "dist_min_52s_pct": _num(_pct(precio, ventana.min()), 1),
        "max_historia_disponible": _num(c.max(), 6), "fecha_max": c.idxmax().strftime("%Y-%m-%d"),
        "drawdown_desde_max_pct": _num(_pct(precio, c.max()), 1),
        "volatilidad_anual_30d_pct": _num(np.log(c).diff().tail(30).std() * math.sqrt(365) * 100, 0),
        "dias_de_historia": int((hoy - c.index[0]).days),
    }

    niveles = {
        "min_30d": _num(df["low"].tail(30).min(), 6), "max_30d": _num(df["high"].tail(30).max(), 6),
        "min_90d": _num(df["low"].tail(90).min(), 6), "max_90d": _num(df["high"].tail(90).max(), 6),
        "bollinger_inf": _num(sma20 - 2 * std20, 6), "bollinger_sup": _num(sma20 + 2 * std20, 6),
    }
    return {"diario": d, "semanal": s, "mensual": m, "largo": lp, "niveles": niveles}


# ---------------------------------------------------------------- análisis por reglas (respaldo)
def _f(x, suf="%"):
    return "—" if x is None else f"{x:+.1f}{suf}"


def _rsi_txt(r):
    if r is None:
        return "RSI sin datos suficientes"
    zona = "sobrecompra" if r >= 70 else "sobreventa" if r <= 30 else "zona alta" if r >= 60 else "zona baja" if r <= 40 else "zona neutral"
    return f"RSI {r:.0f} ({zona})"


def _p(x):
    return "—" if x is None else (f"${x:,.2f}" if x >= 1 else f"${x:,.4f}")


def analisis_reglas(sim, mt):
    out = {}
    for clave, nombre, _ in MARCOS:
        b = mt[clave]
        partes = [f"{b['estado']} ({b['puntos']}/{b['total']}): " + ", ".join(b["lectura"]) + "."]
        if clave != "largo":
            partes.append(_rsi_txt(b["rsi"]) + ".")
        if clave == "diario":
            partes.append(f"Últimos 7 días {_f(b['ret_7d_pct'])}.")
        elif clave == "semanal":
            partes.append(f"Últimas 4 semanas {_f(b['ret_4s_pct'])}.")
        elif clave == "mensual":
            partes.append(f"3 meses {_f(b['ret_3m_pct'])}, 6 meses {_f(b['ret_6m_pct'])}.")
        else:
            partes.append(f"{_f(b['vs_sma200_pct'])} vs SMA200, a {_f(b['dist_max_52s_pct'])} del máximo de 52 semanas.")
        out[clave] = " ".join(partes)
    estados = [mt[k]["estado"] for k, _, _ in MARCOS]
    if len(set(estados)) == 1:
        res = f"Los cuatro marcos coinciden en {estados[0].lower()}."
    else:
        res = (f"Corto plazo {estados[0].lower()}, semanal {estados[1].lower()}, "
               f"mensual {estados[2].lower()}, largo plazo {estados[3].lower()}; señales mixtas entre marcos.")
    n = mt["niveles"]
    sop = sorted({n["min_30d"], n["min_90d"]}, reverse=True)
    res_ = sorted({n["max_30d"], n["max_90d"]})
    out.update({"resumen": res, "soportes": sop, "resistencias": res_,
                "vigilar": f"Una ruptura del rango de 30 días ({_p(n['min_30d'])} – {_p(n['max_30d'])}) "
                           f"marcaría la siguiente dirección de corto plazo."})
    return out


# ---------------------------------------------------------------- análisis con Claude
SISTEMA = """Eres un analista técnico de criptomonedas que escribe en español neutro (México), directo y concreto.
Recibes métricas ya calculadas por marco de tiempo (diario, semanal, mensual, largo plazo) para varios activos.
Reglas:
- Usa SOLO los números del JSON; no inventes precios, noticias ni datos externos.
- Para cada marco: di la tendencia, qué la confirma o la contradice, y el momentum (RSI/MACD). 2–3 frases por marco.
- Señala cuando los marcos se contradicen (p. ej. rebote de corto plazo dentro de tendencia bajista mayor).
- Da niveles concretos de soporte y resistencia tomados de los datos (mínimos/máximos, medias, Bollinger).
- "vigilar": qué tendría que pasar para que cambie la lectura (p. ej. cierre semanal sobre X).
- No des recomendaciones de compra/venta ni precios objetivo. Es lectura técnica, no predicción.
- Si la semana o el mes están en curso, menciónalo como lectura provisional.
Responde únicamente con JSON válido, sin texto adicional ni bloques de código, con esta forma:
{"mercado": "2–3 frases sobre el conjunto de activos",
 "activos": {"SIMBOLO": {"resumen": "1–2 frases", "diario": "...", "semanal": "...", "mensual": "...", "largo": "...",
              "soportes": [numero, numero], "resistencias": [numero, numero], "vigilar": "1–2 frases"}}}"""


def _extraer_json(texto):
    texto = texto.strip()
    texto = re.sub(r"^```(?:json)?|```$", "", texto, flags=re.M).strip()
    ini, fin = texto.find("{"), texto.rfind("}")
    return json.loads(texto[ini:fin + 1])


def analisis_claude(payload, modelo, max_tokens=6000):
    clave = os.getenv("ANTHROPIC_API_KEY")
    if not clave:
        return None, "sin ANTHROPIC_API_KEY"
    try:
        r = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers={"x-api-key": clave, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            json={"model": modelo, "max_tokens": max_tokens, "system": SISTEMA,
                  "messages": [{"role": "user", "content": "Métricas al último cierre diario (UTC):\n" +
                                json.dumps(payload, ensure_ascii=False)}]},
            timeout=180,
        )
        r.raise_for_status()
        texto = "".join(b.get("text", "") for b in r.json().get("content", []) if b.get("type") == "text")
        return _extraer_json(texto), None
    except Exception as e:  # noqa: BLE001
        detalle = getattr(getattr(e, "response", None), "text", "")[:300]
        return None, f"{e} {detalle}".strip()


def generar(metricas_por_activo, cfg):
    """Devuelve {"fuente", "modelo", "mercado", "activos": {sim: {...}}, "nota"}."""
    reglas = {sim: analisis_reglas(sim, mt) for sim, mt in metricas_por_activo.items()}
    salida = {"fuente": "reglas", "modelo": None, "mercado": None, "activos": reglas, "nota": None}
    if not cfg.get("usar_claude", True):
        return salida
    modelo = cfg.get("modelo", "claude-sonnet-5-5")
    resp, error = analisis_claude(metricas_por_activo, modelo)
    if resp is None:
        salida["nota"] = f"Análisis por reglas ({error})."
        print("Claude no disponible:", error)
        return salida
    activos = {}
    for sim, base in reglas.items():
        c = (resp.get("activos") or {}).get(sim) or {}
        activos[sim] = {k: (c.get(k) or base.get(k)) for k in
                        ("resumen", "diario", "semanal", "mensual", "largo", "soportes", "resistencias", "vigilar")}
    salida.update({"fuente": "claude", "modelo": modelo, "mercado": resp.get("mercado"), "activos": activos})
    return salida
