"""Lectura de postventa de ML. El buzón se confirma sólo tras persistir el caso."""
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from database import get_db
from services import envios_no_entregados, ml_client
from services.logistica_devoluciones import normalizar_devolucion
from services.sync_ml import get_config, set_config

CLAIM_RE = re.compile(r"^/?post-purchase/v1/claims/(\d+)(?:/)?$")
_thread = None
_lock = threading.Lock()
_retry_at = {}
_retry_count = {}
_reconcile_retry_at = {}


def _fecha_utc(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError):
        return None


def _accion_vendedor(claim, detail):
    if claim.get("status") != "opened":
        return None, None
    for player in claim.get("players") or []:
        if player.get("role") != "respondent" or player.get("type") != "seller":
            continue
        actions = [a for a in player.get("available_actions") or [] if a.get("mandatory")]
        if not actions:
            actions = player.get("available_actions") or []
        if actions:
            action = min(actions, key=lambda a: _fecha_utc(a.get("due_date")) or "9999")
            return action.get("action"), _fecha_utc(action.get("due_date") or detail.get("due_date"))
    if detail.get("action_responsible") in ("seller", "respondent"):
        return detail.get("title") or "Acción del vendedor", _fecha_utc(detail.get("due_date"))
    return None, None


def _hay_mediacion(claim):
    """La mediación la determina ML: stage primero, acción disponible como fallback."""
    stage = claim.get("stage")
    if stage:
        return stage.lower() == "dispute"
    for player in claim.get("players") or []:
        for action in player.get("available_actions") or []:
            if (action.get("action") or "").lower() == "send_message_to_mediator":
                return True
    return False


def actualizar_historial(cuenta, claim_id, claim=None):
    """GET del historial; errores conservan datos y permiten reintentar el aviso."""
    if claim is None:
        with get_db() as conn:
            row = conn.execute("SELECT raw_claim FROM ml_devoluciones WHERE cuenta_ml=? AND claim_id=?", (cuenta, claim_id)).fetchone()
        claim = json.loads(row[0] or "{}")
    path = f"/post-purchase/v1/claims/{claim_id}"
    eventos = ml_client.get_opcional(path + "/status_history", cuenta_ml=cuenta)
    if eventos is None:
        eventos = ml_client.get_opcional(path + "/status-history", cuenta_ml=cuenta)
    if not isinstance(eventos, list) or any(not isinstance(e, dict) for e in eventos):
        raise ml_client.MLError("Historial de mediación no disponible")
    candidatos = [e for e in eventos if e.get("stage") == "dispute" and e.get("status") == "opened"]
    actor = fecha = None
    if candidatos:
        actor = "no_identificado"
        if all(_fecha_utc(e.get("date")) for e in candidatos):
            fecha = max(_fecha_utc(e["date"]) for e in candidatos)
            actores = set()
            for evento in candidatos:
                if _fecha_utc(evento["date"]) != fecha:
                    continue
                tipos = {p.get("type") for p in (claim.get("players") or []) if isinstance(p, dict) and evento.get("change_by") and p.get("role") == evento.get("change_by")}
                if evento.get("change_by") == "mediator":
                    actores.add("mercado_libre")
                else:
                    actores.add({"seller": "reluvsa", "buyer": "cliente"}.get(next(iter(tipos)), "no_identificado") if len(tipos) == 1 else "no_identificado")
            if len(actores) == 1:
                actor = actores.pop()
    with get_db() as conn:
        conn.execute("""UPDATE ml_devoluciones SET mediacion_iniciada_por=?,
            mediacion_fecha_apertura=?, mediacion_historial_consultado_en=?
            WHERE cuenta_ml=? AND claim_id=?""", (actor, fecha, datetime.now(timezone.utc).isoformat(), cuenta, claim_id))
    return actor


# Tipos de reclamo que nunca tienen devolución. cancel_sale = el vendedor cancela la
# venta (resource=shipment, players sender/receiver); ML responde 401 a su /returns.
TIPOS_SIN_DEVOLUCION = {"cancel_sale"}


