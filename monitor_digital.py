"""
Monitor TEMÁTICO de sentencias de derecho digital — Corte Constitucional del Ecuador.

Diferencias con main.py (monitor general):
  - main.py vigila TODAS las sentencias nuevas.
  - Este script solo vigila sentencias sobre temas digitales (datos personales,
    hábeas data, redes sociales, internet, IA, firma/notificación electrónica,
    delitos informáticos, etc.).

Flujo:
  1. Busca cada término digital en las sentencias con fecha de decisión dentro
     de los últimos DIAS_VENTANA días (por defecto 120: la Corte a veces sube
     sentencias semanas después de decididas).
  2. Clasifica cada resultado:
       - "alta": el término aparece en los descriptores/resumen oficial de la
         sentencia → el tema digital es sustantivo.
       - "baja": solo aparece en el texto completo → probable mención incidental.
  3. Compara contra state_digital.json y se queda solo con las nuevas.
  4. Envía un correo SOLO si hay sentencias nuevas de relevancia alta. Las que
     aún no tienen resumen oficial quedan pendientes y se reevalúan a diario.
  5. Agrega las nuevas a sentencias_digitales_detectadas.json / .md (bitácora).

Variables de entorno:
  TERMINOS_BUSQUEDA   términos separados por coma (sobrescribe la lista por defecto)
  DIAS_VENTANA        días hacia atrás a revisar (defecto 120)
  DRY_RUN=1           no envía correo ni guarda estado (solo imprime y escribe
                      sentencias_digitales_dry_run.json)
  GMAIL_USER, GMAIL_APP_PASSWORD, NOTIFICATION_EMAILS  (igual que main.py)

Uso:
    python monitor_digital.py
"""

import json
import logging
import os
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone, timedelta
from pathlib import Path

from scraper import buscar_sentencias, sentencias_to_dicts

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
# El scraper imprime respuestas completas de la API; lo bajamos a WARNING para
# que el log del monitor sea legible.
logging.getLogger("scraper").setLevel(logging.WARNING)
logger = logging.getLogger("monitor_digital")

ROOT = Path(__file__).parent
STATE_FILE = ROOT / "state_digital.json"
LOG_JSON = ROOT / "sentencias_digitales_detectadas.json"
LOG_MD = ROOT / "sentencias_digitales_detectadas.md"
DRY_RUN_FILE = ROOT / "sentencias_digitales_dry_run.json"

ECU = timezone(timedelta(hours=-5))

TERMINOS_DEFECTO = [
    # Datos personales
    "protección de datos personales",
    "datos personales",
    "hábeas data",
    "habeas data",
    "autodeterminación informativa",
    "derecho al olvido",
    "datos biométricos",
    "reconocimiento facial",
    "videovigilancia",
    "geolocalización",
    # Internet y plataformas
    "redes sociales",
    "internet",
    "plataforma digital",
    "Facebook",
    "WhatsApp",
    "TikTok",
    "Instagram",
    "aplicación móvil",
    "telefonía móvil",
    # IA y tecnología
    "inteligencia artificial",
    "algoritmo",
    "ciberseguridad",
    "criptomoneda",
    "blockchain",
    "comercio electrónico",
    "transformación digital",
    # Justicia y Estado electrónicos
    "notificación electrónica",
    "firma electrónica",
    # ("correo electrónico" y "expediente electrónico" se excluyen: aparecen en
    # casi todas las sentencias como datos de notificación)
    "medios telemáticos",
    "audiencia telemática",
    "teletrabajo",
    # Delitos y comunicaciones
    "datos informáticos",
    "delito informático",
    "interceptación de comunicaciones",
    "ciberacoso",
    "suplantación de identidad",
]

_override = os.environ.get("TERMINOS_BUSQUEDA", "").strip()
TERMINOS = [t.strip() for t in _override.split(",") if t.strip()] if _override else TERMINOS_DEFECTO
DIAS_VENTANA = int(os.environ.get("DIAS_VENTANA", "120") or 120)
DRY_RUN = os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true", "si", "sí", "yes")

