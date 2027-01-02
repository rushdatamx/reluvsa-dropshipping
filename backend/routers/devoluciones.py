"""Seguimiento interno de devoluciones reales de Mercado Libre (sólo admin)."""
import io
import json
import sqlite3
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

from database import UPLOADS_DIR, get_db
from models import UserInfo
from routers.auth import require_admin
from services.envios_no_entregados import normalizar_envio_no_entregado, traducir_motivo
from services.logistica_devoluciones import (calcular_vencimiento, clasificar_devolucion_fisica,
                                             clave_urgencia, hay_mediacion, normalizar_devolucion)

router = APIRouter(prefix="/api/devoluciones", tags=["devoluciones"], dependencies=[Depends(require_admin)])
EVIDENCE_DIR = UPLOADS_DIR / "devoluciones"
MAX_FILE = 10 * 1024 * 1024
TIPOS = {b"\xff\xd8\xff": ("image/jpeg", ".jpg"), b"\x89PNG\r\n\x1a\n": ("image/png", ".png"), b"%PDF-": ("application/pdf", ".pdf")}


# "Borrón y cuenta nueva" (pedido de RELUVSA, 2026-12-08): sólo se muestran los casos
# INICIADOS desde el 7-dic-2026, medianoche de Monterrey (UTC-6). Reclamo = fecha de
# solicitud; No entregado = fecha de no-entrega (ambas en creado_ml). Los anteriores NO
# se borran ni se dejan de sincronizar: sólo se ocultan. Se aplica en el backend para
# que listado, contadores, almacenes y Excel usen el mismo universo.
INICIO_VISIBLE = datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc)


def _desde_corte(item):
    # Excepción (decisión de Mario, 2026-12-24): un caso anterior se muestra si NUESTRA
    # mediación (detectada por ML o marcada) es del corte en adelante.
    nuestra = _parse_utc(item.get("mediacion_nuestra_fecha"))
    if nuestra is not None and nuestra >= INICIO_VISIBLE:
        return True
    if not item.get("creado_ml"):
        return True  # ante la duda se MUESTRA (en prod no hay ninguno sin fecha, 2026-12-08)
    try:
        creado = datetime.fromisoformat(item["creado_ml"].replace("Z", "+00:00"))
    except ValueError:
        return True
    creado = creado if creado.tzinfo else creado.replace(tzinfo=timezone.utc)
    return creado >= INICIO_VISIBLE


MAX_COMENTARIO = 2000
MAX_MOTIVO_ANULACION = 300
TIPOS_FOTO = ("image/jpeg", "image/png")


class Seguimiento(BaseModel):
    revisado: Optional[bool] = None
    comentario: Optional[str] = None
    mediacion_marcada: Optional[bool] = None
    incidencia_marcada: Optional[bool] = None

    class Config:
        extra = "forbid"


class AnulacionEvidencia(BaseModel):
    anulada: bool
    motivo: Optional[str] = None

    class Config:
        extra = "forbid"


def estado_completa(item):
    """COMPLETA (pedido de Mario, 2026-12-16) = Revisado + al menos una FOTO activa
    (JPG/PNG no anulada; un PDF no cuenta) + comentario no vacío. Se calcula al servir,
    nunca se guarda: si alguien quita el check, anula la foto o vacía el comentario, el
    caso deja de estar completo solo. Aplica a reclamos y a No entregado."""
    faltantes = []
    if not item.get("revisado"):
        faltantes.append("revisado")
    if not item.get("fotos_validas"):
        faltantes.append("foto")
    if not (item.get("comentario") or "").strip():
        faltantes.append("comentario")
    return {"completa": not faltantes, "faltantes": faltantes}


def mediacion_nuestra(item):
    """Mediación NUESTRA (pedido de Gaby, 2026-12-24) = ML dice que la abrió o reabrió el
    vendedor de la cuenta, O el equipo la marcó con el botón «Mediación». Se calcula al
    servir. La marca no altera los datos de ML, y quitarla no quita lo que ML detectó.
    Fecha: la más reciente de ML; si no hay, la de la marca. No entregado no tiene reclamo."""
    if item.get("origen") == "envio":
        return {"mediacion_nuestra": False, "mediacion_nuestra_origen": None, "mediacion_nuestra_fecha": None}
    nuestras = [fecha for actor, fecha in (
        (item.get("mediacion_iniciada_por"), item.get("mediacion_fecha_apertura")),
        (item.get("mediacion_reabierta_por"), item.get("mediacion_fecha_reapertura"))) if actor == "reluvsa"]
    marcada = bool(item.get("mediacion_marcada"))
    origen = "ambas" if nuestras and marcada else "ml" if nuestras else "manual" if marcada else None
    fecha = max((f for f in nuestras if _parse_utc(f)), key=_parse_utc, default=None)
    if fecha is None and marcada:
        fecha = item.get("mediacion_marcada_fecha")
    return {"mediacion_nuestra": origen is not None, "mediacion_nuestra_origen": origen,
            "mediacion_nuestra_fecha": fecha}


