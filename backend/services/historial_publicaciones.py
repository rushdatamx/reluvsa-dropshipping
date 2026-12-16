"""
Historial de reportes de Publicaciones masivas (Módulo 2).

Cada plantilla que genera `POST /api/publicaciones/generar` se guarda para poder
volver a descargarla sin re-subir el catálogo. Decisión de Mario (2026-12-11):
se conservan los ÚLTIMOS 30 DÍAS; lo anterior se borra (fila + archivo).

🔴 Reglas:
- El .xlsx vive en el VOLUMEN (UPLOADS_DIR/publicaciones, = /data/uploads en
  Railway). En /tmp o en el repo se perdería en cada redeploy.
- El nombre en disco lo genera el servidor (uuid.xlsx); nunca se usa una ruta
  que venga del usuario ni la guardada en BD como ruta absoluta.
- La purga es PEREZOSA (al generar y al listar): sin cron ni hilos nuevos.
- Guardar el historial es accesorio: el router lo envuelve en try/except para
  que un fallo aquí NUNCA impida la descarga de la plantilla.
"""
import json
import re
import shutil
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from database import UPLOADS_DIR

REPORTES_DIR = UPLOADS_DIR / "publicaciones"
RETENCION_DIAS = 30
_NOMBRE_DISCO = re.compile(r"^[a-f0-9]{32}\.xlsx$")


def _dir() -> Path:
    REPORTES_DIR.mkdir(parents=True, exist_ok=True)
    return REPORTES_DIR


def _ahora() -> datetime:
    # Hora local (MX), igual que el resto de timestamps del portal.
    return datetime.now()


def registrar(conn, origen, user, meta: dict) -> dict:
    """Mueve el .xlsx generado al volumen y crea la fila del historial.

    Devuelve {"id", "ruta"}: la ruta nueva desde la cual servir la descarga.
    """
    origen = Path(origen)
    nombre_disco = f"{uuid.uuid4().hex}.xlsx"
    destino = _dir() / nombre_disco
    shutil.move(str(origen), str(destino))
    try:
        cur = conn.execute(
            """INSERT INTO reportes_publicaciones (
                   creado_en, usuario_id, usuario_email, codigo_bodega, tipo_ag,
                   nombre_archivo, archivo, bytes, publicaciones, titulos_por_corregir,
                   catalogo_nombre, filtros_json, config_json, marketplace)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                _ahora().isoformat(timespec="seconds"),
                getattr(user, "user_id", None),
                getattr(user, "email", None),
                (meta.get("codigo_bodega") or "").strip().upper(),
                meta.get("tipo_ag") or None,
                meta.get("nombre_archivo") or nombre_disco,
                nombre_disco,
                destino.stat().st_size,
                meta.get("publicaciones"),
                meta.get("titulos_por_corregir"),
                meta.get("catalogo_nombre"),
                json.dumps(meta.get("filtros") or {}, ensure_ascii=False),
                json.dumps(meta.get("config") or {}, ensure_ascii=False),
                # 'ml' por default: los reportes previos a Amazon son de Mercado Libre.
                "amazon" if meta.get("marketplace") == "amazon" else "ml",
            ),
        )
    except Exception:
        # Sin fila no debe quedar un archivo huérfano: se regresa a su lugar
        # para que el router lo sirva igual.
        shutil.move(str(destino), str(origen))
        raise
    return {"id": cur.lastrowid, "ruta": destino}


def purgar_vencidos(conn) -> int:
    """Borra reportes de más de RETENCION_DIAS (fila + archivo) y huérfanos viejos."""
    corte = (_ahora() - timedelta(days=RETENCION_DIAS)).isoformat(timespec="seconds")
    vencidos = conn.execute(
        "SELECT id, archivo FROM reportes_publicaciones WHERE creado_en < ?", (corte,)
    ).fetchall()
    for fila in vencidos:
        if _NOMBRE_DISCO.match(fila["archivo"] or ""):
            (_dir() / fila["archivo"]).unlink(missing_ok=True)
    conn.execute("DELETE FROM reportes_publicaciones WHERE creado_en < ?", (corte,))

    # Archivos sin fila (p. ej. un proceso que murió a medias) más viejos que la retención.
    conocidos = {r["archivo"] for r in conn.execute("SELECT archivo FROM reportes_publicaciones")}
    limite = time.time() - RETENCION_DIAS * 86400
    for ruta in _dir().iterdir():
        if (ruta.is_file() and _NOMBRE_DISCO.match(ruta.name) and ruta.name not in conocidos
                and ruta.stat().st_mtime < limite):
            ruta.unlink(missing_ok=True)
    return len(vencidos)


def listar(conn) -> list:
    """Reportes vigentes, más reciente primero."""
    filas = conn.execute(
        """SELECT id, creado_en, usuario_email, codigo_bodega, tipo_ag, nombre_archivo,
                  archivo, bytes, publicaciones, titulos_por_corregir, catalogo_nombre,
                  filtros_json, config_json, descargas, ultima_descarga_en,
                  COALESCE(marketplace, 'ml') AS marketplace
           FROM reportes_publicaciones ORDER BY creado_en DESC, id DESC"""
    ).fetchall()
    resultado = []
    for f in filas:
        d = dict(f)
        archivo = d.pop("archivo")
        d["disponible"] = bool(_NOMBRE_DISCO.match(archivo or "")) and (_dir() / archivo).is_file()
        for campo in ("filtros_json", "config_json"):
            try:
                d[campo[:-5]] = json.loads(d.pop(campo) or "{}")
            except ValueError:
                d[campo[:-5]] = {}
        resultado.append(d)
    return resultado


def ruta_para_descarga(conn, reporte_id: int):
    """Devuelve (ruta, nombre_archivo) y suma la descarga.

    LookupError si no existe (o ya venció); FileNotFoundError si la fila existe
    pero el archivo ya no.
    """
    fila = conn.execute(
        "SELECT archivo, nombre_archivo FROM reportes_publicaciones WHERE id = ?", (reporte_id,)
    ).fetchone()
    if fila is None:
        raise LookupError(reporte_id)
    archivo = fila["archivo"] or ""
    ruta: Optional[Path] = (_dir() / archivo) if _NOMBRE_DISCO.match(archivo) else None
    if ruta is None or not ruta.is_file():
        raise FileNotFoundError(archivo)
    conn.execute(
        "UPDATE reportes_publicaciones SET descargas = descargas + 1, ultima_descarga_en = ? "
        "WHERE id = ?",
        (_ahora().isoformat(timespec="seconds"), reporte_id),
    )
    return ruta, fila["nombre_archivo"]
