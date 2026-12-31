"""Lectura de postventa de ML. El buzón se confirma sólo tras persistir el caso."""
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone

from database import get_db
from services import envios_no_entregados, ml_client
from services.logistica_devoluciones import hay_mediacion, limite_revision, normalizar_devolucion, pide_revision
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


# Quién debe actuar antes de la fecha límite (detail.action_responsible de ML).
RESPONSABLES = {"seller": "reluvsa", "respondent": "reluvsa", "buyer": "comprador",
                "complainant": "comprador", "mediator": "mediador"}


def _accion_vendedor(claim, detail):
    """(acción del vendedor, fecha límite UTC, responsable) de un reclamo abierto.

    🔴 La fecha se guarda AUNQUE el turno no sea del vendedor (2026-12-08): ML manda
    `detail.due_date` también cuando responde el comprador o el mediador, y antes se
    tiraba (reclamo 5629418473: 16-dic, turno del comprador). El responsable dice de
    quién es el plazo. Las acciones del claim casi nunca traen due_date."""
    if claim.get("status") != "opened":
        return None, None, None
    accion = fecha = None
    for player in claim.get("players") or []:
        if player.get("role") != "respondent" or player.get("type") != "seller":
            continue
        actions = [a for a in player.get("available_actions") or [] if a.get("mandatory")]
        if not actions:
            actions = player.get("available_actions") or []
        if actions:
            action = min(actions, key=lambda a: _fecha_utc(a.get("due_date")) or "9999")
            accion, fecha = action.get("action"), _fecha_utc(action.get("due_date"))
            break
    responsable_ml = detail.get("action_responsible")
    responsable = RESPONSABLES.get(responsable_ml) if responsable_ml else None
    if fecha:
        # La acción del vendedor trae su propio plazo: es de RELUVSA.
        return accion, fecha, "reluvsa"
    fecha = _fecha_utc(detail.get("due_date"))
    if not accion and responsable == "reluvsa":
        accion = detail.get("title") or "Acción del vendedor"
    if fecha and not responsable:
        responsable = "reluvsa" if accion else "no_identificado"
    return accion, fecha, responsable if fecha else None


# La fecha guardada de revisión se sigue verificando hasta 7 días después del límite.
SEGUIMIENTO_REVISION = timedelta(days=7)


def _revision_atendida(conn, cuenta, claim_id, claim, limite):
    """Cuándo dejó ML de pedir la revisión de la pieza ANTES de su límite, o None.

    ML retira la acción tanto si se atiende como si se vence. Sólo es "atendida" con
    prueba: ya no está y el límite aún no pasa, o el reclamo se MOVIÓ desde lo guardado
    y antes del límite. Sin prueba queda vencida: un vencido de más se ve y se corrige,
    un atendido falso esconde el caso. Un límite vigente reinicia la marca."""
    if limite:
        return None
    previo = conn.execute("""SELECT revision_fecha_limite, revision_atendida_en, actualizado_ml FROM ml_devoluciones
        WHERE cuenta_ml=? AND claim_id=?""", (cuenta, str(claim_id))).fetchone()
    if not previo or not previo["revision_fecha_limite"]:
        return None
    movido = _fecha_utc(claim.get("last_updated"))
    if previo["revision_atendida_en"] or not movido or pide_revision(claim):
        return previo["revision_atendida_en"]  # pide_revision: sigue ahí, pero sin fecha
    limite_previo = datetime.fromisoformat(previo["revision_fecha_limite"])
    movido_dt = datetime.fromisoformat(movido)
    guardado = _fecha_utc(previo["actualizado_ml"])
    vigente = max(datetime.now(timezone.utc), movido_dt) < limite_previo
    se_movio = not guardado or movido_dt > datetime.fromisoformat(guardado)
    return movido if vigente or (se_movio and movido_dt < limite_previo) else None


def _es_claims_v1(claim):
    """Claims 1.0 (type=returns sin versión 2) no ofrece /detail: responde 401.
    Los returns v2 sí lo ofrecen y ahí viene la fecha límite (reclamo 5624797550)."""
    if claim.get("type") != "returns":
        return False
    try:
        return float(claim.get("claim_version") or 1) < 2
    except (TypeError, ValueError):
        return True


def _traer_detail(path, claim, cuenta):
    if _es_claims_v1(claim):
        return {}
    try:
        return ml_client.get_opcional(path + "/detail", cuenta_ml=cuenta) or {}
    except ml_client.MLRecursoNoAutorizado:
        # Permiso negado (401 sin refresh, regla H1): sin detalle, no se reintenta.
        return {}


def _recortar_detail(detail):
    """Allowlist del /detail para auditar de dónde salió la fecha. `title` y `problem`
    son textos fijos que redacta ML (p. ej. "Devolución en revisión"; verificado con GET
    reales 2026-12-08); se excluye `description` y cualquier dato del comprador."""
    return {k: detail.get(k) for k in ("due_date", "action_responsible", "title", "problem")
            if detail.get(k) is not None} if isinstance(detail, dict) else {}


