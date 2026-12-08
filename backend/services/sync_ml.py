"""
Job de sincronización con la API de Mercado Libre (sustituye los Excels de
Ventas ML y Detalle de colecta que ML retiró).

Todo el tráfico de red sale por services.ml_client (SOLO GET — app de lectura).
Este módulo solo ORQUESTA: pide órdenes/envíos y hace upserts en las MISMAS
tablas y con la MISMA semántica que los parsers de Excel:
- ventas_ml por num_venta (no toca `albaran`; no pisa `comprador` con NULL).
- envios_colecta por num_envio, RESPETANDO lugar_override (regla de Gaby).
- El cruce venta↔envío por API es DIRECTO (order.shipping.id) → confianza 1.0;
  resolver_cruce_ventas queda para los datos legacy del Excel.
- Al final: recruzar_conceptos_sin_match (cruce retroactivo de facturas).

Estrategia (skill mercadolibre-api §9):
- backfill: 12 meses de /orders/search por VENTANAS de 15 días (date_created),
  de la más antigua a la más reciente; el offset interno por ventana queda chico
  (no dependemos del tope de offset no documentado de ML) y cursor_fecha avanza
  monótono → checkpoint reanudable (re-procesar una ventana parcial es inocuo
  porque todo es upsert).
- incremental: order.date_last_updated.from = ultima_sync - 5 min de solape.
  ultima_sync solo avanza si la corrida termina 'completado' (sin huecos).

Corre en un thread daemon propio (el backfill puede durar mucho más que un
request). Las llamadas a la API se hacen SIN conexión de BD abierta; los upserts
van en una transacción corta por página (WAL: los lectores no se bloquean).
"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple

from database import get_db
from services import ml_client, neto_ml
from services.matcher import recruzar_conceptos_sin_match
from services.parser_colecta import LUGAR_A_BODEGA, _resolver_proveedor, resolver_cruce_ventas

VENTANA_DIAS = 15
BACKFILL_DIAS = 365          # la API solo da 12 meses de órdenes hacia atrás
MARGEN_SOLAPE_MIN = 5
LIMIT = 50
HEARTBEAT_MUERTO_MIN = 10
OFFSET_TOPE = 10000          # tope de seguridad por ventana (no debería alcanzarse)
API_LOG_RETENCION_DIAS = 30
# ml_notificaciones es un buzón de alto volumen (~15k webhooks/día en la cuenta real,
# incluyendo los hasta 8 reintentos que ML hace por notificación). Sin poda crecería
# ~3 GB/año y llenaría el volumen de Railway (5 GB, compartido con la BD y los
# PDF/XML de facturas). Solo se podan las YA procesadas: el dato de negocio vive en
# ventas_ml/envios_colecta, aquí queda únicamente el aviso ya consumido.
NOTIF_RETENCION_DIAS = 30

# Re-consulta diaria del "Total (MXN)" (services/neto_ml.py): ventas de los
# últimos N días, porque el cargo de envío llega a facturación DESPUÉS de la venta.
NETO_REVISION_DIAS = 10
NETO_REVISION_HORAS = 24

# Sync automática (scheduler de fondo). Sin esto, las ventas solo entran si
# alguien aprieta "Sincronizar ahora" en el portal.
SYNC_AUTO_MINUTOS_DEFAULT = 30
SYNC_AUTO_MIN_MINUTOS = 5      # piso de seguridad: no martillar la API de ML
SYNC_AUTO_MAX_MINUTOS = 1440   # techo: 1 día
# Cada cuánto despierta el hilo a revisar si toca sincronizar. Corto a propósito:
# así un cambio de intervalo desde la config surte efecto sin reiniciar la app.
SCHEDULER_TICK_SEG = 60

# Zona horaria de México (sin DST desde 2022): las fechas del Excel eran hora
# local naive; convertimos las fechas ISO de la API a lo mismo para que el cruce
# fecha+título legacy (±5 min) siga funcionando con datos mixtos.
TZ_MX = timezone(timedelta(hours=-6))

ESTADO_MAP = {
    "paid": "Pagado",
    "confirmed": "Confirmada",
    "payment_required": "Pago pendiente",
    "payment_in_process": "Pago en proceso",
    "partially_paid": "Pago parcial",
    "cancelled": "Cancelada",
    "invalid": "Inválida",
}

_sync_lock = threading.Lock()
_scheduler_lock = threading.Lock()
_scheduler_hilo = None


class SyncEnCurso(Exception):
    """Ya hay una sincronización corriendo (heartbeat fresco)."""

    def __init__(self, run: dict):
        self.run = run
        super().__init__("Ya hay una sincronización en curso")


# ---------------------------------------------------------------------------
# Config clave-valor
# ---------------------------------------------------------------------------

def get_config(conn, clave: str, cuenta_ml: str = "principal") -> Optional[str]:
    if cuenta_ml != "principal":
        row = conn.execute("SELECT valor FROM ml_config_cuentas WHERE cuenta_ml=? AND clave=?", (cuenta_ml, clave)).fetchone()
        return row["valor"] if row else None
    row = conn.execute("SELECT valor FROM ml_config WHERE clave = ?", (clave,)).fetchone()
    return row["valor"] if row else None


def set_config(conn, clave: str, valor: Optional[str], cuenta_ml: str = "principal") -> None:
    if cuenta_ml != "principal":
        conn.execute("""INSERT INTO ml_config_cuentas (cuenta_ml, clave, valor, actualizado_en) VALUES (?, ?, ?, ?)
            ON CONFLICT(cuenta_ml, clave) DO UPDATE SET valor=excluded.valor, actualizado_en=excluded.actualizado_en""",
            (cuenta_ml, clave, valor, datetime.utcnow().isoformat(timespec="seconds")))
        return
    conn.execute(
        """INSERT INTO ml_config (clave, valor, actualizado_en) VALUES (?, ?, ?)
           ON CONFLICT(clave) DO UPDATE SET valor=excluded.valor, actualizado_en=excluded.actualizado_en""",
        (clave, valor, datetime.utcnow().isoformat(timespec="seconds")),
    )


# ---------------------------------------------------------------------------
# Bootstrap post-conexión: identidad del seller + catálogo de depósitos
# ---------------------------------------------------------------------------

def _bootstrap_post_conexion(cuenta_ml: str = "principal") -> dict:
    """GET /users/me (identidad + tags multi-origen) y catálogo de depósitos.
    Lo llama el callback OAuth y el inicio de cada sync (idempotente)."""
    me = ml_client.get("/users/me", cuenta_ml=cuenta_ml)
    seller_id = str(me["id"])
    nickname = me.get("nickname")
    tags = me.get("tags") or []

    with get_db() as conn:
        set_config(conn, "seller_id", seller_id, cuenta_ml)
        set_config(conn, "nickname", nickname, cuenta_ml)
        set_config(conn, "tags_json", json.dumps(tags), cuenta_ml)
        conn.execute("UPDATE ml_cuentas SET seller_id=?, nickname=?, actualizado_en=? WHERE clave=?",
                     (seller_id, nickname, datetime.utcnow().isoformat(timespec="seconds"), cuenta_ml))

    stores_count = _sincronizar_stores(seller_id, cuenta_ml)
    return {
        "seller_id": seller_id,
        "nickname": nickname,
        "multiorigen": {
            "warehouse_management": "warehouse_management" in tags,
            "multiwarehouse": "multiwarehouse" in tags,
        },
        "stores": stores_count,
    }


def _sincronizar_stores(seller_id: str, cuenta_ml: str = "principal") -> int:
    """Catálogo de depósitos → ml_stores. description = lo que el Excel mostraba
    en 'Depósito' (MATRIZ/KIM/CAUPLAS/VAZLO/AG/KG/DIFIRSA)."""
    try:
        data = ml_client.get(f"/users/{seller_id}/stores/search", params={"tags": "stock_location"}, cuenta_ml=cuenta_ml)
    except ml_client.MLError:
        # Cuenta sin multi-origen o permiso pendiente: no es fatal, el lugar
        # saldrá del shipment.origin en el sync.
        return 0

    resultados = data.get("results") or []
    ahora = datetime.utcnow().isoformat(timespec="seconds")
    with get_db() as conn:
        for st in resultados:
            desc = (st.get("description") or "").strip()
            codigo = LUGAR_A_BODEGA.get(desc.upper())
            conn.execute(
                """INSERT INTO ml_stores (store_id, description, network_node_id, codigo_bodega, raw_json, actualizado_en)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(store_id) DO UPDATE SET
                       description=excluded.description, network_node_id=excluded.network_node_id,
                       codigo_bodega=excluded.codigo_bodega, raw_json=excluded.raw_json,
                       actualizado_en=excluded.actualizado_en""",
                (
                    str(st.get("id")),
                    desc or None,
                    str(st.get("network_node_id")) if st.get("network_node_id") is not None else None,
                    codigo,
                    json.dumps(st),
                    ahora,
                ),
            )
            conn.execute("""INSERT INTO ml_deposito_proveedor (cuenta_ml, store_id, description, network_node_id, proveedor_id, actualizado_en)
                 VALUES (?, ?, ?, ?, (SELECT id FROM proveedores WHERE codigo_bodega=?), ?)
                 ON CONFLICT(cuenta_ml, store_id) DO UPDATE SET description=excluded.description,
                 network_node_id=excluded.network_node_id, actualizado_en=excluded.actualizado_en""",
                 (cuenta_ml, str(st.get("id")), desc or None,
                  str(st.get("network_node_id")) if st.get("network_node_id") is not None else None, codigo, ahora))
    return len(resultados)


def _cargar_stores(conn, cuenta_ml: str = "principal") -> dict:
    """{'por_store': {store_id: description}, 'por_node': {node_id: description}}"""
    por_store, por_node = {}, {}
    tabla = "ml_stores" if cuenta_ml == "principal" else "ml_deposito_proveedor"
    for r in conn.execute(f"SELECT store_id, description, network_node_id FROM {tabla}" +
                          (" WHERE cuenta_ml=?" if cuenta_ml != "principal" else ""),
                          (cuenta_ml,) if cuenta_ml != "principal" else ()).fetchall():
        if r["store_id"]:
            por_store[r["store_id"]] = r["description"]
        if r["network_node_id"]:
            por_node[r["network_node_id"]] = r["description"]
    return {"por_store": por_store, "por_node": por_node}


# ---------------------------------------------------------------------------
# Arranque / control de corridas
# ---------------------------------------------------------------------------

def iniciar_sync(tipo: str = "incremental", cuenta_ml: str = "principal") -> dict:
    """Valida precondiciones, registra la corrida y la lanza en un thread daemon.
    Lanza SyncEnCurso si ya hay una corriendo con heartbeat fresco."""
    if tipo not in ("incremental", "backfill"):
        raise ValueError(f"tipo de sync inválido: {tipo}")
    if not ml_client.hay_conexion(cuenta_ml):
        raise ml_client.MLNoConectado("No hay cuenta de ML conectada")

    ahora = datetime.utcnow()
    with get_db() as conn:
        viva = conn.execute(
            "SELECT * FROM ml_sync_runs WHERE cuenta_ml=? AND estado='en_curso' ORDER BY id DESC LIMIT 1", (cuenta_ml,)
        ).fetchone()
        if viva:
            try:
                heartbeat = datetime.fromisoformat(viva["actualizado_en"])
            except (ValueError, TypeError):
                heartbeat = None
            if heartbeat and (ahora - heartbeat) < timedelta(minutes=HEARTBEAT_MUERTO_MIN):
                raise SyncEnCurso(dict(viva))
            # Corrida muerta (deploy/crash a la mitad): se marca y se permite otra.
            conn.execute(
                "UPDATE ml_sync_runs SET estado='abortado', terminado_en=? WHERE id=?",
                (ahora.isoformat(timespec="seconds"), viva["id"]),
            )

        # Sin ultima_sync (nunca se ha sincronizado) el incremental no tiene punto
        # de partida: degrada a backfill.
        if tipo == "incremental" and not get_config(conn, "ultima_sync", cuenta_ml):
            tipo = "backfill"

    if not _sync_lock.acquire(blocking=False):
        with get_db() as conn:
            viva = conn.execute(
                "SELECT * FROM ml_sync_runs WHERE estado='en_curso' ORDER BY id DESC LIMIT 1"
            ).fetchone()
        raise SyncEnCurso(dict(viva) if viva else {})

    try:
        with get_db() as conn:
            cur = conn.execute(
                """INSERT INTO ml_sync_runs (tipo, estado, iniciado_en, actualizado_en, cuenta_ml)
                   VALUES (?, 'en_curso', ?, ?, ?)""",
                (tipo, ahora.isoformat(timespec="seconds"), ahora.isoformat(timespec="seconds"), cuenta_ml),
            )
            run_id = cur.lastrowid
    except Exception:
        _sync_lock.release()
        raise

    hilo = threading.Thread(target=_ejecutar_sync, args=(run_id, tipo, cuenta_ml), daemon=True)
    hilo.start()
    return {"run_id": run_id, "tipo": tipo, "cuenta_ml": cuenta_ml}


def _ejecutar_sync(run_id: int, tipo: str, cuenta_ml: str = "principal") -> None:
    """Cuerpo del thread. Libera el lock SIEMPRE y nunca deja la run en_curso."""
    try:
        boot = _bootstrap_post_conexion(cuenta_ml)
        seller_id = boot["seller_id"]
        inicio = datetime.utcnow()
        stats = {"ordenes_vistas": 0, "ventas_upsert": 0, "envios_upsert": 0,
                 "errores": 0, "detalle_errores": []}

        if tipo == "backfill":
            _run_backfill(run_id, seller_id, inicio, stats, cuenta_ml)
        else:
            _run_incremental(run_id, seller_id, inicio, stats, cuenta_ml)
    except Exception as e:
        with get_db() as conn:
            conn.execute(
                "UPDATE ml_sync_runs SET estado='error', detalle=?, terminado_en=?, actualizado_en=? WHERE id=?",
                (f"{type(e).__name__}: {e}",
                 datetime.utcnow().isoformat(timespec="seconds"),
                 datetime.utcnow().isoformat(timespec="seconds"),
                 run_id),
            )
    finally:
        _sync_lock.release()


def _run_backfill(run_id: int, seller_id: str, inicio: datetime, stats: dict, cuenta_ml: str = "principal") -> None:
    # La segunda cuenta inicia deliberadamente con cinco días; principal conserva
    # su histórico vigente de 12 meses.
    desde = inicio - timedelta(days=5 if cuenta_ml == "secundaria" else BACKFILL_DIAS)
    with get_db() as conn:
        # Reanudar desde el checkpoint de un backfill previo que no terminó.
        prev = conn.execute(
            """SELECT cursor_fecha FROM ml_sync_runs
               WHERE cuenta_ml=? AND tipo='backfill' AND estado IN ('abortado','error') AND cursor_fecha IS NOT NULL
               ORDER BY id DESC LIMIT 1"""
        , (cuenta_ml,)).fetchone()
        if prev and prev["cursor_fecha"]:
            try:
                desde = max(desde, datetime.fromisoformat(prev["cursor_fecha"]))
            except (ValueError, TypeError):
                pass
        conn.execute(
            "UPDATE ml_sync_runs SET ventana_desde=?, ventana_hasta=? WHERE id=?",
            (desde.isoformat(timespec="seconds"), inicio.isoformat(timespec="seconds"), run_id),
        )

    w0 = desde
    while w0 < inicio:
        w1 = min(w0 + timedelta(days=VENTANA_DIAS), inicio)
        _procesar_filtro(run_id, seller_id, {
            "order.date_created.from": _iso_ml(w0),
            "order.date_created.to": _iso_ml(w1),
        }, stats, cuenta_ml)
        with get_db() as conn:
            conn.execute(
                "UPDATE ml_sync_runs SET cursor_fecha=?, actualizado_en=? WHERE id=?",
                (w1.isoformat(timespec="seconds"),
                 datetime.utcnow().isoformat(timespec="seconds"), run_id),
            )
        w0 = w1

    _finalizar(run_id, inicio, stats, cuenta_ml)


def _run_incremental(run_id: int, seller_id: str, inicio: datetime, stats: dict, cuenta_ml: str = "principal") -> None:
    with get_db() as conn:
        ultima = get_config(conn, "ultima_sync", cuenta_ml)
    desde = datetime.fromisoformat(ultima) - timedelta(minutes=MARGEN_SOLAPE_MIN)
    with get_db() as conn:
        conn.execute(
            "UPDATE ml_sync_runs SET ventana_desde=?, ventana_hasta=? WHERE id=?",
            (desde.isoformat(timespec="seconds"), inicio.isoformat(timespec="seconds"), run_id),
        )
    _procesar_filtro(run_id, seller_id, {
        "order.date_last_updated.from": _iso_ml(desde),
    }, stats, cuenta_ml)
    _revisar_netos_recientes(run_id, seller_id, inicio, stats, cuenta_ml)
    _finalizar(run_id, inicio, stats, cuenta_ml)


def _revisar_netos_recientes(run_id: int, seller_id: str, inicio: datetime, stats: dict, cuenta_ml: str = "principal") -> None:
    """Una vez al día: re-consulta en facturación las ventas de los últimos
    NETO_REVISION_DIAS. ML publica el cargo de envío (CXD) horas después de la
    venta y eso NO siempre cambia la orden, así que el incremental no la vuelve a
    traer. Sin esto, la venta se quedaría con el Total sin el envío restado
    (el caso 326.05 vs 270.05 de Gaby, 2026-12-07).

    Nunca tumba la corrida: un error queda anotado y se reintenta al día siguiente."""
    try:
        with get_db() as conn:
            ultima = get_config(conn, "neto_ultima_revision", cuenta_ml)
        try:
            if ultima and inicio - datetime.fromisoformat(ultima) < timedelta(hours=NETO_REVISION_HORAS):
                return
        except (ValueError, TypeError):
            pass
        desde = (inicio - timedelta(days=NETO_REVISION_DIAS)).strftime("%Y-%m-%d")
        with get_db() as conn:
            filas = neto_ml.ventas_a_recalcular(conn, cuenta_ml, desde, incluir_canceladas=False)
        def _latido():
            with get_db() as conn:
                _tocar_run(conn, run_id, stats)
        res = neto_ml.recalcular_netos(filas, cuenta_ml, seller_id, traer_orden=False, aplicar=True,
                                       al_terminar_lote=_latido)
        if res["errores"]:
            _anotar_error(stats, f"revisión de netos: {res['errores']} con error; "
                                 f"{(res['detalle_errores'] or [''])[-1]}")
        with get_db() as conn:
            set_config(conn, "neto_ultima_revision", inicio.isoformat(timespec="seconds"), cuenta_ml)
    except Exception as e:
        _anotar_error(stats, f"revisión de netos: {type(e).__name__}: {e}")


# ---------------------------------------------------------------------------
# Núcleo: traer órdenes por filtro y upsertearlas
# ---------------------------------------------------------------------------

def _iso_ml(dt: datetime) -> str:
    """Formato de fecha que aceptan los filtros de /orders/search."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000-00:00")


