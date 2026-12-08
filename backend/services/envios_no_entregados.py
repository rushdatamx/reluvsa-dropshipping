"""Devoluciones SIN reclamo: ventas cuyo paquete no se entregó y regresa.

EL PROBLEMA (junta con RELUVSA, 2026-12-08)
-------------------------------------------
Cuando la paquetería no puede entregar (o la venta se cancela en tránsito), Mercado
Libre NO abre un reclamo: cancela la orden él mismo y regresa el paquete por logística.
La sección de Devoluciones sólo leía reclamos (/post-purchase), así que esos paquetes
nunca aparecían. Verificado con GET sobre 10 ventas reales:

    orden  : status=cancelled, cancel_detail={group: shipment,
             code: shipment_not_delivered, requested_by: meli}, sin mediaciones
    envío  : status=not_delivered, substatus=returned,
             status_history con date_shipped, date_not_delivered y date_returned

LA REGLA
--------
- La señal es el ENVÍO, no el motivo de cancelación (una cancelación del comprador en
  tránsito también regresa: `buyer_cancel_express` + `returned_to_hub`).
- Sin `date_shipped` no hubo movimiento físico → no es devolución.
- Los casos viven en ml_devoluciones con origen='envio' y claim_id='envio-<shipment>',
  para reutilizar revisado, evidencias, filtros y el panel de detalle.
- Sólo GET (/shipments/{id} y una vez /orders/{id}). Cero direcciones: `raw_envio`
  guarda únicamente la allowlist de `_recortar_envio`.
"""
import json
from datetime import datetime, timedelta, timezone

from database import get_db
from services import ml_client
from services.envio_pack import ENVIO_CUBRE_VENTA

# Corte operativo (decisión de Mario 2026-12-08): igual que el reinicio de
# Devoluciones, medianoche de Monterrey. Se compara contra date_not_delivered.
CORTE = datetime(2026, 11, 12, 6, 0, tzinfo=timezone.utc)
MARGEN_VENTA = timedelta(days=30)        # la venta puede ser anterior al no-entregado
REFRESCO = timedelta(hours=6)
SEGUIMIENTO_MAX = timedelta(days=45)     # tras esto, un caso abierto deja de consultarse
ABANDONO_SIN_CASO = timedelta(days=60)   # envío cancelado sin caso: se deja de mirar
MAX_INTENTOS = 5                         # fallos seguidos de un envío antes de abandonarlo
MAX_ERRORES_SEGUIDOS = 3                 # errores seguidos en un lote: se corta el lote
# Errores de la CUENTA, no del envío: reintentar con el siguiente envío sólo repetiría
# el intento de refresh (POST /oauth/token) N veces. Se corta el lote de inmediato.
ERRORES_DE_CUENTA = (ml_client.MLTokenInvalido, ml_client.MLNoConectado,
                     ml_client.MLNoConfigurado, ml_client.MLEscrituraProhibida)

# Subestado del envío de ida (status=not_delivered) → estado logístico de la sección.
SUBESTADOS = {
    "returned": "entregado",
    "returning_to_sender": "en_camino", "returned_to_hub": "en_camino",
    "returning_to_hub": "en_camino", "to_be_returned": "en_camino",
    "return_to_sender": "en_camino",
    # FULL regresa a la bodega de ML (observado en prod 2026-12-08).
    "returned_to_warehouse": "entregado", "returning_to_warehouse": "en_camino",
    "damaged": "incidencia", "lost": "incidencia",
    "stolen": "incidencia", "destroyed": "incidencia",
    "return_failed": "incidencia", "pending_recovery": "incidencia",
}
MOTIVOS = {
    "shipment_not_delivered": "Envío no entregado",
    "buyer_cancel_express": "Cancelada por el comprador en tránsito",
}
# Descripciones en inglés que ML manda sin código conocido. Se traducen AL SERVIR
# (traducir_motivo), así también se corrigen los casos ya guardados.
MOTIVOS_DESCRIPCION = {
    "The shipment was not delivered": "Envío no entregado",
    "Mediations cancel the order": "Cancelada por una mediación",
}


def traducir_motivo(motivo):
    return MOTIVOS_DESCRIPCION.get(motivo, motivo)