def _traer_devolucion(cuenta, claim_id, tipo):
    if tipo in TIPOS_SIN_DEVOLUCION:
        return None
    try:
        return ml_client.get_opcional(f"/post-purchase/v2/claims/{claim_id}/returns", cuenta_ml=cuenta)
    except ml_client.MLRecursoNoAutorizado:
        # Permiso negado sobre la devolución: se trata como ausente (igual que 404)
        # para no reintentar para siempre; un raw_return previo se protege abajo.
        return None


def procesar_reclamo(cuenta, claim_id):
    path = f"/post-purchase/v1/claims/{claim_id}"
    claim = ml_client.get(path, cuenta_ml=cuenta)
    tipo = claim.get("type")
    returned = _traer_devolucion(cuenta, claim_id, tipo)
    if returned is not None and not isinstance(returned, dict):
        raise ml_client.MLError("Formato de devolución no reconocido")
    if returned is None:
        with get_db() as conn:
            previo = conn.execute("SELECT raw_return FROM ml_devoluciones WHERE cuenta_ml=? AND claim_id=?",
                                  (cuenta, str(claim_id))).fetchone()
        if previo and previo["raw_return"]:
            raise ml_client.MLError("Devolución previa no disponible; se conserva para reintentar")
    # Registrar el resultado negativo antes de confirmar el aviso. Una futura
    # notificación del mismo claim puede convertirlo en devolución.
    if not returned and tipo not in ("return", "returns"):
        with get_db() as conn:
            conn.execute("""INSERT INTO ml_postventa_sin_devolucion
                (cuenta_ml, claim_id, estado_ml, actualizado_ml, comprobado_en) VALUES (?,?,?,?,?)
                ON CONFLICT(cuenta_ml,claim_id) DO UPDATE SET estado_ml=excluded.estado_ml,
                actualizado_ml=excluded.actualizado_ml, comprobado_en=excluded.comprobado_en""",
                (cuenta, str(claim_id), claim.get("status"), claim.get("last_updated"),
                 datetime.now(timezone.utc).isoformat()))
        return False
    # Claims 1.0 usa el tipo "returns" y no ofrece el endpoint /detail; sus
    # acciones/vencimientos, cuando existen, ya vienen en el claim.
    detail = (ml_client.get_opcional(path + "/detail", cuenta_ml=cuenta) or {}
              if tipo != "returns" else {})
    reason_id = claim.get("reason_id")
    reason = (ml_client.get_opcional(f"/post-purchase/v1/claims/reasons/{reason_id}", cuenta_ml=cuenta)
              if reason_id else None) or {}
    action, deadline = _accion_vendedor(claim, detail)
    order_id = claim.get("order_id") or (claim.get("resource_id") if claim.get("resource") == "order" else None)
    pack_id = claim.get("pack_id")
    order = ml_client.get_opcional(f"/orders/{order_id}", cuenta_ml=cuenta) if order_id else None
    productos = [{"sku": (i.get("item") or {}).get("seller_sku") or (i.get("item") or {}).get("seller_custom_field"),
                  "titulo": (i.get("item") or {}).get("title"), "unidades_vendidas": i.get("quantity"),
                  "store_id": str((i.get("stock") or {}).get("store_id")) if (i.get("stock") or {}).get("store_id") is not None else None}
                 for i in (order or {}).get("order_items") or []]
    reason_text = reason.get("detail") or reason.get("name") or detail.get("problem") or reason_id
    if isinstance(reason_text, dict):
        reason_text = reason_text.get("text") or reason_text.get("name") or reason_id
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        conn.execute("DELETE FROM ml_postventa_sin_devolucion WHERE cuenta_ml=? AND claim_id=?", (cuenta, str(claim_id)))
        conn.execute("""INSERT INTO ml_devoluciones
            (cuenta_ml, claim_id, order_id, pack_id, return_id, estado_ml, estado_devolucion,
             accion_pendiente, fecha_limite, unidades_reclamadas, motivo, reason_id, detalle,
             creado_ml, actualizado_ml, raw_claim, raw_return, productos_json, mediacion,
             mediacion_iniciada_por, mediacion_fecha_apertura, mediacion_historial_consultado_en, logistica_consultada_en)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(cuenta_ml,claim_id) DO UPDATE SET
             order_id=excluded.order_id, pack_id=excluded.pack_id, return_id=excluded.return_id,
             estado_ml=excluded.estado_ml, estado_devolucion=excluded.estado_devolucion,
             accion_pendiente=excluded.accion_pendiente, fecha_limite=excluded.fecha_limite,
             unidades_reclamadas=excluded.unidades_reclamadas, motivo=excluded.motivo,
             reason_id=excluded.reason_id, detalle=excluded.detalle,
             actualizado_ml=excluded.actualizado_ml, raw_claim=excluded.raw_claim,
             raw_return=excluded.raw_return, productos_json=excluded.productos_json,
             logistica_consultada_en=excluded.logistica_consultada_en,
             mediacion=excluded.mediacion,
             mediacion_iniciada_por=ml_devoluciones.mediacion_iniciada_por""",
            (cuenta, str(claim_id), str(order_id) if order_id else None,
             str(pack_id) if pack_id else None, str(returned.get("id")) if returned and returned.get("id") else None,
             claim.get("status"), returned.get("status") if returned else None,
             action, deadline, claim.get("claimed_quantity"), str(reason_text) if reason_text else None,
             reason_id, detail.get("description"), claim.get("date_created"),
             claim.get("last_updated") or now, json.dumps(claim, ensure_ascii=False),
             json.dumps(returned, ensure_ascii=False) if returned else None,
             json.dumps(productos, ensure_ascii=False), int(_hay_mediacion(claim)),
             None, None, None, now))
    actualizar_historial(cuenta, str(claim_id), claim)
    return True