def _procesar_filtro(run_id: int, seller_id: str, filtro: dict, stats: dict, cuenta_ml: str = "principal") -> None:
    """Pagina /orders/search con un filtro dado y upsertea cada orden.
    Las llamadas a la API van SIN conexión de BD abierta; los upserts de cada
    página se hacen juntos en una transacción corta."""
    offset = 0
    while True:
        params = {"seller": seller_id, "limit": LIMIT, "offset": offset, "sort": "date_asc"}
        params.update(filtro)
        page = ml_client.get("/orders/search", params=params, cuenta_ml=cuenta_ml)
        results = page.get("results") or []

        # La facturación de la página entera en UNA llamada (lotes de 50). Si falla,
        # el neto de la página queda sin escribir (se conserva el anterior), pero
        # ventas y envíos se guardan igual: son el dato de negocio.
        billing_pagina = None
        if results:
            try:
                billing_pagina = neto_ml.traer_billing([o.get("id") for o in results], cuenta_ml)
            except Exception as e:
                _anotar_error(stats, f"facturación de la página: {type(e).__name__}: {e}")

        # 1) Traer de la API todo lo de esta página (sin BD abierta).
        paquete = []  # (order, ship, sla, (total_neto, fuente))
        for order in results:
            stats["ordenes_vistas"] += 1
            try:
                # El neto va en su PROPIO try: es un dato de reporte, y un fallo suyo
                # NO debe costar la venta ni el envío de esta orden.
                neto = (None, None)
                if billing_pagina is not None:
                    try:
                        neto = neto_ml.neto_de_orden(order, billing_pagina.get(str(order.get("id"))),
                                                     seller_id, cuenta_ml)
                    except Exception as e:
                        _anotar_error(stats, f"neto orden {order.get('id')}: {type(e).__name__}: {e}")
                paquete.append((order,) + _traer_envio(order, cuenta_ml) + (neto,))
            except Exception as e:
                _anotar_error(stats, f"orden {order.get('id')}: {type(e).__name__}: {e}")

        # 2) Upsert de la página completa en una transacción corta.
        with get_db() as conn:
            stores = _cargar_stores(conn, cuenta_ml)
            for order, ship, sla, neto in paquete:
                try:
                    _procesar_orden(conn, order, ship, sla, stores, stats, neto, cuenta_ml)
                except Exception as e:
                    _anotar_error(stats, f"upsert orden {order.get('id')}: {type(e).__name__}: {e}")
            _tocar_run(conn, run_id, stats)

        total = (page.get("paging") or {}).get("total") or 0
        offset += LIMIT
        if not results or offset >= total:
            break
        if offset > OFFSET_TOPE:
            _anotar_error(stats, f"ventana con paginación excesiva (offset>{OFFSET_TOPE}); se truncó: {filtro}")
            break