def _caso(conn, cuenta, claim_id):
    row = conn.execute("""SELECT d.*, (SELECT COUNT(*) FROM ml_devolucion_archivos a
            WHERE a.cuenta_ml=d.cuenta_ml AND a.claim_id=d.claim_id AND a.anulada_en IS NULL
            AND a.tipo IN (?, ?)) AS fotos_validas
        FROM ml_devoluciones d WHERE d.cuenta_ml=? AND d.claim_id=?""", (*TIPOS_FOTO, cuenta, claim_id)).fetchone()
    if not row:
        raise HTTPException(404, "Devolución no encontrada")
    item = dict(row)
    es_envio = item.get("origen") == "envio"
    if es_envio and item["pack_id"]:
        # No entregado: el envío es del paquete completo, así que se muestran todas
        # sus ventas. 🔴 pack_id contra pack_id (nunca contra num_venta) y no NULL.
        ventas = conn.execute("""SELECT num_venta, num_venta_origen, pack_id, sku, titulo, deposito,
            albaran, fecha_albaran FROM ventas_ml WHERE cuenta_ml=?
            AND (num_venta_origen=? OR (pack_id IS NOT NULL AND pack_id=?)) ORDER BY num_venta_origen""",
            (cuenta, item["order_id"], item["pack_id"])).fetchall()
    elif item["order_id"]:
        ventas = conn.execute("""SELECT num_venta, num_venta_origen, pack_id, sku, titulo, deposito,
            albaran, fecha_albaran FROM ventas_ml WHERE cuenta_ml=? AND num_venta_origen=?""",
            (cuenta, item["order_id"])).fetchall()
    else:
        ventas = []
    item["ventas"] = [dict(v) for v in ventas]
    item["sin_cruce"] = not bool(ventas)
    item["numero_venta"] = (item["ventas"][0].get("pack_id") or item["ventas"][0]["num_venta_origen"]) if ventas else (item["order_id"] or item["pack_id"])
    item["productos"] = json.loads(item.pop("productos_json") or "[]")
    item["almacen"] = None
    if ventas:
        item["sku"] = ", ".join(dict.fromkeys(v["sku"] for v in ventas if v["sku"])) or None
        item["almacen"] = ", ".join(dict.fromkeys(v["deposito"] for v in ventas if v["deposito"])) or None
    else:
        item["sku"] = ", ".join(dict.fromkeys(p["sku"] for p in item["productos"] if p.get("sku"))) or None
    if not item["almacen"]:
        store_ids = list(dict.fromkeys(p["store_id"] for p in item["productos"] if p.get("store_id")))
        if cuenta == "principal":
            stores = conn.execute("SELECT store_id, description FROM ml_stores WHERE store_id IN (%s)" % ",".join("?" for _ in store_ids), store_ids).fetchall() if store_ids else []
        else:
            stores = conn.execute("SELECT store_id, description FROM ml_deposito_proveedor WHERE cuenta_ml=? AND store_id IN (%s)" % ",".join("?" for _ in store_ids), [cuenta, *store_ids]).fetchall() if store_ids else []
        by_id = {r["store_id"]: r["description"] for r in stores if r["description"]}
        item["almacen"] = ", ".join(dict.fromkeys(by_id[s] for s in store_ids if s in by_id)) or "No informado por ML"
    item["albaran"] = ", ".join(dict.fromkeys(v["albaran"] for v in ventas if v["albaran"])) or None
    item["fecha_albaran"] = next((v["fecha_albaran"] for v in ventas if v["fecha_albaran"]), None)
    raw_envio = item.pop("raw_envio", None)
    item.pop("raw_detail", None)
    item.update(estado_completa(item))
    item["mediacion_marcada"] = bool(item.get("mediacion_marcada"))
    # Check «Incidencia» (Gaby y Michelle, 2027-01-02): marca interna; el detalle va en el
    # comentario. Distinta de estado_logistico="incidencia" (ML) y del módulo Incidencias.
    item["incidencia_marcada"] = bool(item.get("incidencia_marcada"))
    item["incidencia_sin_comentario"] = item["incidencia_marcada"] and not (item.get("comentario") or "").strip()
    item.update(mediacion_nuestra(item))
    item.update(calcular_vencimiento(item.get("origen"), item.get("estado_ml"), item.get("fecha_limite"),
                                     item.get("vencimiento_responsable"), item.get("revision_fecha_limite"),
                                     item.get("revision_atendida_en")))
    if es_envio:
        # Sin reclamo no hay mediación ni plazo de respuesta.
        item["mediacion"] = False
        item["motivo"] = traducir_motivo(item["motivo"])
        item.pop("raw_claim", None)
        item.pop("raw_return", None)
        item.update(normalizar_envio_no_entregado(raw_envio))
        item.update(clasificar_devolucion_fisica("envio", None, None, raw_envio, item["estado_logistico"]))
        return item
    # Mediación = etapa dispute o recontact (reapertura); misma regla que el worker.
    item["mediacion"] = hay_mediacion(json.loads(item.get("raw_claim") or "{}"))
    raw_claim = item.pop("raw_claim", None)
    raw_return = item.pop("raw_return", None)
    item.update(normalizar_devolucion(raw_return))
    item.update(clasificar_devolucion_fisica("reclamo", raw_claim, raw_return, None, item["estado_logistico"]))
    return item


def _coincide_estado_logistico(item, estado):
    if estado == "entregado_al_vendedor":
        return any(envio["estado_logistico"] == "entregado" and envio["destino"] == "seller_address"
                   for envio in item["envios"])
    return estado == "todos" or item["estado_logistico"] == estado


def _coincide_mediacion_por(item, quien):
    """vendedor = mediación nuestra (RELUVSA/NEREUS la abrió o reabrió, o el equipo la
    marcó); cliente y ML, quien la abrió."""
    if quien is None:
        return True
    if quien == "vendedor":
        return item["mediacion_nuestra"]
    return item.get("mediacion_iniciada_por") == quien


# Filtro único "Revisión" (pedido de Mario, 2026-12-16), en orden de avance:
# sin_revisar → revisado_incompleto (falta foto o comentario) → completado.
# "revisado" = todos los revisados (incluye completados). Convive con los parámetros
# viejos `revisado` y `completa` (compatibilidad con URLs y pruebas existentes).
REVISIONES = Literal["sin_revisar", "revisado", "revisado_incompleto", "completado"]


def _coincide_revision(item, revision):
    if revision is None:
        return True
    if revision == "sin_revisar":
        return not item["revisado"]
    if revision == "revisado":
        return bool(item["revisado"])
    if revision == "completado":
        return bool(item["completa"])
    return bool(item["revisado"]) and not item["completa"]  # revisado_incompleto


def _en_rango(item, fecha_desde, fecha_hasta):
    return ((fecha_desde is None or (item["creado_ml"] or "")[:10] >= fecha_desde.isoformat())
            and (fecha_hasta is None or bool(item["creado_ml"]) and item["creado_ml"][:10] <= fecha_hasta.isoformat()))


# Fecha de revisión (pedido de Gaby, 2026-12-22): "exportar sólo lo que revisé hoy".
# Es `seguimiento_fecha`, el momento en que se marcó Revisado en el portal; si se
# desmarca y se vuelve a marcar, cuenta el ÚLTIMO cambio (decisión de Mario). El día se
# decide en hora de Monterrey, no en UTC (el PATCH guarda UTC).
def _hoy_monterrey():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("America/Monterrey")).date()


