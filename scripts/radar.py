#!/usr/bin/env python3
"""Radar de inversiones.

Genera un informe por empresa con la API de Claude (con búsqueda web) y datos
de mercado de Finnhub (opcional). Guarda los resultados en docs/data/ para que
la app los muestre, y opcionalmente envía un resumen por Telegram.

Uso:
  python scripts/radar.py --accion actualizar_todo
  python scripts/radar.py --accion agregar --ticker MSFT --notas "nube e IA"
  python scripts/radar.py --accion actualizar --ticker MSFT
  python scripts/radar.py --accion quitar --ticker MSFT
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
import yaml

RAIZ = Path(__file__).resolve().parent.parent
CONFIG = RAIZ / "config.yaml"
DATOS = RAIZ / "docs" / "data"
TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
API_URL = "https://api.anthropic.com/v1/messages"
SENTIMIENTOS = {"positivo", "neutral", "negativo"}


# ---------------------------------------------------------------- utilidades
def ahora_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def leer_json(ruta: Path):
    try:
        return json.loads(ruta.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def escribir_json(ruta: Path, datos) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True)
    ruta.write_text(json.dumps(datos, ensure_ascii=False, indent=2), encoding="utf-8")


def cargar_config() -> dict:
    cfg = yaml.safe_load(CONFIG.read_text(encoding="utf-8")) or {}
    cfg.setdefault("empresas", [])
    cfg["empresas"] = [e if isinstance(e, dict) else {"ticker": str(e)} for e in cfg["empresas"]]
    for e in cfg["empresas"]:
        e["ticker"] = str(e["ticker"]).upper().strip()
    return cfg


def guardar_config(cfg: dict) -> None:
    CONFIG.write_text(yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False), encoding="utf-8")


def validar_ticker(t: str) -> str:
    t = (t or "").upper().strip()
    if not TICKER_RE.match(t):
        sys.exit(f"Ticker inválido: {t!r}")
    return t


# ---------------------------------------------------------------- Finnhub
def finnhub(ruta: str, **params):
    clave = os.environ.get("FINNHUB_API_KEY")
    if not clave:
        return None
    params["token"] = clave
    try:
        r = requests.get(f"https://finnhub.io/api/v1/{ruta}", params=params, timeout=20)
        r.raise_for_status()
        return r.json()
    except Exception as e:  # noqa: BLE001 - los datos de mercado son opcionales
        print(f"  aviso: Finnhub {ruta} falló: {e}")
        return None


def datos_mercado(ticker: str) -> dict | None:
    if not os.environ.get("FINNHUB_API_KEY"):
        return None
    hoy = dt.date.today()
    quote = finnhub("quote", symbol=ticker) or {}
    perfil = finnhub("stock/profile2", symbol=ticker) or {}
    noticias = finnhub("company-news", symbol=ticker, **{"from": (hoy - dt.timedelta(days=7)).isoformat(), "to": hoy.isoformat()}) or []
    metricas = (finnhub("stock/metric", symbol=ticker, metric="all") or {}).get("metric", {}) or {}
    earnings = (finnhub("calendar/earnings", symbol=ticker, **{"from": hoy.isoformat(), "to": (hoy + dt.timedelta(days=100)).isoformat()}) or {}).get("earningsCalendar", []) or []

    precio = None
    if quote.get("c"):
        precio = {"actual": quote["c"], "cambio_pct": quote.get("dp"), "cierre_anterior": quote.get("pc")}

    return {
        "precio": precio,
        "moneda": perfil.get("currency") or "USD",
        "perfil": {k: perfil.get(k) for k in ("name", "finnhubIndustry", "exchange", "marketCapitalization", "country") if perfil.get(k)},
        "metricas": {k: metricas.get(k) for k in ("peTTM", "peBasicExclExtraTTM", "52WeekHigh", "52WeekLow", "dividendYieldIndicatedAnnual", "beta", "revenueGrowthTTMYoy", "netProfitMarginTTM") if metricas.get(k) is not None},
        "proximos_reportes": [{"fecha": e.get("date"), "eps_estimado": e.get("epsEstimate")} for e in earnings[:2]],
        "noticias": [
            {
                "titulo": n.get("headline"),
                "fuente": n.get("source"),
                "url": n.get("url"),
                "fecha": dt.datetime.fromtimestamp(n.get("datetime", 0), dt.timezone.utc).date().isoformat(),
                "resumen": (n.get("summary") or "")[:300],
            }
            for n in noticias[:6]
        ],
    }


def formatear_metricas(m: dict, moneda: str) -> dict:
    """Convierte métricas crudas de Finnhub en etiquetas legibles para la app."""
    out = {}
    if m.get("perfil", {}).get("marketCapitalization"):
        cap = m["perfil"]["marketCapitalization"]  # millones
        out["Cap. de mercado"] = f"{cap / 1000:,.1f} mil M {moneda}" if cap >= 1000 else f"{cap:,.0f} M {moneda}"
    met = m.get("metricas", {})
    pe = met.get("peTTM") or met.get("peBasicExclExtraTTM")
    if pe:
        out["P/E"] = f"{pe:.1f}"
    if met.get("52WeekHigh"):
        out["Máx. 52 sem."] = f"{met['52WeekHigh']:,.2f}"
    if met.get("52WeekLow"):
        out["Mín. 52 sem."] = f"{met['52WeekLow']:,.2f}"
    if met.get("dividendYieldIndicatedAnnual"):
        out["Rend. dividendo"] = f"{met['dividendYieldIndicatedAnnual']:.2f}%"
    if met.get("beta"):
        out["Beta"] = f"{met['beta']:.2f}"
    return out


# ---------------------------------------------------------------- Claude
SYSTEM = (
    "Eres un analista financiero que prepara informes informativos en español para un "
    "inversionista particular. No das recomendaciones de compra o venta: presentas hechos, "
    "contexto y señales a favor y en contra para que la persona decida. Usa la búsqueda web "
    "para encontrar noticias de los últimos 7 días y confirmar datos. Sé concreto y cita "
    "números cuando existan. Responde ÚNICAMENTE con un objeto JSON válido, sin markdown ni "
    "texto antes o después."
)

ESQUEMA = """{
  "nombre": "nombre de la empresa",
  "sector": "sector o industria",
  "sentimiento": "positivo | neutral | negativo (balance de las noticias recientes)",
  "resumen": "3 o 4 frases sobre la situación actual",
  "cambios": "qué cambió desde el informe anterior; 'Primer informe' si no hay anterior",
  "a_favor": ["hasta 5 puntos"],
  "en_contra": ["hasta 5 puntos"],
  "riesgos": ["hasta 4 riesgos a vigilar"],
  "proximos_eventos": [{"fecha": "AAAA-MM-DD", "evento": "texto"}],
  "noticias": [{"titulo": "", "fuente": "", "url": "https://...", "fecha": "AAAA-MM-DD",
                "impacto": "positivo | negativo | neutral", "nota": "1 frase: por qué importa"}],
  "precio_aprox": null,
  "moneda": "USD"
}"""


def llamar_claude(prompt: str, modelo: str, max_busquedas: int) -> str:
    headers = {
        "x-api-key": os.environ["ANTHROPIC_API_KEY"],
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }
    mensajes = [{"role": "user", "content": prompt}]
    for _ in range(5):
        cuerpo = {
            "model": modelo,
            "max_tokens": 8000,
            "system": SYSTEM,
            "messages": mensajes,
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": max_busquedas}],
        }
        for intento in range(4):
            r = requests.post(API_URL, headers=headers, json=cuerpo, timeout=300)
            if r.status_code in (429, 500, 502, 503, 529):
                espera = 15 * (intento + 1)
                print(f"  API ocupada ({r.status_code}), reintento en {espera}s")
                time.sleep(espera)
                continue
            break
        if r.status_code >= 400:
            raise RuntimeError(f"API de Claude {r.status_code}: {r.text[:400]}")
        datos = r.json()
        if datos.get("stop_reason") == "pause_turn":
            # Turno largo: se reenvía tal cual para que Claude continúe.
            mensajes = [mensajes[0], {"role": "assistant", "content": datos["content"]}]
            continue
        if datos.get("stop_reason") == "max_tokens":
            print("  aviso: la respuesta se cortó por max_tokens antes de terminar el JSON")
        return "".join(b.get("text", "") for b in datos.get("content", []) if b.get("type") == "text")
    raise RuntimeError("Claude no terminó el informe tras varias continuaciones")


def extraer_json(texto: str) -> dict:
    texto = re.sub(r"```(?:json)?", "", texto)
    i, j = texto.find("{"), texto.rfind("}")
    if i < 0 or j <= i:
        raise ValueError(f"La respuesta no contiene JSON (recibidos {len(texto)} caracteres): {texto[:300]!r}")
    try:
        return json.loads(texto[i : j + 1])
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON inválido ({e}): {texto[max(0, i):j + 1][:500]!r}") from e


def armar_prompt(empresa: dict, mercado: dict | None, previo: dict | None) -> str:
    partes = [
        f"Prepara el informe de hoy ({dt.date.today().isoformat()}) para la acción con ticker {empresa['ticker']}.",
    ]
    if empresa.get("notas"):
        partes.append(f"Al inversionista le interesa especialmente: {empresa['notas']}.")
    if mercado:
        partes.append("Datos de mercado de Finnhub (confiables, úsalos tal cual):\n" + json.dumps(mercado, ensure_ascii=False))
    else:
        partes.append("No hay datos de mercado disponibles: busca el precio de cierre más reciente y ponlo en precio_aprox.")
    if previo:
        partes.append(
            "Informe anterior, para que expliques qué cambió:\n"
            + json.dumps({k: previo.get(k) for k in ("actualizado", "sentimiento", "resumen", "a_favor", "en_contra", "riesgos")}, ensure_ascii=False)
        )
    partes.append("Incluye solo noticias reales con su URL. Devuelve exactamente este JSON:\n" + ESQUEMA)
    return "\n\n".join(partes)


# ---------------------------------------------------------------- informe
def lista(x, n):
    return [str(i) for i in x][:n] if isinstance(x, list) else []


def generar(empresa: dict, cfg: dict) -> dict:
    t = empresa["ticker"]
    print(f"→ {t}")
    ruta = DATOS / f"{t}.json"
    previo = leer_json(ruta)
    mercado = datos_mercado(t)

    ia = extraer_json(llamar_claude(armar_prompt(empresa, mercado, previo), cfg.get("modelo", "claude-sonnet-5-5"), int(cfg.get("max_busquedas", 5))))

    precio_m = (mercado or {}).get("precio")
    actual = precio_m["actual"] if precio_m else ia.get("precio_aprox")
    moneda = (mercado or {}).get("moneda") or ia.get("moneda") or "USD"

    hoy = dt.date.today().isoformat()
    historial = [h for h in (previo or {}).get("historial", []) if h.get("fecha") != hoy]
    if isinstance(actual, (int, float)) and actual > 0:
        historial.append({"fecha": hoy, "cierre": round(float(actual), 4)})
    historial = historial[-90:]

    if precio_m and precio_m.get("cambio_pct") is not None:
        cambio = round(precio_m["cambio_pct"], 2)
    elif len(historial) >= 2 and historial[-2]["cierre"]:
        cambio = round((historial[-1]["cierre"] / historial[-2]["cierre"] - 1) * 100, 2)
    else:
        cambio = None

    noticias = []
    for n in ia.get("noticias", [])[:6]:
        if not isinstance(n, dict) or not n.get("titulo"):
            continue
        url = n.get("url") if str(n.get("url", "")).startswith(("http://", "https://")) else ""
        impacto = n.get("impacto") if n.get("impacto") in SENTIMIENTOS else "neutral"
        noticias.append({"titulo": n["titulo"], "fuente": n.get("fuente", ""), "url": url, "fecha": n.get("fecha", ""), "impacto": impacto, "nota": n.get("nota", "")})

    informe = {
        "ticker": t,
        "nombre": ia.get("nombre") or (mercado or {}).get("perfil", {}).get("name") or t,
        "sector": ia.get("sector") or (mercado or {}).get("perfil", {}).get("finnhubIndustry", ""),
        "actualizado": ahora_iso(),
        "sentimiento": ia.get("sentimiento") if ia.get("sentimiento") in SENTIMIENTOS else "neutral",
        "precio": {"actual": actual, "cambio_pct": cambio, "moneda": moneda, "fuente": "Finnhub" if precio_m else "búsqueda web (aprox.)"},
        "historial": historial,
        "resumen": ia.get("resumen", ""),
        "cambios": ia.get("cambios", ""),
        "a_favor": lista(ia.get("a_favor"), 5),
        "en_contra": lista(ia.get("en_contra"), 5),
        "riesgos": lista(ia.get("riesgos"), 4),
        "proximos_eventos": [e for e in ia.get("proximos_eventos", []) if isinstance(e, dict) and e.get("evento")][:5],
        "noticias": noticias,
        "metricas": formatear_metricas(mercado, moneda) if mercado else {},
    }
    escribir_json(ruta, informe)
    return informe


def reconstruir_indice(cfg: dict) -> dict:
    empresas = []
    for e in cfg["empresas"]:
        d = leer_json(DATOS / f"{e['ticker']}.json")
        if not d:
            continue
        p = d.get("precio", {})
        empresas.append({
            "ticker": d["ticker"],
            "nombre": d.get("nombre"),
            "sentimiento": d.get("sentimiento"),
            "actualizado": d.get("actualizado"),
            "resumen": d.get("resumen"),
            "precio": p.get("actual"),
            "cambio_pct": p.get("cambio_pct"),
            "moneda": p.get("moneda", "USD"),
            "historial": [h["cierre"] for h in d.get("historial", [])[-30:]],
        })
    indice = {"actualizado": ahora_iso(), "empresas": empresas}
    escribir_json(DATOS / "index.json", indice)
    return indice


# ---------------------------------------------------------------- Telegram
def telegram(texto: str) -> None:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat, "text": texto[:4000], "parse_mode": "HTML", "disable_web_page_preview": True},
            timeout=20,
        ).raise_for_status()
    except Exception as e:  # noqa: BLE001
        print(f"  aviso: Telegram falló: {e}")


def mensaje_telegram(informes: list[dict], cfg: dict) -> str:
    icono = {"positivo": "🟢", "neutral": "🟡", "negativo": "🔴"}
    lineas = ["<b>📡 Radar de inversiones</b>", ""]
    for d in informes:
        p = d["precio"]
        cambio = f"{p['cambio_pct']:+.2f}%" if p.get("cambio_pct") is not None else "—"
        precio = f"{p['actual']:,.2f}" if isinstance(p.get("actual"), (int, float)) else "—"
        primera = re.split(r"(?<=[.!?])\s", d.get("resumen", ""), maxsplit=1)[0]
        lineas.append(f"{icono.get(d['sentimiento'], '⚪')} <b>{html.escape(d['ticker'])}</b> {precio} ({cambio})")
        lineas.append(html.escape(primera))
        lineas.append("")
    if cfg.get("app_url"):
        lineas.append(f'<a href="{html.escape(cfg["app_url"])}">Abrir la app</a>')
    return "\n".join(lineas)


# ---------------------------------------------------------------- main
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--accion", default="actualizar_todo", choices=["actualizar_todo", "agregar", "actualizar", "quitar"])
    ap.add_argument("--ticker", default="")
    ap.add_argument("--notas", default="")
    args = ap.parse_args()

    if "ANTHROPIC_API_KEY" not in os.environ and args.accion != "quitar":
        sys.exit("Falta ANTHROPIC_API_KEY")

    cfg = cargar_config()
    tickers = {e["ticker"]: e for e in cfg["empresas"]}

    if args.accion == "quitar":
        t = validar_ticker(args.ticker)
        cfg["empresas"] = [e for e in cfg["empresas"] if e["ticker"] != t]
        guardar_config(cfg)
        (DATOS / f"{t}.json").unlink(missing_ok=True)
        reconstruir_indice(cfg)
        print(f"Quitada {t}")
        return

    if args.accion in ("agregar", "actualizar"):
        t = validar_ticker(args.ticker)
        if t not in tickers:
            nueva = {"ticker": t}
            if args.notas.strip():
                nueva["notas"] = args.notas.strip()[:200]
            cfg["empresas"].append(nueva)
            guardar_config(cfg)
            tickers[t] = nueva
        objetivo = [tickers[t]]
    else:
        objetivo = cfg["empresas"]

    informes, errores = [], []
    for i, e in enumerate(objetivo):
        if i:
            time.sleep(3)
        try:
            informes.append(generar(e, cfg))
        except Exception as ex:  # noqa: BLE001 - una empresa no debe tumbar a las demás
            print(f"  ERROR en {e['ticker']}: {ex}")
            errores.append(e["ticker"])

    if args.accion == "agregar" and not informes:
        # No se pudo analizar (ticker inexistente, error de API…): no la dejamos en la lista.
        cfg["empresas"] = [e for e in cfg["empresas"] if e["ticker"] != objetivo[0]["ticker"] or (DATOS / f"{e['ticker']}.json").exists()]
        guardar_config(cfg)

    reconstruir_indice(cfg)

    if informes and (args.accion == "actualizar_todo" or cfg.get("telegram_en_cada_accion")):
        telegram(mensaje_telegram(informes, cfg))
    if errores:
        print("Fallaron:", ", ".join(errores))
        if not informes:
            sys.exit(1)


if __name__ == "__main__":
    main()
