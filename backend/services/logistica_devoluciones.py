"""Contrato de retornos ML: sólo estados explícitos del envío, nunca del reclamo.

Referencia: developers.mercadolibre.com.mx/es_mx/gestionar-devoluciones.
La salida es una allowlist sin direcciones ni nombres de destinatarios.
"""
import json

ESTADOS = {
    "pending": "preparacion", "ready_to_ship": "preparacion",
    "shipped": "en_camino", "delivered": "entregado",
    "not_delivered": "incidencia", "cancelled": "cancelado",
}
TIPOS_RETORNO = {"return", "return_from_triage"}
# Etapas del reclamo en las que interviene Mercado Libre: la mediación (dispute) y la
# reapertura tras cerrarse (recontact; p. ej. el vendedor reporta la pieza devuelta).
ETAPAS_MEDIACION = {"dispute", "recontact"}


def hay_mediacion(claim):
    """La mediación la determina ML: stage primero, acción disponible como respaldo."""
    claim = claim if isinstance(claim, dict) else {}
    stage = claim.get("stage")
    if stage:
        return str(stage).lower() in ETAPAS_MEDIACION
    return any((a.get("action") or "").lower() == "send_message_to_mediator"
               for p in claim.get("players") or [] if isinstance(p, dict)
               for a in p.get("available_actions") or [] if isinstance(a, dict))


def _texto(value):
    return str(value) if isinstance(value, (str, int)) and not isinstance(value, bool) else None