_FECHAS = ("date_shipped", "date_first_visit", "date_not_delivered", "date_returned",
           "date_delivered", "date_cancelled")


def _texto(value):
    return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else None


def _utc(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _recortar_envio(ship, logistic_type):
    """Allowlist: nada de direcciones, receptor ni costos."""
    historial = ship.get("status_history") if isinstance(ship.get("status_history"), dict) else {}
    return {
        "id": _texto(ship.get("id")),
        "status": _texto(ship.get("status")),
        "substatus": _texto(ship.get("substatus")),
        "logistic_type": _texto(ship.get("logistic_type")) or logistic_type,
        "tracking_number": _texto(ship.get("tracking_number")),
        "last_updated": _texto(ship.get("last_updated")),
        "status_history": {k: _texto(historial.get(k)) for k in _FECHAS if _texto(historial.get(k))},
    }


def normalizar_envio_no_entregado(raw):
    """Misma forma que normalizar_devolucion, más las fechas del envío."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = None
    raw = raw if isinstance(raw, dict) else {}
    historial = raw.get("status_history") if isinstance(raw.get("status_history"), dict) else {}
    if not raw:
        return {"estado_logistico": "desconocido", "envios": [], "fechas_envio": {}}
    substatus = _texto(raw.get("substatus"))
    estado = SUBESTADOS.get(substatus)
    if estado is None:
        estado = "entregado" if historial.get("date_returned") else "desconocido"
    destino = "warehouse" if raw.get("logistic_type") == "fulfillment" else "seller_address"
    return {
        "estado_logistico": estado,
        "envios": [{"id": _texto(raw.get("id")), "tipo": "no_entregado", "destino": destino,
                    "estado": substatus or _texto(raw.get("status")),
                    "seguimiento": _texto(raw.get("tracking_number")),
                    "estado_logistico": estado}],
        "fechas_envio": {"despachado": historial.get("date_shipped"),
                         "no_entregado": historial.get("date_not_delivered"),
                         "devuelto": historial.get("date_returned")},
    }


def candidatos(conn, cuenta, ahora=None):
    """Envíos (uno por paquete) de ventas canceladas que falta consultar."""
    ahora = ahora or datetime.now(timezone.utc)
    desde = (CORTE - MARGEN_VENTA).strftime("%Y-%m-%d")
    rows = conn.execute(f"""
        SELECT COALESCE(e.num_envio_origen, e.num_envio) AS shipment_id,
               MAX(e.logistic_type) AS logistic_type,
               MIN(v.num_venta_origen) AS order_id, MAX(v.pack_id) AS pack_id,
               MAX(v.fecha_venta) AS fecha_venta
        FROM ventas_ml v JOIN envios_colecta e ON {ENVIO_CUBRE_VENTA}
        WHERE v.cuenta_ml = ? AND e.cuenta_ml = ? AND v.estado = 'Cancelada'
          AND v.fecha_venta >= ?
        GROUP BY COALESCE(e.num_envio_origen, e.num_envio)
        ORDER BY MAX(v.fecha_venta)""", (cuenta, cuenta, desde)).fetchall()
    cache = {r["shipment_id"]: r for r in conn.execute(
        "SELECT shipment_id, final, consultado_en, intentos_fallidos FROM ml_envios_cancelados_consultados WHERE cuenta_ml=?",
        (cuenta,))}
    casos = {r["shipment_id"]: r for r in conn.execute(
        """SELECT shipment_id, raw_envio, creado_ml, logistica_consultada_en FROM ml_devoluciones
           WHERE cuenta_ml=? AND origen='envio'""", (cuenta,))}
    salida = []
    for row in rows:
        sid = row["shipment_id"]
        if not sid:
            continue
        caso = casos.get(sid)
        previo = cache.get(sid)
        if previo:
            # Descartado, o con fallos recientes: no se reconsulta antes de 6 h.
            if previo["final"]:
                continue
            ultimo = _utc(previo["consultado_en"])
            if ultimo and ahora - ultimo < REFRESCO:
                continue
        if caso:
            consultado = _utc(caso["logistica_consultada_en"])
            no_entregado = _utc(caso["creado_ml"])
            if normalizar_envio_no_entregado(caso["raw_envio"])["estado_logistico"] == "entregado":
                continue
            if consultado and ahora - consultado < REFRESCO:
                continue
            if no_entregado and ahora - no_entregado > SEGUIMIENTO_MAX:
                continue
        else:
            venta = _utc((row["fecha_venta"] or "").replace(" ", "T"))
            if previo and venta and ahora - venta > ABANDONO_SIN_CASO:
                continue
        salida.append(dict(row))
    return salida


def _cachear(cuenta, shipment_id, ship, final):
    with get_db() as conn:
        conn.execute("""INSERT INTO ml_envios_cancelados_consultados
            (cuenta_ml, shipment_id, status, substatus, final, intentos_fallidos, consultado_en)
            VALUES (?,?,?,?,?,0,?)
            ON CONFLICT(cuenta_ml, shipment_id) DO UPDATE SET status=excluded.status,
            substatus=excluded.substatus, final=excluded.final, intentos_fallidos=0,
            consultado_en=excluded.consultado_en""",
            (cuenta, shipment_id, ship.get("status"), ship.get("substatus"), int(final),
             datetime.now(timezone.utc).isoformat()))


def _registrar_fallo(cuenta, shipment_id, definitivo=False):
    """Un envío que falla espera 6 h; tras MAX_INTENTOS (o un fallo definitivo:
    404 o permiso negado) se abandona. Así un envío roto no se reintenta para
    siempre ni acapara el lote."""
    with get_db() as conn:
        conn.execute("""INSERT INTO ml_envios_cancelados_consultados
            (cuenta_ml, shipment_id, final, intentos_fallidos, consultado_en) VALUES (?,?,?,1,?)
            ON CONFLICT(cuenta_ml, shipment_id) DO UPDATE SET
            intentos_fallidos=intentos_fallidos+1, consultado_en=excluded.consultado_en,
            final=CASE WHEN excluded.final=1 OR intentos_fallidos+1 >= ? THEN 1 ELSE final END""",
            (cuenta, str(shipment_id), int(definitivo), datetime.now(timezone.utc).isoformat(), MAX_INTENTOS))


def _ventas_del_envio(conn, cuenta, order_id, pack_id):
    """Las ventas del paquete: la orden directa y, si hay pack, sus hermanas.
    🔴 pack_id contra pack_id, nunca contra num_venta (268 números ambiguos)."""
    rows = conn.execute("""SELECT num_venta_origen, unidades FROM ventas_ml
        WHERE cuenta_ml=? AND (num_venta_origen=? OR (? IS NOT NULL AND pack_id IS NOT NULL AND pack_id=?))""",
        (cuenta, order_id, pack_id, pack_id)).fetchall()
    return rows


def procesar_envio(cuenta, shipment_id, order_id, pack_id=None, logistic_type=None):
    """Devuelve True si quedó (o sigue) como caso de devolución."""
    ship = ml_client.get_opcional(f"/shipments/{shipment_id}", cuenta_ml=cuenta)
    if ship is None:
        _registrar_fallo(cuenta, shipment_id, definitivo=True)  # 404: el envío no existe
        return False
    if not isinstance(ship, dict):
        raise ml_client.MLError("Formato de envío no reconocido")
    envio = _recortar_envio(ship, logistic_type)
    historial = envio["status_history"]
    status = envio["status"]
    if not historial.get("date_shipped") or status == "delivered":
        _cachear(cuenta, shipment_id, envio, final=True)   # nunca salió o sí se entregó
        return False
    if status != "not_delivered" and not historial.get("date_returned"):
        _cachear(cuenta, shipment_id, envio, final=False)  # aún no se sabe: se revisa luego
        return False
    no_entregado = _utc(historial.get("date_not_delivered")) or _utc(historial.get("date_returned")) \
        or _utc(envio["last_updated"])
    if not no_entregado or no_entregado < CORTE:
        _cachear(cuenta, shipment_id, envio, final=True)   # anterior al corte operativo
        return False

    with get_db() as conn:
        ventas = _ventas_del_envio(conn, cuenta, order_id, pack_id)
        ordenes = [v["num_venta_origen"] for v in ventas] or [order_id]
        reclamo = conn.execute(
            "SELECT 1 FROM ml_devoluciones WHERE cuenta_ml=? AND origen='reclamo' AND order_id IN (%s) LIMIT 1"
            % ",".join("?" for _ in ordenes), [cuenta, *ordenes]).fetchone()
        previo = conn.execute("SELECT motivo, productos_json FROM ml_devoluciones WHERE cuenta_ml=? AND claim_id=?",
                              (cuenta, f"envio-{shipment_id}")).fetchone()
    if reclamo:
        _cachear(cuenta, shipment_id, envio, final=True)   # ya se sigue como reclamo
        return False

    motivo = previo["motivo"] if previo else None
    productos_json = previo["productos_json"] if previo else None
    if not previo:
        order = ml_client.get_opcional(f"/orders/{order_id}", cuenta_ml=cuenta)
        order = order if isinstance(order, dict) else {}
        detalle = order.get("cancel_detail") if isinstance(order.get("cancel_detail"), dict) else {}
        codigo = _texto(detalle.get("code"))
        motivo = MOTIVOS.get(codigo) or _texto(detalle.get("description")) or codigo
        productos_json = json.dumps([
            {"sku": (i.get("item") or {}).get("seller_sku") or (i.get("item") or {}).get("seller_custom_field"),
             "titulo": (i.get("item") or {}).get("title"), "unidades_vendidas": i.get("quantity")}
            for i in (order.get("order_items") if isinstance(order.get("order_items"), list) else [])
            if isinstance(i, dict) and isinstance(i.get("item") or {}, dict)], ensure_ascii=False)
    unidades = sum(v["unidades"] or 0 for v in ventas) or None
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        conn.execute("""INSERT INTO ml_devoluciones
            (cuenta_ml, claim_id, origen, shipment_id, order_id, pack_id, estado_ml, estado_devolucion,
             unidades_reclamadas, motivo, creado_ml, actualizado_ml, raw_envio, productos_json,
             mediacion, logistica_consultada_en)
            VALUES (?,?, 'envio', ?,?,?, NULL, ?,?,?,?,?,?,?, 0, ?)
            ON CONFLICT(cuenta_ml, claim_id) DO UPDATE SET
             estado_devolucion=excluded.estado_devolucion, unidades_reclamadas=excluded.unidades_reclamadas,
             motivo=COALESCE(ml_devoluciones.motivo, excluded.motivo),
             creado_ml=excluded.creado_ml, actualizado_ml=excluded.actualizado_ml,
             raw_envio=excluded.raw_envio, logistica_consultada_en=excluded.logistica_consultada_en""",
            (cuenta, f"envio-{shipment_id}", str(shipment_id), str(order_id),
             str(pack_id) if pack_id else None, envio["substatus"] or status, unidades, motivo,
             no_entregado.isoformat(), envio["last_updated"] or now,
             json.dumps(envio, ensure_ascii=False), productos_json, now))
        conn.execute("DELETE FROM ml_envios_cancelados_consultados WHERE cuenta_ml=? AND shipment_id=?",
                     (cuenta, str(shipment_id)))
    return True


def escanear(cuenta, limite=100):
    """Un error de UN envío no frena a los demás (se registra y espera 6 h).
    🔴 Un error de la CUENTA (token inválido, sin conexión) o MAX_ERRORES_SEGUIDOS
    seguidos cortan el lote: si no, cada envío repetiría el intento de refresh."""
    with get_db() as conn:
        pendientes = candidatos(conn, cuenta)
    resultado = {"casos": 0, "descartados": 0, "errores": 0, "cortado": False}
    seguidos = 0
    for c in pendientes[:limite]:
        try:
            if procesar_envio(cuenta, c["shipment_id"], c["order_id"], c["pack_id"], c["logistic_type"]):
                resultado["casos"] += 1
            else:
                resultado["descartados"] += 1
            seguidos = 0
        except ERRORES_DE_CUENTA:
            resultado["errores"] += 1
            resultado["cortado"] = True
            break
        except ml_client.MLError as e:
            resultado["errores"] += 1
            _registrar_fallo(cuenta, c["shipment_id"], isinstance(e, ml_client.MLRecursoNoAutorizado))
            seguidos += 1
            if seguidos >= MAX_ERRORES_SEGUIDOS:
                resultado["cortado"] = True
                break
    return resultado