def _traer_envio(order: dict, cuenta_ml: str = "principal") -> Tuple[Optional[dict], Optional[dict]]:
    """(shipment, sla) de una orden — o (None, None) si no tiene envío."""
    ship_id = (order.get("shipping") or {}).get("id")
    if not ship_id:
        return None, None
    ship = ml_client.get(f"/orders/{order['id']}/shipments", cuenta_ml=cuenta_ml)
    # 🔴 El SLA es un dato SECUNDARIO: un fallo suyo NO puede costar la venta ni el
    # envío (mismo criterio que el neto). ML responde 403 al /sla de algunos envíos
    # (~110-190 al día, medido 2026-12-08) y antes eso descartaba la orden completa:
    # ≥513 ventas faltaban en el portal. sla=None conserva el cumplio_sla existente.
    # Los errores de la CUENTA (token, conexión) sí se propagan: no son del envío.
    try:
        sla = ml_client.get_opcional(f"/shipments/{ship_id}/sla", cuenta_ml=cuenta_ml)
    except (ml_client.MLTokenInvalido, ml_client.MLNoConectado,
            ml_client.MLNoConfigurado, ml_client.MLEscrituraProhibida):
        raise
    except ml_client.MLError:
        sla = None
    return ship, sla


def _anotar_error(stats: dict, msg: str) -> None:
    stats["errores"] += 1
    stats["detalle_errores"] = (stats.get("detalle_errores") or [])[-4:] + [msg]


