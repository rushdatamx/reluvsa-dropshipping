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