def _fecha_revision_local(item):
    valor = item.get("seguimiento_fecha")
    if not valor:
        return None
    try:
        dt = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)  # el PATCH siempre guarda UTC
    return _fecha_local(dt.isoformat())


def _revisado_en_rango(item, desde, hasta):
    """Sin rango no filtra. Con rango exige Revisado ✓ (un caso desmarcado conserva la
    fecha del desmarcado y NO cuenta) y la fecha local dentro del rango inclusivo."""
    if desde is None and hasta is None:
        return True
    if not item.get("revisado"):
        return False
    revision = _fecha_revision_local(item)
    if revision is None:
        return False
    dia = revision.date()
    return (desde is None or dia >= desde) and (hasta is None or dia <= hasta)


# Filtro "Vencimiento" (pedido de Gaby/Michelle, 2026-12-31): plazo NUESTRO que falta
# atender. Un caso Revisado sale del filtro aunque conserve su fecha en la tabla.
#   hoy = vence hoy (día de Monterrey) y aún no pasa la hora · por_vencer = todos los
#   vigentes, incluidos los de hoy · vencido = ya pasó.
VENCIMIENTOS = Literal["hoy", "por_vencer", "vencido"]


def _coincide_vencimiento(item, vencimiento, ahora):
    if vencimiento is None:
        return True
    limite = _parse_utc(item.get("vencimiento"))
    if limite is None or item.get("revisado"):
        return False
    if vencimiento == "vencido":
        return limite <= ahora
    return limite > ahora and (vencimiento == "por_vencer"
                               or _fecha_local(limite.isoformat()).date() == _fecha_local(ahora.isoformat()).date())


def _resumen(items, revisado_desde=None, revisado_hasta=None):
    """Tarjetas de conteo (2026-12-16): cuántos casos hay en el PERIODO. Universo =
    corte del 7-dic + rango de fechas + cuenta + devolución física; ignora a propósito
    los demás filtros de la tabla (si no, el default "En camino" las dejaría en casi 0).
    `revisadas_rango` (2026-12-22) = revisadas en el rango de revisión sobre ese mismo
    universo; sin rango, las revisadas HOY (Monterrey)."""
    if revisado_desde is None and revisado_hasta is None:
        revisado_desde = revisado_hasta = _hoy_monterrey()
    return {"total": len(items),
            "mediacion": sum(bool(i["mediacion"]) for i in items),
            "mediacion_nuestra": sum(i["mediacion_nuestra"] for i in items),
            "revisadas": sum(bool(i["revisado"]) for i in items),
            "sin_revisar": sum(not i["revisado"] for i in items),
            "completas": sum(bool(i["completa"]) for i in items),
            "incidencia": sum(i["estado_logistico"] == "incidencia" for i in items),
            "incidencia_marcada": sum(i["incidencia_marcada"] for i in items),
            "revisadas_rango": sum(_revisado_en_rango(i, revisado_desde, revisado_hasta) for i in items),
            "revisadas_rango_desde": revisado_desde.isoformat() if revisado_desde else None,
            "revisadas_rango_hasta": revisado_hasta.isoformat() if revisado_hasta else None}


# Pestañas (pedido de Gaby y Michelle, 2026-12-31): "nuestras" = sólo las mediaciones que
# abrió o reabrió RELUVSA/NEREUS (mediacion_nuestra); "todas" = la lista completa. Recorta
# el UNIVERSO, antes de tarjetas, almacenes y filtros, para que tabla y Excel coincidan.
VISTAS = Literal["todas", "nuestras"]


def _otras_por_atender(items, cuenta, ahora):
    """Lo que queda FUERA de "nuestras" y tiene plazo nuestro sin revisar: el aviso evita
    que una pieza venza sólo porque no se ve en la pestaña principal."""
    fuera = [i for i in items if not i["mediacion_nuestra"] and i["devolucion_fisica"]
             and (not cuenta or i["cuenta_ml"] == cuenta)]
    return {"por_vencer": sum(_coincide_vencimiento(i, "por_vencer", ahora) for i in fuera),
            "vencidos": sum(_coincide_vencimiento(i, "vencido", ahora) for i in fuera)}