def reprocesar_existentes(cuenta=None):
    """Refresca claims ya guardados y vuelve a traer sus órdenes (sólo GET)."""
    with get_db() as conn:
        # Sólo reclamos: los casos origen='envio' no tienen claim que consultar.
        sql = "SELECT cuenta_ml, claim_id FROM ml_devoluciones WHERE origen='reclamo'"
        params = ()
        if cuenta:
            sql += " AND cuenta_ml=?"
            params = (cuenta,)
        casos = conn.execute(sql + " ORDER BY cuenta_ml, claim_id", params).fetchall()
    resultado = {"procesados": 0, "errores": 0}
    for row in casos:
        try:
            procesar_reclamo(row["cuenta_ml"], row["claim_id"])
            resultado["procesados"] += 1
        except ml_client.MLError:
            resultado["errores"] += 1
    return resultado


def procesar_pendientes(limit=30):
    with get_db() as conn:
        rows = conn.execute("""SELECT id, cuenta_ml, resource FROM ml_notificaciones
            WHERE topic='post_purchase' AND procesada=0
            AND resource GLOB '*claims/[0-9]*' ORDER BY id LIMIT 500""").fetchall()
    groups = {}
    for row in rows:
        match = CLAIM_RE.fullmatch(row["resource"] or "")
        if match:
            groups.setdefault((row["cuenta_ml"], match.group(1)), []).append(row["id"])
    ok = errors = 0
    for key, ids in list(groups.items())[:limit]:
        if time.monotonic() < _retry_at.get(key, 0):
            continue
        try:
            procesar_reclamo(*key)
        except ml_client.MLError:
            attempt = min(_retry_count.get(key, 0) + 1, 8)
            _retry_count[key] = attempt
            _retry_at[key] = time.monotonic() + min(60 * 2 ** (attempt - 1), 3600)
            errors += 1
            continue
        _retry_at.pop(key, None)
        _retry_count.pop(key, None)
        with get_db() as conn:
            conn.execute("""UPDATE ml_notificaciones SET procesada=1
                WHERE id IN (""" + ",".join("?" for _ in ids) + ")", ids)
        ok += 1
    return {"procesados": ok, "errores": errors}