def normalizar_devolucion(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = None
    raw = raw if isinstance(raw, dict) else {}
    shipments = raw.get("shipments")
    legacy = not isinstance(shipments, list)
    if legacy:
        shipments = [raw["shipping"]] if isinstance(raw.get("shipping"), dict) else []
    envios = []
    for shipment in shipments:
        shipment = shipment if isinstance(shipment, dict) else {}
        tipo = _texto(shipment.get("type")) or ("return" if legacy else None)
        estado = _texto(shipment.get("status"))
        destino = shipment.get("destination")
        destino = destino.get("name") if isinstance(destino, dict) else destino
        # Legacy documenta destination como nombre en la raíz del retorno.
        if legacy and destino is None:
            destino = raw.get("destination")
        envios.append({
            "id": _texto(shipment.get("shipment_id") if shipment.get("shipment_id") is not None else shipment.get("id")),
            "tipo": tipo, "destino": _texto(destino), "estado": estado,
            "seguimiento": _texto(shipment.get("tracking_number")),
            "estado_logistico": ESTADOS.get(estado, "desconocido") if tipo in TIPOS_RETORNO else "desconocido",
        })
    estados = {s["estado_logistico"] for s in envios}
    # Cualquier tramo de retorno explícitamente shipped mantiene el caso en camino.
    # Un tramo desconocido impide afirmar que todos los tramos han terminado.
    clasificacion = next((e for e in ("en_camino", "incidencia", "preparacion", "desconocido", "entregado", "cancelado") if e in estados), "desconocido")
    return {"estado_logistico": clasificacion, "envios": envios}


# ── ¿La pieza regresa físicamente? (pedido de la junta del 2026-12-08) ──────────
# Un reclamo con retorno vencido/cancelado, o un paquete perdido, NO es una
# devolución aunque ML haya creado el trámite. Se clasifica AL SERVIR: no se
# borra nada y los casos guardados se corrigen solos cuando cambia su estado.
# 🔴 Ante un estado que no conocemos, se MUESTRA: esconder una devolución real es
# peor que mostrar una que sobra.
SUBESTADOS_SIN_RETORNO = {
    "lost": "Paquete perdido: no regresa",
    "damaged": "Paquete dañado: no regresa",
    "stolen": "Paquete robado: no regresa",
    "destroyed": "Paquete destruido: no regresa",
    "return_failed": "Falló el regreso del paquete",
}
RESOLUCIONES_SIN_RETORNO = {
    "prefered_to_keep_product": "El comprador se quedó la pieza",
    "worked_out_with_seller": "Se resolvió con el vendedor",
    "opened_claim_by_mistake": "Reclamo abierto por error",
    "coverage_decision": "Mercado Libre lo resolvió sin retorno",
}
STATUS_RETORNO_TERMINADO = {"failed", "closed", "expired", "cancelled"}


def _json(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            return {}
    return raw if isinstance(raw, dict) else {}


def clasificar_devolucion_fisica(origen, raw_claim, raw_return, raw_envio, estado_logistico):
    """{"devolucion_fisica": bool, "sin_devolucion_motivo": str|None}."""
    def sin(motivo):
        return {"devolucion_fisica": False, "sin_devolucion_motivo": motivo}
    fisica = {"devolucion_fisica": True, "sin_devolucion_motivo": None}
    if origen == "envio":
        motivo = SUBESTADOS_SIN_RETORNO.get(_texto(_json(raw_envio).get("substatus")))
        return sin(motivo) if motivo else fisica
    claim = _json(raw_claim)
    retorno = _json(raw_return)
    if not retorno:
        # Un reclamo ABIERTO puede no tener retorno todavía (ML aún no lo crea): se
        # muestra. Sólo el cerrado sin retorno (los de 2022) no es devolución.
        return sin("Reclamo cerrado sin datos de retorno") if claim.get("status") == "closed" else fisica
    status = _texto(retorno.get("status"))
    resolucion = _json(claim.get("resolution")).get("reason")
    if estado_logistico == "cancelado":
        if status == "expired":
            return sin("Retorno vencido: el comprador no envió la pieza")
        return sin(RESOLUCIONES_SIN_RETORNO.get(resolucion, "Retorno cancelado"))
    if estado_logistico == "desconocido" and status in STATUS_RETORNO_TERMINADO:
        if retorno.get("subtype") == "low_cost" or resolucion == "low_cost":
            return sin("Mercado Libre reembolsó sin pedir la pieza")
        if status == "expired":
            return sin("Retorno vencido: el comprador no envió la pieza")
        return sin(RESOLUCIONES_SIN_RETORNO.get(resolucion, "Retorno fallido"))
    return fisica


# ── Fecha de vencimiento (2026-12-08; plazo de revisión de ML desde 2026-12-31) ──
# VENCIMIENTO = el plazo del VENDEDOR (RELUVSA/NEREUS), siempre con la fecha de ML:
#   - revision : reclamo CERRADO con la pieza devuelta por revisar. ML lo manda en el
#     due_date de return_review_ok (3 días hábiles desde la llegada, con sus feriados).
#   - respuesta: reclamo ABIERTO cuyo turno es del vendedor.
# El plazo del comprador o del mediador NO es vencimiento: va en plazo_otro.
# 🔴 Nunca se calcula una fecha: sin due_date de ML no hay vencimiento.
ACCIONES_REVISION = {"return_review_ok", "return_review_unified_ok"}


def _utc(valor):
    from datetime import datetime, timezone
    try:
        dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
    except (ValueError, TypeError, AttributeError):
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def _acciones_revision(claim):
    claim = claim if isinstance(claim, dict) else _json(claim)
    if not isinstance(claim, dict) or claim.get("status") != "closed":
        return []
    return [a for p in claim.get("players") or [] if isinstance(p, dict)
            and p.get("role") == "respondent" and p.get("type") == "seller"
            for a in p.get("available_actions") or [] if isinstance(a, dict)
            and a.get("action") in ACCIONES_REVISION]


def pide_revision(claim):
    """ML todavía pide revisar la pieza devuelta (aunque no informe la fecha)."""
    return bool(_acciones_revision(claim))


def limite_revision(claim):
    """Fecha límite UTC (ISO) para revisar la pieza devuelta, o None si ML no la informa."""
    fechas = [f for f in (_utc(a.get("due_date")) for a in _acciones_revision(claim)) if f]
    return min(fechas).isoformat() if fechas else None


def calcular_vencimiento(origen, estado_ml, fecha_limite, responsable,
                         revision_fecha_limite=None, revision_atendida_en=None):
    """Plazo del vendedor (vencimiento*) y, aparte, el de la otra parte (plazo_otro*)."""
    res = {"vencimiento": None, "vencimiento_tipo": None, "vencimiento_responsable": None,
           "plazo_otro": None, "plazo_otro_responsable": None}
    if origen == "envio":
        return res  # sin reclamo no hay plazo
    if estado_ml == "opened":
        if _utc(fecha_limite):
            if responsable == "reluvsa":
                res.update(vencimiento=fecha_limite, vencimiento_tipo="respuesta", vencimiento_responsable="reluvsa")
            else:
                res.update(plazo_otro=fecha_limite, plazo_otro_responsable=responsable or "no_identificado")
    elif _utc(revision_fecha_limite) and not revision_atendida_en:
        res.update(vencimiento=revision_fecha_limite, vencimiento_tipo="revision", vencimiento_responsable="reluvsa")
    return res


def clave_urgencia(item, ahora):
    """Orden de la tabla: (0) sin revisar con vencimiento, de la fecha más antigua
    (vencidos) a la más lejana; (1) abiertos sin plazo nuestro, por el plazo de la otra
    parte; (2) revisados, cerrados sin plazo y No entregado."""
    cid = item.get("claim_id") or ""
    if not item.get("revisado"):
        venc = _utc(item.get("vencimiento"))
        if venc:
            return (0, venc.timestamp(), cid)
        if item.get("origen") != "envio" and item.get("estado_ml") == "opened":
            otro = _utc(item.get("plazo_otro"))
            return (1, otro.timestamp() if otro else float("inf"), cid)
    return (2, 0, cid)
