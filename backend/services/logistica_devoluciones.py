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


# ── Fecha de vencimiento (2026-12-08) ───────────────────────────────────────────
# Dos plazos distintos, ambos de RELUVSA o visibles para ella:
#   - respuesta: fecha límite del reclamo ABIERTO (detail.due_date / acción del
#     vendedor), con quién debe actuar.
#   - revision : plazo para revisar la pieza devuelta. ML NO lo manda en ningún campo
#     (11 GET de diagnóstico); lo calcula desde la entrega del retorno al vendedor.
# ⬜ DIAS_REVISION queda en None hasta calibrarlo con la fecha que Gaby ve en ML para
#    el reclamo 5610422562 (retorno entregado 2026-11-30 12:17 MX). Con None, la fecha
#    de revisión NO se muestra: inventar un plazo es peor que no mostrarlo.
DIAS_REVISION = None


def calcular_vencimiento(origen, estado_ml, fecha_limite, responsable, retorno_entregado_en,
                         dias_revision=None):
    """{"vencimiento", "vencimiento_tipo", "vencimiento_responsable"} del caso."""
    from datetime import datetime, timedelta, timezone
    vacio = {"vencimiento": None, "vencimiento_tipo": None, "vencimiento_responsable": None}
    if origen == "envio":
        return vacio  # sin reclamo no hay plazo
    dias = DIAS_REVISION if dias_revision is None else dias_revision
    candidatos = []
    if estado_ml == "opened" and fecha_limite:
        candidatos.append((fecha_limite, "respuesta", responsable or "no_identificado"))
    if dias and retorno_entregado_en:
        try:
            entrega = datetime.fromisoformat(retorno_entregado_en.replace("Z", "+00:00"))
            if entrega.tzinfo is None:
                entrega = entrega.replace(tzinfo=timezone.utc)
            revision = (entrega.astimezone(timezone.utc) + timedelta(days=dias)).isoformat()
            candidatos.append((revision, "revision", "reluvsa"))
        except (ValueError, TypeError, AttributeError):
            pass
    if not candidatos:
        return vacio
    def utc(valor):
        dt = datetime.fromisoformat(valor.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    validos = []
    for fecha, tipo, quien in candidatos:
        try:
            validos.append((utc(fecha), fecha, tipo, quien))
        except (ValueError, TypeError, AttributeError):
            continue
    if not validos:
        return vacio
    _, fecha, tipo, quien = min(validos)
    return {"vencimiento": fecha, "vencimiento_tipo": tipo, "vencimiento_responsable": quien}


def clave_urgencia(item, ahora):
    """Orden de la tabla: (0) con vencimiento, de la fecha más antigua (vencidos) a la
    más lejana; (1) reclamos abiertos sin fecha; (2) cerrados y No entregado."""
    from datetime import datetime, timezone
    venc = item.get("vencimiento")
    if venc:
        try:
            dt = datetime.fromisoformat(venc.replace("Z", "+00:00"))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
            return (0, dt.timestamp(), item.get("claim_id") or "")
        except (ValueError, TypeError):
            pass
    abierto = item.get("origen") != "envio" and item.get("estado_ml") == "opened"
    return (1 if abierto else 2, 0, item.get("claim_id") or "")