def reconciliar(cuenta):
    """Busca abiertos, cambios nuevos y cerrados históricos con acción pendiente."""
    with get_db() as conn:
        seller = get_config(conn, "seller_id", cuenta)
        if not seller:
            return 0
        since = get_config(conn, "devoluciones_inicio", cuenta)
        closed_scanned = get_config(conn, "devoluciones_cerrados_revisados", cuenta)
        if not since:
            since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%S.000+00:00")
            set_config(conn, "devoluciones_inicio", since, cuenta)
    total = 0
    # El filtro abierto recupera casos antiguos activos. ML exige ambos límites
    # en range; el rango acotado recupera cierres recientes y eventos perdidos.
    hasta = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000+00:00")
    searches = [{"status": "opened"},
                {"type": "returns", "range": f"last_updated:after:{since},before:{hasta}"}]
    if not closed_scanned:
        searches.append({"status": "closed", "type": "returns", "sort": "date_created:asc"})
    for extra in searches:
        for offset in range(0, 9950, 50):
            data = ml_client.get("/post-purchase/v1/claims/search", params={
                "players.user_id": seller, "players.role": "respondent",
                "limit": 50, "offset": offset, **extra}, cuenta_ml=cuenta)
            claims = data.get("data") or []
            with get_db() as conn:
                for claim in claims:
                    if claim.get("status") == "closed" and not any(
                        a.get("available_actions") for a in claim.get("players") or []):
                        continue
                    existing = conn.execute("""SELECT actualizado_ml FROM ml_devoluciones
                        WHERE cuenta_ml=? AND claim_id=? UNION ALL
                        SELECT actualizado_ml FROM ml_postventa_sin_devolucion
                        WHERE cuenta_ml=? AND claim_id=? LIMIT 1""",
                        (cuenta, str(claim["id"]), cuenta, str(claim["id"]))).fetchone()
                    if existing and existing["actualizado_ml"] == claim.get("last_updated"):
                        continue
                    resource = f"/post-purchase/v1/claims/{claim['id']}"
                    pending = conn.execute("""SELECT 1 FROM ml_notificaciones WHERE cuenta_ml=?
                        AND topic='post_purchase' AND resource=? AND procesada=0 LIMIT 1""", (cuenta, resource)).fetchone()
                    if not pending:
                        conn.execute("""INSERT INTO ml_notificaciones
                            (topic, resource, user_id, recibido_en, procesada, cuenta_ml)
                            VALUES ('post_purchase', ?, ?, ?, 0, ?)""",
                            (resource, seller, datetime.now().isoformat(timespec="seconds"), cuenta))
                        total += 1
            if len(claims) < 50 or offset + 50 >= (data.get("paging") or {}).get("total", 0):
                break
        if extra.get("status") == "closed":
            with get_db() as conn:
                set_config(conn, "devoluciones_cerrados_revisados", "1", cuenta)
    return total