# Raíces para decidir si el tema digital es sustantivo (se buscan en el
# resumen/descriptores oficiales, sin tildes y en minúsculas).
RAICES_DIGITALES = [
    "datos personales", "habeas data", "autodeterminacion informativa", "derecho al olvido",
    "datos crediticios", "biometric", "reconocimiento facial", "videovigilancia",
    "geolocalizacion", "redes sociales", "red social", "internet", "digital",
    "facebook", "whatsapp", "tiktok", "instagram", "twitter", "youtube", "aplicacion movil",
    "inteligencia artificial", "algoritm", "ciberseguridad", "ciberdelincuencia", "ciberdelito",
    "ciberacoso", "criptomoneda", "criptoactivo", "blockchain", "comercio electronico",
    "firma electronica", "notificacion electronica", "transmision electronica", "telematic",
    "teletrabajo", "informatic", "interceptacion de comunicaciones", "suplantacion de identidad",
    "software",
]


def _norm(texto: str) -> str:
    texto = unicodedata.normalize("NFKD", texto or "")
    return "".join(c for c in texto if not unicodedata.combining(c)).lower()


def clasificar(resumen: str, tipo: str) -> tuple[str, list[str]]:
    base = _norm(f"{resumen} {tipo}")
    hallazgos = sorted({r for r in RAICES_DIGITALES if r in base})
    return ("alta" if hallazgos else "baja"), hallazgos


def _load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning(f"No se pudo leer {path.name}: {e}")
    return default


def buscar_todo() -> tuple[dict, list[str]]:
    encontradas: dict[str, dict] = {}
    fallidos: list[str] = []
    for termino in TERMINOS:
        try:
            resultados = sentencias_to_dicts(
                buscar_sentencias(texto=termino, max_results=100, dias=DIAS_VENTANA)
            )
        except Exception as e:
            logger.error(f"Error buscando '{termino}': {e}")
            fallidos.append(termino)
            resultados = []
        logger.info(f"'{termino}': {len(resultados)} resultado(s)")
        for s in resultados:
            clave = s.get("numero")
            if not clave:
                continue
            item = encontradas.setdefault(clave, {**s, "terminos": []})
            if termino not in item["terminos"]:
                item["terminos"].append(termino)
        time.sleep(1.5)

    for item in encontradas.values():
        item["relevancia"], item["descriptores_digitales"] = clasificar(item.get("resumen", ""), item.get("tipo", ""))
    return encontradas, fallidos


def _fila_md(s: dict) -> str:
    resumen = (s.get("resumen") or "").replace("|", "/").replace("\n", " ")[:300]
    numero = s.get("numero", "")
    enlace = f"[{numero}]({s['ficha_url']})" if s.get("ficha_url") else numero
    pdf = f"[PDF]({s['pdf_url']})" if s.get("pdf_url") else ""
    return (f"| {s.get('detectada', '')} | {enlace} {pdf} | {s.get('fecha', '')} | "
            f"{s.get('relevancia', '')} | {', '.join(s.get('terminos', []))} | {resumen} |")


def escribir_bitacora(historial: list[dict]) -> None:
    LOG_JSON.write_text(json.dumps(historial, ensure_ascii=False, indent=2), encoding="utf-8")
    orden = sorted(historial, key=lambda s: (s.get("detectada", ""), s.get("relevancia") == "alta"), reverse=True)
    lineas = [
        "# Monitor de sentencias de derecho digital — Corte Constitucional del Ecuador",
        "",
        "Generado automáticamente por `monitor_digital.py` (GitHub Actions, diario).",
        "Relevancia **alta**: el tema digital aparece en los descriptores oficiales de la sentencia.",
        "Relevancia **baja**: solo aparece en el texto completo (posible mención incidental).",
        "",
        "| Detectada | Sentencia | Fecha decisión | Relevancia | Términos | Descriptores oficiales |",
        "|---|---|---|---|---|---|",
        *[_fila_md(s) for s in orden],
        "",
    ]
    LOG_MD.write_text("\n".join(lineas), encoding="utf-8")