@router.get("")
def listar(cuenta: Optional[str] = None, almacen: Optional[str] = None,
           mediacion: Optional[bool] = None, revisado: Optional[bool] = None,
           estado_logistico: Literal["en_camino", "entregado_al_vendedor", "todos", "preparacion", "entregado", "incidencia", "cancelado", "desconocido"] = "en_camino",
           fecha_desde: Optional[date] = None, fecha_hasta: Optional[date] = None,
           vencimiento: Optional[VENCIMIENTOS] = None,
           tipo: Optional[Literal["reclamo", "no_entregado"]] = None,
           devolucion_fisica: Literal["si", "no", "todas"] = "si",
           mediacion_por: Optional[Literal["cliente", "vendedor", "mercado_libre"]] = None,
           completa: Optional[Literal["si", "no"]] = None,
           revision: Optional[REVISIONES] = None,
           revisado_desde: Optional[date] = None, revisado_hasta: Optional[date] = None,
           vista: VISTAS = "todas", incidencia_marcada: Optional[bool] = None):
    if fecha_desde and fecha_hasta and fecha_desde > fecha_hasta:
        raise HTTPException(422, "La fecha inicial debe ser anterior a la final")
    if revisado_desde and revisado_hasta and revisado_desde > revisado_hasta:
        raise HTTPException(422, "La fecha inicial de revisión debe ser anterior a la final")
    with get_db() as conn:
        rows = conn.execute("SELECT cuenta_ml, claim_id FROM ml_devoluciones").fetchall()
        all_items = [i for i in (_caso(conn, r["cuenta_ml"], r["claim_id"]) for r in rows) if _desde_corte(i)]
    ahora = datetime.now(timezone.utc)
    otras_por_atender = None
    if vista == "nuestras":
        otras_por_atender = _otras_por_atender(all_items, cuenta, ahora)
        all_items = [i for i in all_items if i["mediacion_nuestra"]]
    almacenes = sorted({a for i in all_items for a in (i["almacen"] or "").split(", ") if a})
    resumen = _resumen([i for i in all_items if (not cuenta or i["cuenta_ml"] == cuenta)
                        and _en_rango(i, fecha_desde, fecha_hasta)
                        and (devolucion_fisica == "todas" or i["devolucion_fisica"] == (devolucion_fisica == "si"))],
                       revisado_desde, revisado_hasta)
    items = all_items
    origen = {"reclamo": "reclamo", "no_entregado": "envio"}.get(tipo)
    items = [i for i in items if (not cuenta or i["cuenta_ml"] == cuenta)
             and (origen is None or i["origen"] == origen)
             and (not almacen or almacen in (i["almacen"] or "").split(", "))
             and (mediacion is None or bool(i["mediacion"]) == mediacion)
             and (revisado is None or bool(i["revisado"]) == revisado)
             and _coincide_mediacion_por(i, mediacion_por)
             and (completa is None or i["completa"] == (completa == "si"))
             and _coincide_revision(i, revision)
             and (incidencia_marcada is None or i["incidencia_marcada"] == incidencia_marcada)
             and _coincide_estado_logistico(i, estado_logistico)
             and _en_rango(i, fecha_desde, fecha_hasta)
             and _revisado_en_rango(i, revisado_desde, revisado_hasta)]
    items = [i for i in items if _coincide_vencimiento(i, vencimiento, ahora)]
    # Sin devolución física (retorno vencido/cancelado, paquete perdido…) se OCULTA por
    # default, no se borra. El contador dice cuántos quedaron fuera por este filtro.
    ocultos_sin_devolucion = (sum(not i["devolucion_fisica"] for i in items)
                              if devolucion_fisica == "si" else 0)
    if devolucion_fisica != "todas":
        items = [i for i in items if i["devolucion_fisica"] == (devolucion_fisica == "si")]
    # Del más urgente (vencidos) al que le faltan más días; luego abiertos en turno de
    # la otra parte; al final revisados, cerrados sin plazo y No entregado.
    items.sort(key=lambda i: clave_urgencia(i, ahora))
    return {"total": len(items), "resumen": resumen, "almacenes": almacenes, "otras_por_atender": otras_por_atender, "ocultos_sin_devolucion": ocultos_sin_devolucion, "sin_revisar": sum(not i["revisado"] for i in items),
            "completas": sum(bool(i["completa"]) for i in items),
            "sin_mediacion": sum(not i["mediacion"] for i in items),
            "logistica_consultada_en": min((i["logistica_consultada_en"] for i in items), default=None)
                if all(i["logistica_consultada_en"] for i in items) else None,
            "items": items}


# ── Exportar a Excel ────────────────────────────────────────────────────────────
# Usa listar() con los MISMOS filtros: el Excel trae los mismos casos y en el mismo
# orden (por urgencia) que la tabla. Sin datos del comprador. 🔴 Es `def`, no
# `async def`: armar el libro en el event loop trabaría todo el portal (§8.API).
_TZ_MTY = None
_ESTADOS_LOG = {"en_camino": "En camino", "preparacion": "Preparación", "entregado": "Entregado",
                "incidencia": "Incidencia", "cancelado": "Cancelado", "desconocido": "Desconocido"}
_RESPONSABLES = {"reluvsa": "Responde RELUVSA", "comprador": "Turno del comprador",
                 "mediador": "Turno de Mercado Libre", "no_identificado": "Responsable no informado"}
_INICIADOR = {"cliente": "Cliente", "mercado_libre": "Mercado Libre", "no_identificado": "No identificado"}
# El valor interno "reluvsa" significa "el vendedor de esa cuenta": la principal es
# RELUVSA y la secundaria NEREUS.
_VENDEDOR = {"principal": "RELUVSA", "secundaria": "NEREUS"}


def _actor_mediacion(item, actor):
    if actor == "reluvsa":
        return _VENDEDOR.get(item.get("cuenta_ml"), "Vendedor")
    return _INICIADOR.get(actor, "No identificado")


_MEDIACION_NUESTRA = {"ml": "Detectada por Mercado Libre", "manual": "Marcada por el equipo",
                      "ambas": "Detectada por Mercado Libre y marcada por el equipo"}
_SUBESTADOS = {"returned": "Devuelto al remitente", "returning_to_sender": "En regreso al remitente",
               "returned_to_hub": "En regreso (en centro de distribución)",
               "returning_to_hub": "En regreso al centro de distribución", "to_be_returned": "Por devolver",
               "return_to_sender": "En regreso al remitente", "returned_to_warehouse": "Devuelto a bodega de ML",
               "returning_to_warehouse": "En regreso a bodega de ML", "damaged": "Dañado", "lost": "Extraviado",
               "stolen": "Robado", "destroyed": "Destruido", "return_failed": "Falló la devolución",
               "pending_recovery": "Pendiente de recuperar", "delayed": "Demorado"}
COLUMNAS_EXCEL = ["Tipo", "Cuenta", "Venta", "Reclamo / envío", "SKU", "Almacén", "Fecha de vencimiento",
                  "Plazo", "Quién debe actuar", "Plazo del comprador / ML", "Albarán", "Fecha albarán", "Estado logístico",
                  "Estado del reclamo", "Devolución", "Mediación", "Mediación iniciada por",
                  "Mediación reabierta por", "Mediación nuestra", "Fecha mediación nuestra",
                  "Revisión", "Fecha de revisión", "Revisado por",
                  "Incidencia", "Comentario", "Completa",
                  "Unidades reclamadas", "Motivo", "Devolución física", "Fecha de solicitud"]


def _fecha_local(valor):
    """ISO de ML → datetime de Monterrey sin zona (Excel no admite zonas)."""
    global _TZ_MTY
    if not valor:
        return None
    try:
        dt = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt
    if _TZ_MTY is None:
        from zoneinfo import ZoneInfo
        _TZ_MTY = ZoneInfo("America/Monterrey")
    return dt.astimezone(_TZ_MTY).replace(tzinfo=None)