def _tocar_run(conn, run_id: int, stats: dict) -> None:
    """Heartbeat + contadores (se toca en cada página)."""
    conn.execute(
        """UPDATE ml_sync_runs SET ordenes_vistas=?, ventas_upsert=?, envios_upsert=?,
                                   errores=?, detalle=?, actualizado_en=?
           WHERE id=?""",
        (stats["ordenes_vistas"], stats["ventas_upsert"], stats["envios_upsert"],
         stats["errores"], json.dumps(stats.get("detalle_errores") or []),
         datetime.utcnow().isoformat(timespec="seconds"), run_id),
    )


# ---------------------------------------------------------------------------
# Mapeo y upserts (misma semántica que los parsers de Excel)
# ---------------------------------------------------------------------------

def _fecha_api(iso: Optional[str]) -> Optional[datetime]:
    """ISO de la API (con offset) → datetime naive en hora de México, igual que
    guardaban los parsers de Excel (para que el cruce legacy ±5 min siga vivo)."""
    if not iso:
        return None
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(TZ_MX).replace(tzinfo=None)
    return dt


def _mapear_estado(order: dict) -> Optional[str]:
    tags = order.get("tags") or []
    if "delivered" in tags:
        return "Entregado"
    status = order.get("status")
    return ESTADO_MAP.get(status, status)