def _envio_retorno_entregado(returned):
    """Id del envío de regreso entregado en la dirección del vendedor, o None."""
    for envio in normalizar_devolucion(returned)["envios"]:
        if envio["estado_logistico"] == "entregado" and envio["destino"] == "seller_address" and envio["id"]:
            return envio["id"]
    return None


def _fecha_retorno_entregado(cuenta, claim_id, returned):
    """Fecha en que la pieza devuelta llegó al vendedor (informativa: el plazo de
    revisión lo manda ML, ver limite_revision). Un GET por caso, sólo para
    retornos movidos desde el corte operativo, y nunca se repite si ya se guardó.
    Es dato secundario: su fallo no cuesta el reclamo (salvo errores de la cuenta)."""
    ship_id = _envio_retorno_entregado(returned) if returned else None
    movido = _fecha_utc((returned or {}).get("last_updated"))
    if not ship_id or not movido or movido < envios_no_entregados.CORTE.isoformat():
        return None
    with get_db() as conn:
        previo = conn.execute("SELECT retorno_entregado_en FROM ml_devoluciones WHERE cuenta_ml=? AND claim_id=?",
                              (cuenta, str(claim_id))).fetchone()
    if previo and previo["retorno_entregado_en"]:
        return previo["retorno_entregado_en"]
    try:
        ship = ml_client.get_opcional(f"/shipments/{ship_id}", cuenta_ml=cuenta) or {}
    except (ml_client.MLTokenInvalido, ml_client.MLNoConectado,
            ml_client.MLNoConfigurado, ml_client.MLEscrituraProhibida):
        raise
    except ml_client.MLError:
        return None
    historial = ship.get("status_history") if isinstance(ship, dict) else None
    return _fecha_utc((historial or {}).get("date_delivered")) if isinstance(historial, dict) else None


# La regla de mediación vive en logistica_devoluciones (la comparte el router):
# stage dispute o recontact; la acción send_message_to_mediator como respaldo.
_hay_mediacion = hay_mediacion


def _actor_por_rol(rol, claim):
    """Rol del reclamo (complainant/respondent/mediator) → actor, cruzado con players."""
    if rol == "mediator":
        return "mercado_libre"
    tipos = {p.get("type") for p in (claim.get("players") or [])
             if isinstance(p, dict) and rol and p.get("role") == rol}
    return {"seller": "reluvsa", "buyer": "cliente"}.get(next(iter(tipos)), "no_identificado") if len(tipos) == 1 else "no_identificado"