def _texto_plazo(item, ahora):
    """Mismo texto que la columna de la pantalla (plazo() en formato.jsx)."""
    if item.get("origen") == "envio":
        return "No entregado: sin reclamo"
    if not item.get("vencimiento"):
        if item.get("estado_ml") == "opened":
            return _RESPONSABLES.get(item.get("plazo_otro_responsable")) or "Abierto: ML no informó fecha"
        return "Plazo atendido en Mercado Libre" if item.get("revision_atendida_en") else "Cerrado: sin acción pendiente"
    if item.get("revisado"):
        return "Revisado"
    limite = datetime.fromisoformat(item["vencimiento"].replace("Z", "+00:00"))
    limite = limite if limite.tzinfo else limite.replace(tzinfo=timezone.utc)
    restante = (limite - ahora).total_seconds()
    minutos = max(1, int(-(-abs(restante) // 60)))
    duracion = (f"{minutos // 1440} d {(minutos % 1440) // 60} h" if minutos >= 1440
                else f"{minutos // 60} h {minutos % 60} min")
    return f"Vencido hace {duracion}" if restante <= 0 else f"Vence en {duracion}"


_FALTANTES = {"revisado": "revisado", "foto": "foto", "comentario": "comentario"}


def _texto_completa(item):
    if item.get("completa"):
        return "Sí"
    return "No: falta " + ", ".join(_FALTANTES.get(f, f) for f in item.get("faltantes") or [])


def _fila_excel(item, ahora):
    es_envio = item.get("origen") == "envio"
    quien = ("Revisar pieza devuelta" if item.get("vencimiento_tipo") == "revision"
             else _RESPONSABLES.get(item.get("vencimiento_responsable") or item.get("plazo_otro_responsable")))
    entregas = [f"Entregado a {'Depósito de Mercado Libre' if e.get('destino') == 'warehouse' else 'Vendedor'}"
                for e in item.get("envios") or [] if e.get("estado_logistico") == "entregado"]
    estado_log = _ESTADOS_LOG.get(item.get("estado_logistico"), "Desconocido")
    devolucion = item.get("estado_devolucion")
    if es_envio:
        devolucion = _SUBESTADOS.get(devolucion, devolucion)
    return [
        "No entregado" if es_envio else "Reclamo",
        "Principal" if item.get("cuenta_ml") == "principal" else "Secundaria",
        item.get("numero_venta"),
        item.get("shipment_id") if es_envio else item.get("claim_id"),
        item.get("sku"),
        item.get("almacen"),
        _fecha_local(item.get("vencimiento")),
        _texto_plazo(item, ahora),
        quien,
        _fecha_local(item.get("plazo_otro")),
        item.get("albaran"),
        item.get("fecha_albaran"),
        " · ".join([estado_log, *entregas]),
        "No aplica" if es_envio else {"opened": "Abierto", "closed": "Cerrado"}.get(item.get("estado_ml"), item.get("estado_ml")),
        devolucion,
        "No aplica" if es_envio else ("Con mediación" if item.get("mediacion") else "Sin mediación"),
        "No aplica" if es_envio else _actor_mediacion(item, item.get("mediacion_iniciada_por")),
        "No aplica" if es_envio else (_actor_mediacion(item, item["mediacion_reabierta_por"])
                                      if item.get("mediacion_reabierta_por") else None),
        "No aplica" if es_envio else _MEDIACION_NUESTRA.get(item.get("mediacion_nuestra_origen"), "No"),
        _fecha_local(item.get("mediacion_nuestra_fecha")),
        "Revisado" if item.get("revisado") else "Sin revisar",
        _fecha_revision_local(item) if item.get("revisado") else None,
        item.get("seguimiento_usuario") if item.get("revisado") else None,
        "Sí" if item.get("incidencia_marcada") else "No",
        item.get("comentario"),
        _texto_completa(item),
        item.get("unidades_reclamadas"),
        item.get("motivo"),
        "Sí" if item.get("devolucion_fisica") else f"No: {item.get('sin_devolucion_motivo') or 'sin detalle'}",
        _fecha_local(item.get("creado_ml")),
    ]


@router.get("/export.xlsx")
def exportar_excel(cuenta: Optional[str] = None, almacen: Optional[str] = None,
                   mediacion: Optional[bool] = None, revisado: Optional[bool] = None,
                   estado_logistico: Literal["en_camino", "entregado_al_vendedor", "todos", "preparacion", "entregado", "incidencia", "cancelado", "desconocido"] = "en_camino",
                   fecha_desde: Optional[date] = None, fecha_hasta: Optional[date] = None,
                   vencimiento: Optional[VENCIMIENTOS] = None,
                   tipo: Optional[Literal["reclamo", "no_entregado"]] = None,
                   devolucion_fisica: Literal["si", "no", "todas"] = "si",
                   mediacion_por: Optional[Literal["cliente", "vendedor", "mercado_libre"]] = None,
                   completa: Optional[Literal["si", "no"]] = None,
                   revision: Optional[REVISIONES] = None,
                   revisado_desde: Optional[date] = None, revisado_hasta: Optional[date] = None,
                   vista: VISTAS = "todas", incidencia_marcada: Optional[bool] = None):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    datos = listar(cuenta=cuenta, almacen=almacen, mediacion=mediacion, revisado=revisado,
                   estado_logistico=estado_logistico, fecha_desde=fecha_desde, fecha_hasta=fecha_hasta,
                   vencimiento=vencimiento, tipo=tipo, devolucion_fisica=devolucion_fisica,
                   mediacion_por=mediacion_por, completa=completa, revision=revision,
                   revisado_desde=revisado_desde, revisado_hasta=revisado_hasta, vista=vista,
                   incidencia_marcada=incidencia_marcada)
    ahora = datetime.now(timezone.utc)
    libro = Workbook()
    hoja = libro.active
    hoja.title = "Devoluciones"
    hoja.append(COLUMNAS_EXCEL)
    for celda in hoja[1]:
        celda.font = Font(bold=True)
        celda.fill = PatternFill("solid", fgColor="FFED00")
    for item in datos["items"]:
        hoja.append(_fila_excel(item, ahora))
    # Columnas de fecha por NOMBRE (con letras fijas se recorren al agregar columnas).
    for nombre in ("Fecha de vencimiento", "Plazo del comprador / ML", "Fecha mediación nuestra", "Fecha de revisión", "Fecha de solicitud"):
        for celda in hoja[get_column_letter(COLUMNAS_EXCEL.index(nombre) + 1)][1:]:
            celda.number_format = "dd/mm/yyyy hh:mm"
    anchos = [13, 11, 20, 16, 18, 18, 18, 30, 24, 24, 14, 14, 30, 16, 20, 15, 20, 20, 26, 22, 12, 18, 26, 12, 40, 30, 10, 34, 40, 18]
    for i, ancho in enumerate(anchos, start=1):
        hoja.column_dimensions[get_column_letter(i)].width = ancho
    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = hoja.dimensions
    buf = io.BytesIO()
    libro.save(buf)
    prefijo = "mediaciones_nuestras" if vista == "nuestras" else "devoluciones"
    nombre = f"{prefijo}_{datetime.now(timezone.utc).date().isoformat()}.xlsx"
    return StreamingResponse(iter([buf.getvalue()]),
                             media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename={nombre}"})


# ── Subsección «Con fotos» (pedido de Mario, 2026-12-16) ────────────────────────
# Un caso entra AUTOMÁTICAMENTE cuando tiene al menos una FOTO activa (JPG/PNG no
# anulada, misma regla que «Completa») subida desde FOTOS_DESDE. Es un universo
# propio: NO aplica el corte de casos del 7-dic (INICIO_VISIBLE) ni los defaults de la
# lista principal (En camino / con devolución física), porque una pieza fotografiada
# casi siempre ya llegó y quedaría escondida. Anular la última foto lo saca solo.
FOTOS_DESDE = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)  # 16-dic, medianoche de Monterrey


def _parse_utc(valor):
    try:
        dt = datetime.fromisoformat(str(valor).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _fotos_por_caso(conn):
    """{(cuenta, claim_id): [fotos activas desde FOTOS_DESDE, de la más reciente a la más vieja]}."""
    fotos = {}
    for r in conn.execute("""SELECT id, cuenta_ml, claim_id, nombre_original, usuario, creado_en
            FROM ml_devolucion_archivos WHERE anulada_en IS NULL AND tipo IN (?, ?)""", TIPOS_FOTO):
        creado = _parse_utc(r["creado_en"])
        if creado is None or creado < FOTOS_DESDE:
            continue
        fotos.setdefault((r["cuenta_ml"], r["claim_id"]), []).append(
            {"id": r["id"], "nombre_original": r["nombre_original"], "usuario": r["usuario"],
             "creado_en": r["creado_en"], "_dt": creado})
    for lista in fotos.values():
        lista.sort(key=lambda f: (f["_dt"], f["id"]), reverse=True)
        for f in lista:
            f.pop("_dt")
    return fotos


def _caso_con_fotos(conn, cuenta, claim_id, fotos):
    item = _caso(conn, cuenta, claim_id)
    es_envio = item.get("origen") == "envio"
    item["fotos"] = fotos
    item["num_fotos"] = len(fotos)
    item["ultima_foto_en"] = fotos[0]["creado_en"]
    item["ultima_foto_por"] = fotos[0]["usuario"]
    unidades = item.get("unidades_reclamadas")
    if unidades is None:
        unidades = sum(p.get("unidades_vendidas") or 0 for p in item["productos"]) or None
    item["unidades"] = unidades
    titulos = [v["titulo"] for v in item["ventas"] if v.get("titulo")] or \
              [p["titulo"] for p in item["productos"] if p.get("titulo")]
    item["titulo"] = " · ".join(dict.fromkeys(titulos)) or None
    item["numero_mediacion"] = item.get("shipment_id") if es_envio else item["claim_id"]
    return item


def _coincide_busqueda(item, q):
    campos = (item.get("claim_id"), item.get("shipment_id"), item.get("numero_venta"),
              item.get("order_id"), item.get("pack_id"), item.get("sku"))
    return any(q in str(c).lower() for c in campos if c)


@router.get("/con-fotos")
def listar_con_fotos(cuenta: Optional[str] = None, almacen: Optional[str] = None,
                     tipo: Optional[Literal["reclamo", "no_entregado"]] = None,
                     motivo: Optional[str] = None, mediacion: Optional[bool] = None,
                     mediacion_por: Optional[Literal["cliente", "vendedor", "mercado_libre"]] = None,
                     revisado: Optional[bool] = None, completa: Optional[Literal["si", "no"]] = None,
                     foto_desde: Optional[date] = None, foto_hasta: Optional[date] = None,
                     q: Optional[str] = None, incidencia_marcada: Optional[bool] = None):
    if foto_desde and foto_hasta and foto_desde > foto_hasta:
        raise HTTPException(422, "La fecha inicial debe ser anterior a la final")
    with get_db() as conn:
        fotos = _fotos_por_caso(conn)
        universo = []
        for (c, claim_id), lista in fotos.items():
            try:
                universo.append(_caso_con_fotos(conn, c, claim_id, lista))
            except HTTPException:
                continue  # foto de un caso que ya no existe: no se muestra
    almacenes = sorted({a for i in universo for a in (i["almacen"] or "").split(", ") if a})
    motivos = sorted({i["motivo"] for i in universo if i.get("motivo")})
    origen = {"reclamo": "reclamo", "no_entregado": "envio"}.get(tipo)
    q = (q or "").strip().lower()

    def dia_foto(item):
        local = _fecha_local(item["ultima_foto_en"])
        return local.date() if local else None

    items = [i for i in universo if (not cuenta or i["cuenta_ml"] == cuenta)
             and (origen is None or i["origen"] == origen)
             and (not almacen or almacen in (i["almacen"] or "").split(", "))
             and (not motivo or i.get("motivo") == motivo)
             and (mediacion is None or bool(i["mediacion"]) == mediacion)
             and _coincide_mediacion_por(i, mediacion_por)
             and (revisado is None or bool(i["revisado"]) == revisado)
             and (completa is None or i["completa"] == (completa == "si"))
             and (incidencia_marcada is None or i["incidencia_marcada"] == incidencia_marcada)
             and (foto_desde is None or (dia_foto(i) is not None and dia_foto(i) >= foto_desde))
             and (foto_hasta is None or (dia_foto(i) is not None and dia_foto(i) <= foto_hasta))
             and (not q or _coincide_busqueda(i, q))]
    items.sort(key=lambda i: (_parse_utc(i["ultima_foto_en"]), i["cuenta_ml"], i["claim_id"]), reverse=True)
    return {"total": len(items), "total_fotos": sum(i["num_fotos"] for i in items),
            "sin_revisar": sum(not i["revisado"] for i in items),
            "completas": sum(bool(i["completa"]) for i in items),
            "almacenes": almacenes, "motivos": motivos, "items": items}


COLUMNAS_EXCEL_FOTOS = ["Cuenta", "Tipo", "# de mediación / envío", "Venta", "SKU", "Título", "Unidades",
                        "Motivo", "Almacén", "Mediación", "Mediación iniciada por",
                        "Mediación reabierta por", "Estado del reclamo", "Estado logístico", "Fotos",
                        "Última foto", "Subida por", "Revisión", "Incidencia", "Comentario", "Completa",
                        "Fecha de solicitud"]


def _fila_excel_fotos(item):
    es_envio = item.get("origen") == "envio"
    return [
        _VENDEDOR.get(item.get("cuenta_ml"), item.get("cuenta_ml")),
        "No entregado" if es_envio else "Reclamo",
        item.get("numero_mediacion"),
        item.get("numero_venta"),
        item.get("sku"),
        item.get("titulo"),
        item.get("unidades"),
        item.get("motivo"),
        item.get("almacen"),
        "No aplica" if es_envio else ("Con mediación" if item.get("mediacion") else "Sin mediación"),
        "No aplica" if es_envio else _actor_mediacion(item, item.get("mediacion_iniciada_por")),
        "No aplica" if es_envio else (_actor_mediacion(item, item["mediacion_reabierta_por"])
                                      if item.get("mediacion_reabierta_por") else None),
        "No aplica" if es_envio else {"opened": "Abierto", "closed": "Cerrado"}.get(item.get("estado_ml"), item.get("estado_ml")),
        _ESTADOS_LOG.get(item.get("estado_logistico"), "Desconocido"),
        item.get("num_fotos"),
        _fecha_local(item.get("ultima_foto_en")),
        item.get("ultima_foto_por"),
        "Revisado" if item.get("revisado") else "Sin revisar",
        "Sí" if item.get("incidencia_marcada") else "No",
        item.get("comentario"),
        _texto_completa(item),
        _fecha_local(item.get("creado_ml")),
    ]


@router.get("/con-fotos/export.xlsx")
def exportar_con_fotos(cuenta: Optional[str] = None, almacen: Optional[str] = None,
                       tipo: Optional[Literal["reclamo", "no_entregado"]] = None,
                       motivo: Optional[str] = None, mediacion: Optional[bool] = None,
                       mediacion_por: Optional[Literal["cliente", "vendedor", "mercado_libre"]] = None,
                       revisado: Optional[bool] = None, completa: Optional[Literal["si", "no"]] = None,
                       foto_desde: Optional[date] = None, foto_hasta: Optional[date] = None,
                       q: Optional[str] = None, incidencia_marcada: Optional[bool] = None):
    """Mismos filtros y mismo orden que la subsección. 🔴 `def`, no `async def` (§8.API)."""
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    datos = listar_con_fotos(cuenta=cuenta, almacen=almacen, tipo=tipo, motivo=motivo,
                             mediacion=mediacion, mediacion_por=mediacion_por, revisado=revisado,
                             completa=completa, foto_desde=foto_desde, foto_hasta=foto_hasta, q=q,
                             incidencia_marcada=incidencia_marcada)
    libro = Workbook()
    hoja = libro.active
    hoja.title = "Con fotos"
    hoja.append(COLUMNAS_EXCEL_FOTOS)
    for celda in hoja[1]:
        celda.font = Font(bold=True)
        celda.fill = PatternFill("solid", fgColor="FFED00")
    for item in datos["items"]:
        hoja.append(_fila_excel_fotos(item))
    for nombre in ("Última foto", "Fecha de solicitud"):
        for celda in hoja[get_column_letter(COLUMNAS_EXCEL_FOTOS.index(nombre) + 1)][1:]:
            celda.number_format = "dd/mm/yyyy hh:mm"
    anchos = [11, 13, 20, 20, 18, 40, 10, 34, 18, 15, 20, 20, 16, 16, 8, 18, 24, 12, 12, 40, 30, 18]
    for i, ancho in enumerate(anchos, start=1):
        hoja.column_dimensions[get_column_letter(i)].width = ancho
    hoja.freeze_panes = "A2"
    hoja.auto_filter.ref = hoja.dimensions
    buf = io.BytesIO()
    libro.save(buf)
    nombre = f"devoluciones_con_fotos_{datetime.now(timezone.utc).date().isoformat()}.xlsx"
    return StreamingResponse(iter([buf.getvalue()]),
                             media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename={nombre}"})


@router.get("/{cuenta}/{claim_id}")
def detalle(cuenta: str, claim_id: str):
    with get_db() as conn:
        item = _caso(conn, cuenta, claim_id)
        item["evidencias"] = [{**dict(r), "es_foto": r["tipo"] in TIPOS_FOTO}
            for r in conn.execute("""SELECT id, nombre_original, tipo, tamano, usuario, creado_en,
            anulada_en, anulada_por, anulada_motivo FROM ml_devolucion_archivos
            WHERE cuenta_ml=? AND claim_id=? ORDER BY id""", (cuenta, claim_id))]
    return item


@router.patch("/{cuenta}/{claim_id}")
def seguimiento(cuenta: str, claim_id: str, payload: Seguimiento, user: UserInfo = Depends(require_admin)):
    if all(v is None for v in (payload.revisado, payload.comentario,
                               payload.mediacion_marcada, payload.incidencia_marcada)):
        raise HTTPException(400, "Indica una marca o un comentario para actualizar")
    comentario = None
    if payload.comentario is not None:
        comentario = payload.comentario.strip()
        if len(comentario) > MAX_COMENTARIO:
            raise HTTPException(400, f"El comentario admite máximo {MAX_COMENTARIO} caracteres")
    ahora = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        actual = _caso(conn, cuenta, claim_id)
        if payload.mediacion_marcada is not None:
            if actual.get("origen") == "envio":
                raise HTTPException(400, "Un caso No entregado no tiene reclamo: la mediación no aplica")
            # Marca interna: NO abre nada en Mercado Libre.
            conn.execute("""UPDATE ml_devoluciones SET mediacion_marcada=?, mediacion_marcada_usuario=?,
                mediacion_marcada_fecha=? WHERE cuenta_ml=? AND claim_id=?""",
                (int(payload.mediacion_marcada), user.email, ahora, cuenta, claim_id))
        if payload.incidencia_marcada is not None:
            # Sólo la marca: no crea registros en `incidencias` (los ven los proveedores).
            conn.execute("""UPDATE ml_devoluciones SET incidencia_marcada=?, incidencia_marcada_usuario=?,
                incidencia_marcada_fecha=? WHERE cuenta_ml=? AND claim_id=?""",
                (int(payload.incidencia_marcada), user.email, ahora, cuenta, claim_id))
        if payload.revisado is not None:
            conn.execute("""UPDATE ml_devoluciones SET revisado=?, seguimiento_usuario=?, seguimiento_fecha=?
                WHERE cuenta_ml=? AND claim_id=?""",
                (int(payload.revisado), user.email, ahora, cuenta, claim_id))
        if payload.comentario is not None:
            # Un solo comentario, editable: se reescribe. Vacío = sin comentario (NULL).
            conn.execute("""UPDATE ml_devoluciones SET comentario=?, comentario_usuario=?, comentario_fecha=?
                WHERE cuenta_ml=? AND claim_id=?""",
                (comentario or None, user.email, ahora, cuenta, claim_id))
        return _caso(conn, cuenta, claim_id)


@router.post("/{cuenta}/{claim_id}/evidencias")
async def subir_evidencia(cuenta: str, claim_id: str, file: UploadFile = File(...),
                         user: UserInfo = Depends(require_admin)):
    with get_db() as conn:
        _caso(conn, cuenta, claim_id)
        count = conn.execute("""SELECT COUNT(*) FROM ml_devolucion_archivos
            WHERE cuenta_ml=? AND claim_id=? AND anulada_en IS NULL""", (cuenta, claim_id)).fetchone()[0]
        if count >= 10:
            raise HTTPException(400, "Máximo 10 archivos por devolución")
    content = await file.read(MAX_FILE + 1)
    if len(content) > MAX_FILE:
        raise HTTPException(413, "Máximo 10 MB por archivo")
    detected = next((value for magic, value in TIPOS.items() if content.startswith(magic)), None)
    valid = detected and (
        (detected[0] == "image/jpeg" and content.endswith(b"\xff\xd9")) or
        (detected[0] == "image/png" and b"IEND" in content[-32:]) or
        (detected[0] == "application/pdf" and b"%%EOF" in content[-1024:])
    )
    if not valid:
        raise HTTPException(400, "Se admiten JPG, PNG y PDF válidos")
    mime, extension = detected
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    server_name = uuid.uuid4().hex + extension
    target = EVIDENCE_DIR / server_name
    nombre_original = Path((file.filename or "evidencia").replace("\\", "/")).name
    nombre_original = "".join(char for char in nombre_original if char.isprintable())[:200] or "evidencia"
    try:
        target.write_bytes(content)
        with get_db() as conn:
            conn.execute("""INSERT INTO ml_devolucion_archivos
                (cuenta_ml, claim_id, nombre_original, nombre_servidor, tipo, tamano, usuario, creado_en)
                VALUES (?,?,?,?,?,?,?,?)""",
                (cuenta, claim_id, nombre_original, server_name,
                 mime, len(content), user.email, datetime.now(timezone.utc).isoformat()))
    except sqlite3.IntegrityError:
        target.unlink(missing_ok=True)
        raise HTTPException(400, "Máximo 10 archivos por devolución")
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return {"ok": True}


@router.patch("/{cuenta}/{claim_id}/evidencias/{archivo_id}")
def anular_evidencia(cuenta: str, claim_id: str, archivo_id: int, payload: AnulacionEvidencia,
                     user: UserInfo = Depends(require_admin)):
    """Una evidencia subida por error NO se borra: se anula (con motivo) o se restaura.
    El archivo se conserva y sigue descargable; anulada no cuenta como foto ni ocupa cupo."""
    motivo = (payload.motivo or "").strip()
    if payload.anulada and not motivo:
        raise HTTPException(400, "Indica el motivo para anular la evidencia")
    if len(motivo) > MAX_MOTIVO_ANULACION:
        raise HTTPException(400, f"El motivo admite máximo {MAX_MOTIVO_ANULACION} caracteres")
    with get_db() as conn:
        _caso(conn, cuenta, claim_id)
        row = conn.execute("""SELECT anulada_en FROM ml_devolucion_archivos
            WHERE id=? AND cuenta_ml=? AND claim_id=?""", (archivo_id, cuenta, claim_id)).fetchone()
        if not row:
            raise HTTPException(404, "Archivo no encontrado")
        try:
            if payload.anulada:
                conn.execute("""UPDATE ml_devolucion_archivos SET anulada_en=?, anulada_por=?, anulada_motivo=?
                    WHERE id=?""", (datetime.now(timezone.utc).isoformat(), user.email, motivo, archivo_id))
            elif row["anulada_en"]:
                conn.execute("""UPDATE ml_devolucion_archivos SET anulada_en=NULL, anulada_por=NULL,
                    anulada_motivo=NULL WHERE id=?""", (archivo_id,))
        except sqlite3.IntegrityError:
            raise HTTPException(400, "Máximo 10 archivos por devolución")
    return detalle(cuenta, claim_id)


@router.get("/{cuenta}/{claim_id}/evidencias/{archivo_id}")
def descargar_evidencia(cuenta: str, claim_id: str, archivo_id: int):
    with get_db() as conn:
        row = conn.execute("""SELECT nombre_servidor, nombre_original, tipo FROM ml_devolucion_archivos
            WHERE id=? AND cuenta_ml=? AND claim_id=?""", (archivo_id, cuenta, claim_id)).fetchone()
    if not row:
        raise HTTPException(404, "Archivo no encontrado")
    target = EVIDENCE_DIR / row["nombre_servidor"]
    if not target.is_file():
        raise HTTPException(404, "Archivo no disponible")
    return FileResponse(target, media_type=row["tipo"], filename=row["nombre_original"])