def _procesar_orden(conn, order: dict, ship: Optional[dict], sla: Optional[dict],
                    stores: dict, stats: dict, neto: Optional[tuple] = None, cuenta_ml: str = "principal") -> None:
    receiver_name = None
    if ship:
        receiver_name = ((ship.get("receiver_address") or {}).get("receiver_name")
                         or (ship.get("destination") or {}).get("receiver_name"))

    _upsert_venta_api(conn, order, stores, receiver_name, neto, cuenta_ml)
    stats["ventas_upsert"] += 1

    if ship and ship.get("id"):
        _upsert_envio_api(conn, order, ship, sla, stores, cuenta_ml)
        stats["envios_upsert"] += 1


def _deposito_de_orden(order: dict, stores: dict) -> Optional[str]:
    """Columna 'Depósito' del Excel = store de origen del stock (multi-origen)."""
    for item in order.get("order_items") or []:
        store_id = ((item.get("stock") or {}).get("store_id"))
        if store_id is not None and str(store_id) in stores["por_store"]:
            return stores["por_store"][str(store_id)]
    return None


def _upsert_venta_api(conn, order: dict, stores: dict, receiver_name: Optional[str],
                      neto: Optional[tuple] = None, cuenta_ml: str = "principal") -> None:
    """Upsert en ventas_ml con la misma semántica que parser_ventas_ml: UPDATE si
    existe / INSERT si no. NO toca `albaran` (viene del Excel de Gaby) y NO pisa
    `comprador` con NULL (COALESCE: la API enmascara datos tarde o temprano).

    `neto` = (total_neto, fuente) de services/neto_ml.py. (None, None) conserva el
    valor anterior: un fallo de facturación nunca borra un neto bueno."""
    total_neto, neto_fuente = neto if neto else (None, None)
    neto_revisado = datetime.utcnow().isoformat(timespec="seconds") if total_neto is not None else None
    num_venta_origen = str(order["id"])
    num_venta = num_venta_origen if cuenta_ml == "principal" else f"{cuenta_ml}::{num_venta_origen}"
    items = order.get("order_items") or []
    primero = (items[0].get("item") or {}) if items else {}
    sku = primero.get("seller_sku") or primero.get("seller_custom_field")
    titulo = primero.get("title")
    unidades = sum(int(i.get("quantity") or 0) for i in items) or None
    fecha_creacion = _fecha_api(order.get("date_created"))
    fecha_cierre = _fecha_api(order.get("date_closed"))
    fecha_efectiva = fecha_cierre or fecha_creacion
    estado = _mapear_estado(order)
    total = order.get("total_amount")
    deposito = _deposito_de_orden(order, stores)
    # El número que ML le muestra a Gaby en SU portal. Sólo viene en ventas de
    # carrito (~la mitad); en el resto ML muestra el propio order.id.
    pack_id = str(order["pack_id"]) if order.get("pack_id") else None

    existe = conn.execute(
        "SELECT num_venta, fecha_creacion_ml FROM ventas_ml WHERE cuenta_ml=? AND num_venta_origen=?", (cuenta_ml, num_venta_origen)
    ).fetchone()
    if existe:
        conn.execute(
            """UPDATE ventas_ml SET sku=?, deposito=COALESCE(?, deposito),
                                    fecha_venta=CASE
                                        WHEN fecha_creacion_ml IS NULL THEN fecha_venta
                                        ELSE COALESCE(?, fecha_venta)
                                    END,
                                    fecha_creacion_ml=CASE
                                        WHEN fecha_creacion_ml IS NULL THEN NULL
                                        ELSE COALESCE(?, fecha_creacion_ml)
                                    END,
                                    estado=?,
                                    titulo=?, unidades=?, total=?, comprador=COALESCE(?, comprador),
                                    pack_id=COALESCE(?, pack_id),
                                    total_neto=COALESCE(?, total_neto),
                                    total_neto_fuente=COALESCE(?, total_neto_fuente),
                                    total_neto_revisado_en=COALESCE(?, total_neto_revisado_en)
               WHERE cuenta_ml=? AND num_venta_origen=?""",
            (sku, deposito, fecha_efectiva, fecha_creacion, estado, titulo, unidades, total, receiver_name,
             pack_id, total_neto, neto_fuente, neto_revisado, cuenta_ml, num_venta_origen),
        )
    else:
        conn.execute(
            """INSERT INTO ventas_ml (num_venta, num_venta_origen, cuenta_ml, sku, deposito, fecha_venta, fecha_creacion_ml,
                                      estado, titulo, unidades, total, comprador, pack_id, total_neto,
                                      total_neto_fuente, total_neto_revisado_en)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (num_venta, num_venta_origen, cuenta_ml, sku, deposito, fecha_efectiva, fecha_creacion, estado, titulo, unidades, total, receiver_name,
             pack_id, total_neto, neto_fuente, neto_revisado),
        )


def _resolver_lugar(order: dict, ship: dict, stores: dict) -> Optional[str]:
    """El 'Lugar indicado' (columna J, la regla de Gaby) desde el origen del envío.
    Prioridad: node_id del origin (estructurado) → description del store; fallback:
    store del stock de la orden."""
    origin = ship.get("origin") or {}
    node_id = ((origin.get("node") or {}).get("node_id")) or origin.get("node_id")
    if node_id is not None and str(node_id) in stores["por_node"]:
        return stores["por_node"][str(node_id)]
    return _deposito_de_orden(order, stores)


def _upsert_envio_api(conn, order: dict, ship: dict, sla: Optional[dict], stores: dict, cuenta_ml: str = "principal") -> None:
    """Upsert en envios_colecta calcado de parser_colecta: respeta lugar_override
    (el override de Gaby manda sobre lo que diga la API) y no pisa cumplio_sla
    con NULL. El cruce a la venta es DIRECTO por ID (confianza 1.0)."""
    num_envio_origen = str(ship["id"])
    num_envio = num_envio_origen if cuenta_ml == "principal" else f"{cuenta_ml}::{num_envio_origen}"
    num_venta_origen = str(order["id"])
    num_venta = num_venta_origen if cuenta_ml == "principal" else f"{cuenta_ml}::{num_venta_origen}"
    # El paquete al que pertenece el envío. ML crea UN solo envío por carrito y lo
    # cuelga de UNA sola de las N órdenes; guardarlo aquí es lo que permite que las
    # ventas HERMANAS del pack encuentren este envío (BUG A). Ver services/envio_pack.py.
    pack_id = str(order["pack_id"]) if order.get("pack_id") else None
    lugar_indicado = _resolver_lugar(order, ship, stores)
    # Cómo despachó ML el envío. Viene en la MISMA respuesta que ya pedimos, así
    # que no agrega ni una llamada a la API. Es lo que distingue FULL (ML surte,
    # origin=null, NO es dropshipping) de COLECTA (el proveedor surte).
    logistic_type = ship.get("logistic_type")
    titulo = None
    items = order.get("order_items") or []
    if items:
        titulo = (items[0].get("item") or {}).get("title")
    fecha = _fecha_api(order.get("date_created"))

    sla_status = (sla or {}).get("status")
    if sla_status in ("on_time", "early"):
        cumplio_sla = 1
    elif sla_status == "delayed":
        cumplio_sla = 0
    else:
        cumplio_sla = None  # insuficient_info / sin SLA → conservar lo existente

    # La secundaria usa el mapeo persistente por depósito: una bodega desconocida
    # queda sin proveedor hasta que un admin la asigne, nunca se adivina por texto.
    if cuenta_ml == "secundaria":
        mapa = conn.execute("SELECT proveedor_id FROM ml_deposito_proveedor WHERE cuenta_ml=? AND description=? LIMIT 1",
                            (cuenta_ml, lugar_indicado)).fetchone()
        proveedor_id = mapa["proveedor_id"] if mapa else None
    else:
        proveedor_id = _resolver_proveedor(conn, lugar_indicado)

    existente = conn.execute(
        "SELECT num_envio, lugar_override, cumplio_sla FROM envios_colecta WHERE cuenta_ml=? AND num_envio_origen=?",
        (cuenta_ml, num_envio_origen),
    ).fetchone()

    if existente:
        override = existente["lugar_override"]
        if override:
            proveedor_id = _resolver_proveedor(conn, override) or proveedor_id
        if cumplio_sla is None:
            cumplio_sla = existente["cumplio_sla"]
        conn.execute(
            """UPDATE envios_colecta SET num_venta=?, num_venta_ml=?, match_cruce_confianza=1.0,
                                         fecha_venta=?, titulo=?, lugar_indicado=?,
                                         proveedor_id=?, cumplio_sla=?,
                                         logistic_type=COALESCE(?, logistic_type),
                                         pack_id=COALESCE(?, pack_id)
               WHERE cuenta_ml=? AND num_envio_origen=?""",
            (num_venta, num_venta, fecha, titulo, lugar_indicado, proveedor_id, cumplio_sla,
             logistic_type, pack_id, cuenta_ml, num_envio_origen),
        )
    else:
        conn.execute(
            """INSERT INTO envios_colecta
               (num_envio, num_envio_origen, cuenta_ml, num_venta, num_venta_ml, match_cruce_confianza, fecha_venta,
                titulo, lugar_indicado, proveedor_id, cumplio_sla, logistic_type, pack_id)
               VALUES (?, ?, ?, ?, ?, 1.0, ?, ?, ?, ?, ?, ?, ?)""",
            (num_envio, num_envio_origen, cuenta_ml, num_venta, num_venta, fecha, titulo, lugar_indicado, proveedor_id,
             cumplio_sla, logistic_type, pack_id),
        )


# ---------------------------------------------------------------------------
# Cierre de la corrida
# ---------------------------------------------------------------------------

def _finalizar(run_id: int, inicio: datetime, stats: dict, cuenta_ml: str = "principal") -> None:
    with get_db() as conn:
        # Un folio legacy no identifica una cuenta; secundaria sólo admite los
        # vínculos directos de la API y nunca adivina una factura/albarán ambiguo.
        cruce = resolver_cruce_ventas(conn) if cuenta_ml == "principal" else 0
        recruce = recruzar_conceptos_sin_match(conn) if cuenta_ml == "principal" else 0

        # Poda del buzón de webhooks: solo las YA procesadas (procesada=1) y viejas.
        # Va ANTES del marcado de abajo a propósito: así solo se borran las que ya
        # estaban consumidas de corridas anteriores, nunca las que esta misma corrida
        # acaba de reconciliar. Las pendientes NO se borran aunque sean antiguas.
        # `recibido_en` lo escribe webhooks.py con datetime.now() (hora LOCAL), no UTC
        # como ml_api_log → el corte se calcula con now(), no utcnow().
        corte_notif = (
            datetime.now() - timedelta(days=NOTIF_RETENCION_DIAS)
        ).isoformat(timespec="seconds")
        conn.execute(
            "DELETE FROM ml_notificaciones WHERE cuenta_ml=? AND procesada = 1 AND recibido_en < ?",
            (cuenta_ml, corte_notif),
        )

        # Las notificaciones pendientes quedan reconciliadas por el polling de esta
        # corrida (date_last_updated con solape); las que lleguen DURANTE la corrida
        # refieren updates posteriores a `inicio`, que el próximo incremental
        # (ultima_sync - 5 min) vuelve a cubrir. Por eso es seguro marcarlas todas.
        conn.execute("UPDATE ml_notificaciones SET procesada=1 WHERE cuenta_ml=? AND procesada=0 AND topic != 'post_purchase'", (cuenta_ml,))

        # Poda de auditoría.
        corte = (datetime.utcnow() - timedelta(days=API_LOG_RETENCION_DIAS)).isoformat(timespec="seconds")
        conn.execute("DELETE FROM ml_api_log WHERE ts < ?", (corte,))

        # ultima_sync = INICIO de la corrida (no el fin): lo actualizado durante la
        # corrida se re-consulta en la próxima. Solo avanza si terminó completa.
        set_config(conn, "ultima_sync", inicio.isoformat(timespec="seconds"), cuenta_ml)

        resumen = {
            "ordenes_vistas": stats["ordenes_vistas"],
            "ventas_upsert": stats["ventas_upsert"],
            "envios_upsert": stats["envios_upsert"],
            "errores": stats["errores"],
            "detalle_errores": stats.get("detalle_errores") or [],
            "cruce_legacy": cruce,
            "recruce_facturas": recruce,
        }
        ahora = datetime.utcnow().isoformat(timespec="seconds")
        conn.execute(
            """UPDATE ml_sync_runs SET estado='completado', ordenes_vistas=?, ventas_upsert=?,
                                       envios_upsert=?, errores=?, detalle=?, actualizado_en=?, terminado_en=?
               WHERE id=?""",
            (stats["ordenes_vistas"], stats["ventas_upsert"], stats["envios_upsert"],
             stats["errores"], json.dumps(resumen, ensure_ascii=False), ahora, ahora, run_id),
        )


# ---------------------------------------------------------------------------
# Scheduler: sync automática periódica
# ---------------------------------------------------------------------------
#
# Sin esto el portal solo se actualiza si alguien aprieta "Sincronizar ahora".
# El hilo despierta cada SCHEDULER_TICK_SEG y dispara una sync incremental
# cuando ya pasó el intervalo configurado desde la última corrida.
#
# Reusa TAL CUAL la protección anti-concurrencia existente (lock en memoria +
# corrida viva en ml_sync_runs con heartbeat): si hay una sync corriendo,
# iniciar_sync lanza SyncEnCurso y el tick simplemente no hace nada.
#
# ⚠️ El lock en memoria supone UN SOLO worker/réplica (hoy Railway corre 1). Con
# varias réplicas cada una tendría su propio lock; la defensa que seguiría
# valiendo es la corrida viva en BD.

def sync_auto_activo(conn, cuenta_ml: str = "principal") -> bool:
    """Interruptor de apagado. Por defecto ENCENDIDO (el propósito de la feature)."""
    if cuenta_ml != "principal":
        row = conn.execute("SELECT sync_activo FROM ml_cuentas WHERE clave=? AND activo=1", (cuenta_ml,)).fetchone()
        return bool(row and row["sync_activo"])
    valor = get_config(conn, "sync_auto_activo", cuenta_ml)
    if valor is None:
        return True
    return str(valor).strip().lower() in ("1", "true", "si", "sí", "on")


def sync_auto_minutos(conn, cuenta_ml: str = "principal") -> int:
    """Intervalo configurable sin tocar código, acotado a un rango sano."""
    if cuenta_ml != "principal":
        row = conn.execute("SELECT sync_intervalo_minutos FROM ml_cuentas WHERE clave=?", (cuenta_ml,)).fetchone()
        valor = row["sync_intervalo_minutos"] if row else None
    else:
        valor = get_config(conn, "sync_auto_minutos", cuenta_ml)
    try:
        minutos = int(str(valor).strip())
    except (TypeError, ValueError):
        return SYNC_AUTO_MINUTOS_DEFAULT
    return max(SYNC_AUTO_MIN_MINUTOS, min(minutos, SYNC_AUTO_MAX_MINUTOS))


def _ultimo_intento_auto(conn, cuenta_ml: str = "principal") -> Optional[datetime]:
    """Cuándo se disparó por última vez (o se intentó disparar) la sync automática.

    Se guarda aparte de `ultima_sync` a propósito: `ultima_sync` solo avanza si la
    corrida TERMINA completa, así que usarla como reloj haría que una corrida
    fallida se reintentara en cada tick (cada minuto), martillando la API."""
    for clave in ("sync_auto_ultimo_intento", "ultima_sync"):
        valor = get_config(conn, clave, cuenta_ml)
        if valor:
            try:
                return datetime.fromisoformat(valor)
            except (ValueError, TypeError):
                continue
    return None


def _toca_sincronizar(conn, ahora: datetime, cuenta_ml: str = "principal") -> bool:
    if not sync_auto_activo(conn, cuenta_ml):
        return False
    ultimo = _ultimo_intento_auto(conn, cuenta_ml)
    if ultimo is None:
        # Nunca se ha sincronizado. NO disparamos solos: sin `ultima_sync` el
        # incremental degrada a backfill de 12 meses (~1 h), y esa corrida grande
        # debe ser una decisión explícita de un humano, no un efecto del arranque.
        return False
    return (ahora - ultimo) >= timedelta(minutes=sync_auto_minutos(conn, cuenta_ml))


def _tick_scheduler() -> Optional[dict]:
    """Un ciclo de evaluación. Devuelve la sync lanzada, o None si no tocaba."""
    ahora = datetime.utcnow()
    with get_db() as conn:
        cuentas = [r["clave"] for r in conn.execute("SELECT clave FROM ml_cuentas WHERE activo=1 ORDER BY clave").fetchall()]
    for cuenta_ml in cuentas:
      with get_db() as conn:
        if not _toca_sincronizar(conn, ahora, cuenta_ml):
            continue
        # Se marca ANTES de lanzar: si la corrida falla, el próximo intento espera
        # el intervalo completo en vez de reintentar cada minuto.
        previo = get_config(conn, "sync_auto_ultimo_intento", cuenta_ml)
        set_config(conn, "sync_auto_ultimo_intento", ahora.isoformat(timespec="seconds"), cuenta_ml)

      try:
        return iniciar_sync("incremental") if cuenta_ml == "principal" else iniciar_sync("incremental", cuenta_ml)
      except SyncEnCurso:
        # Ya hay una corriendo (p.ej. un backfill manual de ~1 h). No duplicamos,
        # y además DEVOLVEMOS el reloj: si consumiéramos el intento, al terminar
        # el backfill habría que esperar otro intervalo completo para la primera
        # incremental. Así el próximo tick (1 min) reintenta y entra en cuanto
        # la corrida larga libere.
        with get_db() as conn:
            set_config(conn, "sync_auto_ultimo_intento", previo, cuenta_ml)
        continue
      except ml_client.MLError:
        continue          # sin conexión/credenciales: se reintenta al próximo intervalo
    return None


def _loop_scheduler() -> None:
    while True:
        try:
            _tick_scheduler()
        except Exception:
            # El scheduler NUNCA muere: un error puntual no puede dejar el portal
            # sin sincronizar hasta el próximo redeploy.
            pass
        time.sleep(SCHEDULER_TICK_SEG)


def iniciar_scheduler() -> bool:
    """Arranca el hilo de sync automática. Idempotente: llamarlo dos veces no
    crea dos hilos (Railway puede reiniciar el contenedor y re-ejecutar main)."""
    global _scheduler_hilo
    with _scheduler_lock:
        if _scheduler_hilo is not None and _scheduler_hilo.is_alive():
            return False
        _scheduler_hilo = threading.Thread(
            target=_loop_scheduler, name="ml-sync-scheduler", daemon=True
        )
        _scheduler_hilo.start()
        return True


def scheduler_vivo() -> bool:
    return _scheduler_hilo is not None and _scheduler_hilo.is_alive()


def estado_sync_auto(conn) -> dict:
    """Resumen para la UI (no toca la red)."""
    ultimo = _ultimo_intento_auto(conn)
    minutos = sync_auto_minutos(conn)
    activo = sync_auto_activo(conn)
    proxima = None
    if activo and ultimo is not None:
        proxima = (ultimo + timedelta(minutes=minutos)).isoformat(timespec="seconds")
    return {
        "activo": activo,
        "intervalo_minutos": minutos,
        "scheduler_vivo": scheduler_vivo(),
        "ultimo_intento": ultimo.isoformat(timespec="seconds") if ultimo else None,
        "proxima_aproximada": proxima,
    }