def _reapertura(acciones, claim):
    """Quién reabrió el reclamo tras cerrarse (etapa recontact), según actions-history.

    Devuelve (actor, fecha_utc, motivo). La primera acción de una PARTE (no del
    mediador) en la etapa recontact; si no la hay, el return_review_fail (el vendedor
    reporta la pieza devuelta). Datos insuficientes, roles distintos empatados o fechas
    inválidas → "no_identificado": no se deduce (caso real 5630101349, 2026-12-16).
    """
    if not isinstance(acciones, list) or any(not isinstance(a, dict) for a in acciones):
        return "no_identificado", None, None
    def de_una_parte(accion):
        return accion.get("player_role") not in (None, "", "mediator")
    candidatas = ([a for a in acciones if a.get("claim_stage") == "recontact" and de_una_parte(a)]
                  or [a for a in acciones if a.get("action_name") == "return_review_fail" and de_una_parte(a)])
    if not candidatas:
        return "no_identificado", None, None
    fechas = [_fecha_utc(a.get("date_created")) for a in candidatas]
    if not all(fechas):
        return "no_identificado", None, None
    primera = min(fechas)
    empatadas = [a for a, f in zip(candidatas, fechas) if f == primera]
    roles = {a.get("player_role") for a in empatadas}
    if len(roles) != 1:
        return "no_identificado", primera, None
    rol = roles.pop()
    motivo = next((a.get("action_reason_id") for a in empatadas if a.get("action_reason_id")), None) or next(
        (a.get("action_reason_id") for a in acciones if a.get("action_name") == "return_review_fail"
         and a.get("player_role") == rol and a.get("action_reason_id")), None)
    return _actor_por_rol(rol, claim), primera, (str(motivo) if motivo else None)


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
    # Reapertura (stage recontact): status_history no dice quién la abrió;
    # actions-history sí. Sólo se pide para esos reclamos (~2%), no para todos.
    reabierta = fecha_reapertura = motivo_reapertura = None
    en_recontact = str(claim.get("stage") or "").lower() == "recontact"
    if en_recontact:
        try:
            acciones = ml_client.get_opcional(path + "/actions-history", cuenta_ml=cuenta)
        except ml_client.MLRecursoNoAutorizado:
            acciones = None  # permiso negado = sin dato; no se reintenta para siempre
        # Otro MLError (429, 500, red) se propaga ANTES del UPDATE: se conservan los
        # datos previos y el aviso queda pendiente para reintento.
        reabierta, fecha_reapertura, motivo_reapertura = _reapertura(acciones, claim)
    with get_db() as conn:
        conn.execute("""UPDATE ml_devoluciones SET mediacion_iniciada_por=?,
            mediacion_fecha_apertura=?, mediacion_historial_consultado_en=?
            WHERE cuenta_ml=? AND claim_id=?""", (actor, fecha, datetime.now(timezone.utc).isoformat(), cuenta, claim_id))
        # 🔴 La reapertura sólo se escribe en recontact: si ML saca el reclamo de esa
        # etapa, se CONSERVA quién lo reabrió (nunca se borra un dato ya obtenido).
        if en_recontact:
            conn.execute("""UPDATE ml_devoluciones SET mediacion_reabierta_por=?, mediacion_fecha_reapertura=?,
                mediacion_motivo_reapertura=? WHERE cuenta_ml=? AND claim_id=?""",
                (reabierta, fecha_reapertura, motivo_reapertura, cuenta, claim_id))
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
    detail = _traer_detail(path, claim, cuenta)
    reason_id = claim.get("reason_id")
    reason = (ml_client.get_opcional(f"/post-purchase/v1/claims/reasons/{reason_id}", cuenta_ml=cuenta)
              if reason_id else None) or {}
    action, deadline, responsable = _accion_vendedor(claim, detail)
    retorno_entregado_en = _fecha_retorno_entregado(cuenta, claim_id, returned)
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
        revision_limite = limite_revision(claim)
        revision_atendida = _revision_atendida(conn, cuenta, claim_id, claim, revision_limite)
        conn.execute("""INSERT INTO ml_devoluciones
            (cuenta_ml, claim_id, order_id, pack_id, return_id, estado_ml, estado_devolucion,
             accion_pendiente, fecha_limite, unidades_reclamadas, motivo, reason_id, detalle,
             creado_ml, actualizado_ml, raw_claim, raw_return, productos_json, mediacion,
             mediacion_iniciada_por, mediacion_fecha_apertura, mediacion_historial_consultado_en, logistica_consultada_en,
             vencimiento_responsable, raw_detail, retorno_entregado_en,
             revision_fecha_limite, revision_atendida_en)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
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
             vencimiento_responsable=excluded.vencimiento_responsable,
             raw_detail=excluded.raw_detail,
             retorno_entregado_en=COALESCE(excluded.retorno_entregado_en, ml_devoluciones.retorno_entregado_en),
             revision_fecha_limite=COALESCE(excluded.revision_fecha_limite, ml_devoluciones.revision_fecha_limite),
             revision_atendida_en=excluded.revision_atendida_en,
             mediacion_iniciada_por=ml_devoluciones.mediacion_iniciada_por""",
            (cuenta, str(claim_id), str(order_id) if order_id else None,
             str(pack_id) if pack_id else None, str(returned.get("id")) if returned and returned.get("id") else None,
             claim.get("status"), returned.get("status") if returned else None,
             action, deadline, claim.get("claimed_quantity"), str(reason_text) if reason_text else None,
             reason_id, detail.get("description"), claim.get("date_created"),
             claim.get("last_updated") or now, json.dumps(claim, ensure_ascii=False),
             json.dumps(returned, ensure_ascii=False) if returned else None,
             json.dumps(productos, ensure_ascii=False), int(_hay_mediacion(claim)),
             None, None, None, now, responsable,
             json.dumps(_recortar_detail(detail), ensure_ascii=False) if detail else None,
             retorno_entregado_en, revision_limite, revision_atendida))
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
        rows = conn.execute("""SELECT claim_id, raw_claim, raw_return, logistica_consultada_en, estado_ml
            FROM ml_devoluciones WHERE cuenta_ml=? AND origen='reclamo'""", (cuenta,)).fetchall()
        for row in rows:
            last = _fecha_utc(row["logistica_consultada_en"])
            estado = normalizar_devolucion(row["raw_return"])["estado_logistico"]
            # 🔴 Todo reclamo ABIERTO se refresca cada 6 h (2026-12-08): una mediación que
            # ML cierra sale de las dos búsquedas de reconciliar y, sin webhook, se
            # quedaba "opened" para siempre (5621738121). También mueve la fecha límite.
            activo = estado in ("preparacion", "en_camino", "incidencia") or row["estado_ml"] == "opened"
            # Cerrado con la pieza por revisar: se verifica si ML ya retiró la acción
            # (atendida o vencida). Con tope, para no consultarlo para siempre, pero al
            # menos UNA consulta posterior al límite (lo guardado puede ser viejo).
            limite = None if activo else limite_revision(row["raw_claim"])
            activo = activo or bool(limite and (
                now < datetime.fromisoformat(limite) + SEGUIMIENTO_REVISION
                or (last and datetime.fromisoformat(last) < datetime.fromisoformat(limite))))
            if last and (not activo or now - datetime.fromisoformat(last) < timedelta(hours=6)):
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