def encolar_refresco_logistico(cuenta):
    """Una consulta inicial para todos; luego cada seis horas para retornos activos.

    Los avisos usan el mismo consumidor y backoff que los webhooks. La deduplicación
    mantiene una única tarea pendiente por cuenta y reclamo, incluso tras reinicios.
    """
    now = datetime.now(timezone.utc)
    total = 0
    with get_db() as conn:
        seller = get_config(conn, "seller_id", cuenta)
        if not seller:
            return 0
        # 🔴 Sólo reclamos: un caso origen='envio' encolaría /claims/envio-…, que
        # CLAIM_RE nunca procesa, y el aviso quedaría atorado para siempre. Esos casos
        # se refrescan en services/envios_no_entregados.py.
        rows = conn.execute("""SELECT claim_id, raw_return, logistica_consultada_en
            FROM ml_devoluciones WHERE cuenta_ml=? AND origen='reclamo'""", (cuenta,)).fetchall()
        for row in rows:
            last = _fecha_utc(row["logistica_consultada_en"])
            estado = normalizar_devolucion(row["raw_return"])["estado_logistico"]
            if last and (estado not in ("preparacion", "en_camino", "incidencia") or
                         now - datetime.fromisoformat(last) < timedelta(hours=6)):
                continue
            resource = f"/post-purchase/v1/claims/{row['claim_id']}"
            pending = conn.execute("""SELECT 1 FROM ml_notificaciones WHERE cuenta_ml=?
                AND topic='post_purchase' AND resource=? AND procesada=0 LIMIT 1""",
                (cuenta, resource)).fetchone()
            if not pending:
                conn.execute("""INSERT INTO ml_notificaciones
                    (topic, resource, user_id, recibido_en, procesada, cuenta_ml)
                    VALUES ('post_purchase', ?, ?, ?, 0, ?)""",
                    (resource, seller, datetime.now().isoformat(timespec="seconds"), cuenta))
                total += 1
    return total


def revisar_envios_no_entregados(cuenta):
    """Ventas canceladas cuyo paquete no se entregó y regresa (sin reclamo).
    Cada envío se consulta a lo más cada 6 h (lo decide candidatos())."""
    with get_db() as conn:
        last = get_config(conn, "devoluciones_envios_ultima_revision", cuenta)
    if last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(minutes=30):
        return None
    # El reloj avanza ANTES de escanear: una excepción inesperada (BD bloqueada, dato
    # raro) no puede convertir el ciclo de 30 min en uno de 60 s.
    with get_db() as conn:
        set_config(conn, "devoluciones_envios_ultima_revision", datetime.now(timezone.utc).isoformat(), cuenta)
    resultado = envios_no_entregados.escanear(cuenta)
    if resultado.get("cortado"):
        # Lote cortado por errores (token, 401 persistente…): se pausa la cuenta ~6 h
        # en vez de 30 min, para no gastar refrescos de token ciclo tras ciclo.
        with get_db() as conn:
            set_config(conn, "devoluciones_envios_ultima_revision",
                       (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).isoformat(), cuenta)
    return resultado


def _loop():
    while True:
        try:
            with get_db() as conn:
                accounts = [r["clave"] for r in conn.execute("SELECT clave FROM ml_cuentas WHERE activo=1")]
            for cuenta in accounts:
                if not ml_client.hay_conexion(cuenta):
                    continue
                encolar_refresco_logistico(cuenta)
                with get_db() as conn:
                    last = get_config(conn, "devoluciones_ultima_reconciliacion", cuenta)
                try:
                    if time.monotonic() >= _reconcile_retry_at.get(cuenta, 0) and (
                        not last or datetime.now(timezone.utc) - datetime.fromisoformat(last) >= timedelta(hours=6)):
                        reconciliar(cuenta)
                        _reconcile_retry_at.pop(cuenta, None)
                        with get_db() as conn:
                            set_config(conn, "devoluciones_ultima_reconciliacion", datetime.now(timezone.utc).isoformat(), cuenta)
                except ml_client.MLError:
                    # Fallar la búsqueda no impide consumir los avisos ya recibidos.
                    _reconcile_retry_at[cuenta] = time.monotonic() + 900
                try:
                    revisar_envios_no_entregados(cuenta)
                except Exception:
                    # Devoluciones sin reclamo: su fallo no frena la cola de reclamos.
                    pass
        except Exception:
            # Un error de configuración no mata el hilo.
            pass
        try:
            procesar_pendientes()
        except Exception:
            # El siguiente ciclo vuelve a intentar el aviso que quedó pendiente.
            pass
        time.sleep(60)


def iniciar_scheduler():
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return False
        _thread = threading.Thread(target=_loop, name="ml-postventa-scheduler", daemon=True)
        _thread.start()
        return True