def run() -> None:
    logger.info(f"Monitor derecho digital | {len(TERMINOS)} términos | ventana {DIAS_VENTANA} días | dry_run={DRY_RUN}")

    state = _load_json(STATE_FILE, {"seen": [], "last_run": ""})
    seen = set(state.get("seen", []))
    primera_vez = not seen

    encontradas, fallidos = buscar_todo()
    if not encontradas and len(fallidos) == len(TERMINOS):
        raise RuntimeError("Todas las búsquedas fallaron; el buscador puede estar caído.")

    nuevas = [s for k, s in encontradas.items() if k not in seen]
    nuevas.sort(key=lambda s: (s["relevancia"] != "alta", s.get("numero", "")))
    alta = [s for s in nuevas if s["relevancia"] == "alta"]
    baja = [s for s in nuevas if s["relevancia"] == "baja"]
    logger.info(f"Encontradas en ventana: {len(encontradas)} | nuevas: {len(nuevas)} (alta={len(alta)}, baja={len(baja)})")

    for s in alta:
        logger.info(f"  [ALTA] {s['numero']} ({s.get('fecha')}) — [{', '.join(s['descriptores_digitales'])}] — {s.get('resumen', '')[:200]}")
    logger.info(f"  [BAJA] {', '.join(s['numero'] for s in baja)}")

    if DRY_RUN:
        DRY_RUN_FILE.write_text(json.dumps(
            sorted(encontradas.values(), key=lambda s: (s["relevancia"] != "alta", s.get("numero", ""))),
            ensure_ascii=False, indent=2), encoding="utf-8")
        for s in sorted(encontradas.values(), key=lambda s: (s["relevancia"] != "alta", s.get("numero", ""))):
            print("ITEM " + json.dumps({k: s.get(k) for k in ("numero", "tipo", "fecha", "relevancia", "terminos", "resumen", "ficha_url")}, ensure_ascii=False), flush=True)
        logger.info(f"DRY_RUN: resultados en {DRY_RUN_FILE.name}; no se envía correo ni se guarda estado.")
        return

    # Solo se reportan las de relevancia alta (el resumen oficial confirma el
    # tema digital). Las que aún no tienen resumen oficial no se marcan como
    # vistas: se vuelven a evaluar en cada ejecución hasta que la Corte lo
    # publique. Las que tienen resumen y no son digitales se descartan.
    if alta:
        from notifier import send_digital_alert
        if send_digital_alert(alta, [], primera_vez=primera_vez, ventana_dias=DIAS_VENTANA):
            logger.info("Correo enviado.")
        else:
            logger.warning("No se pudo enviar el correo (¿faltan GMAIL_USER / GMAIL_APP_PASSWORD?).")

        hoy = datetime.now(ECU).strftime("%Y-%m-%d")
        historial = _load_json(LOG_JSON, [])
        historial.extend({**s, "detectada": hoy} for s in alta)
        escribir_bitacora(historial)

    seen.update(k for k, s in encontradas.items() if s["relevancia"] == "alta" or (s.get("resumen") or "").strip())
    STATE_FILE.write_text(json.dumps(
        {"seen": sorted(seen), "last_run": datetime.now(ECU).isoformat(), "terminos_fallidos": fallidos},
        ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info(f"Estado guardado: {len(seen)} sentencias conocidas.")


if __name__ == "__main__":
    try:
        run()
    except Exception as e:
        logger.error(f"Error crítico: {e}", exc_info=True)
        if not DRY_RUN:
            from notifier import send_error_alert
            send_error_alert(f"[Monitor derecho digital] {e}")
        sys.exit(1)
