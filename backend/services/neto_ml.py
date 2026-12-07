"""
"Total (MXN)" de una venta = lo que RELUVSA recibe, tal como lo ve Gaby en ML.

ML NO manda ese número en ningún campo (verificado 2026-12-07 contra /orders,
/packs, /collections, /shipments, /shipments/{id}/costs|payments y la API de
facturación). El Total de ML es una SUMA DE MOVIMIENTOS, y la fórmula que lo
reproduce al centavo es:

    total_neto = total_amount − reembolsos                    (ingresos por productos)
               − Σ cargos CHARGE de facturación (CV venta, CXD envío, …)
               + Σ BONUS de facturación (anulaciones de cargo: BV, BXD, …)
               − Σ retenciones ISR/IVA (tax_details: original − refunded)
               + Σ pagos de envío del comprador (/shipments/{id}/payments)

Casos reales que la fijaron (docs/total-neto-billing.md):
- 2000016376128717: 418.30 − 54.38 − 56.00 − 37.87 + 0     = 270.05
- 2000016261885023: 404.10 − 64.66 − 146.60 − 36.58 + 79  = 235.26
- 2000019697541238: sin cargos ni retenciones               = 1,209.52

🔴 NO volver a `net_received_amount` de /collections como fuente principal: es
inconsistente — a veces ya descuenta el cargo de envío (CXD) y a veces no, y
nunca suma el pago de envío del comprador (es un pago APARTE, del envío).
Sólo se usa como valor PROVISIONAL cuando la facturación aún no publica los
cargos de una venta que sí los tiene (sale_fee > 0).

Todo el tráfico sale por ml_client (SOLO GET).
"""
import time
from typing import Callable, Dict, Iterable, Optional, Tuple

from services import ml_client

BILLING_PATH = "/billing/integration/group/ML/order/details"
LOTE_BILLING = 50
# El servicio de facturación se satura con facilidad (400 con "[429]"): esperas
# crecientes de 3, 6, 9 y 12 s antes de rendirse.
REINTENTOS_LIMITE = 4
ESPERA_BASE_SEG = 3
# Lotes seguidos agotando los reintentos por saturación antes de cortar la revisión.
CORTE_SATURACION_LOTES = 2
PAUSA_ENTRE_LOTES_SEG = 1

FUENTE_BILLING = "billing"
FUENTE_PROVISIONAL = "provisional"

# Pagos que movieron dinero de verdad. Los demás (pending, rejected, cancelled…)
# no cuentan como ingreso.
_ESTADOS_PAGO_CON_DINERO = {"approved", "refunded", "partially_refunded", "charged_back"}
_ESTADOS_PAGO_SIN_DINERO = {"rejected", "cancelled", "pending", "in_process"}


# ---------------------------------------------------------------------------
# Llamadas a la API (sólo GET por ml_client)
# ---------------------------------------------------------------------------

def _billing_lote(ids, cuenta_ml: str, espera: Callable[[float], None]) -> dict:
    for intento in range(REINTENTOS_LIMITE + 1):
        try:
            return ml_client.get(BILLING_PATH, params={"order_ids": ",".join(ids)},
                                 cuenta_ml=cuenta_ml) or {}
        except ml_client.MLLimiteInterno:
            if intento >= REINTENTOS_LIMITE:
                raise
            espera(ESPERA_BASE_SEG * (intento + 1))
    return {}


def traer_billing(order_ids: Iterable, cuenta_ml: str = "principal",
                  espera: Callable[[float], None] = time.sleep) -> Dict[str, dict]:
    """{order_id: resultado de facturación}. Las órdenes SIN cargos no vienen en
    la respuesta (ML sólo devuelve las que tienen movimientos). Lanza MLError si
    un lote falla: el llamador NO debe escribir nada en ese caso."""
    ids = []
    for oid in order_ids:
        if oid is not None and str(oid) not in ids:
            ids.append(str(oid))
    resultado: Dict[str, dict] = {}
    for i in range(0, len(ids), LOTE_BILLING):
        data = _billing_lote(ids[i:i + LOTE_BILLING], cuenta_ml, espera)
        for r in data.get("results") or []:
            if r.get("order_id") is not None:
                resultado[str(r["order_id"])] = r
    return resultado


def traer_pagos_envio(ship_id, seller_id: Optional[str], cuenta_ml: str = "principal") -> float:
    """Lo que el comprador pagó por el envío y que ML acredita al vendedor (un pago
    APARTE, ligado al envío y no a la orden). 0.0 si no hay."""
    pagos = ml_client.get_opcional(f"/shipments/{ship_id}/payments", cuenta_ml=cuenta_ml) or []
    total = 0.0
    for p in pagos if isinstance(pagos, list) else []:
        if p.get("status") != "approved":
            continue
        if seller_id and p.get("user_id") is not None and str(p["user_id"]) != str(seller_id):
            continue
        total += float(p.get("amount") or 0)
    return round(total, 2)


# ---------------------------------------------------------------------------
# Fórmula (pura, sin red)
# ---------------------------------------------------------------------------

def desglose_billing(billing: Optional[dict]) -> dict:
    """Suma los movimientos de facturación de UNA orden."""
    cargos = bonos = impuestos = 0.0
    envio_comprador = 0.0
    tiene_cargo_envio = False
    for d in (billing or {}).get("details") or []:
        ci = d.get("charge_info") or {}
        monto = float(ci.get("detail_amount") or 0)
        tipo = ci.get("detail_type")
        if tipo == "CHARGE":
            cargos += monto
        elif tipo == "BONUS":
            bonos += monto
        if ci.get("detail_sub_type") == "CXD":
            tiene_cargo_envio = True
            envio_comprador = max(envio_comprador,
                                  float((d.get("shipping_info") or {}).get("receiver_shipping_cost") or 0))
    for p in (billing or {}).get("payment_info") or []:
        # Cada intento de pago RECHAZADO repite sus retenciones en facturación;
        # sólo retiene ML sobre el pago que entró (2000019919486214: 2 intentos,
        # restarlas dos veces daba 282.38 en vez de 328.08).
        if p.get("status") in _ESTADOS_PAGO_SIN_DINERO:
            continue
        for t in p.get("tax_details") or []:
            impuestos += float(t.get("original_amount") or 0) - float(t.get("refunded_amount") or 0)
    return {
        "cargos": round(cargos, 2),
        "bonos": round(bonos, 2),
        "impuestos": round(impuestos, 2),
        # El comprador pagó parte del envío: ML lo cobra dentro del CXD y lo
        # devuelve en un pago aparte. Sólo cuenta en la orden que lleva el CXD,
        # para no sumarlo N veces en un carrito de N órdenes.
        "envio_comprador_esperado": round(envio_comprador, 2) if tiene_cargo_envio else 0.0,
    }


def ingresos_orden(order: dict) -> Optional[float]:
    """Ingresos por productos ya descontados los reembolsos. None si la orden no
    tiene un pago que haya movido dinero (no hay nada que reportar)."""
    total = order.get("total_amount")
    if total is None:
        return None
    pagos = [p for p in order.get("payments") or [] if p.get("status") in _ESTADOS_PAGO_CON_DINERO]
    if order.get("payments") and not pagos:
        return None
    reembolsado = sum(float(p.get("transaction_amount_refunded") or 0) for p in pagos)
    return round(max(float(total) - reembolsado, 0.0), 2)


def tiene_cargo_por_venta(order: dict) -> bool:
    return any((i.get("sale_fee") or 0) > 0 for i in order.get("order_items") or [])


def calcular_neto(ingresos: Optional[float], billing: Optional[dict], pagos_envio: float,
                  cargo_pendiente: bool, neto_provisional: Optional[float],
                  cupones_vendedor: float = 0.0) -> Tuple[Optional[float], Optional[str]]:
    """(monto, fuente). Devuelve (None, None) si no hay dato confiable: el
    llamador conserva lo que ya había (nunca se escribe 0.0 por falta de dato).

    `cupones_vendedor`: cupones que paga el vendedor. NO vienen restados en
    total_amount ni en facturación, pero ML los descuenta del pago."""
    if ingresos is None:
        return None, None
    if ingresos <= 0:
        cupones_vendedor = 0.0   # venta reembolsada: no hay pago del que descontar
    if not billing:
        if cargo_pendiente:
            # ML ya dijo que hay comisión pero facturación aún no la publica.
            if neto_provisional is None:
                return None, None
            return round(neto_provisional, 2), FUENTE_PROVISIONAL
        return round(ingresos - cupones_vendedor + pagos_envio, 2), FUENTE_BILLING
    d = desglose_billing(billing)
    neto = ingresos - d["cargos"] + d["bonos"] - d["impuestos"] - cupones_vendedor + pagos_envio
    return round(neto, 2), FUENTE_BILLING


# ---------------------------------------------------------------------------
# Orquestación por orden
# ---------------------------------------------------------------------------

def _neto_collections(order: dict, cuenta_ml: str) -> Optional[float]:
    nets = []
    for pago in order.get("payments") or []:
        if not pago.get("id"):
            continue
        col = ml_client.get_opcional(f"/collections/{pago['id']}", cuenta_ml=cuenta_ml)
        if col and col.get("net_received_amount") is not None:
            nets.append(col["net_received_amount"])
    return round(sum(nets), 2) if nets else None


def traer_cupones_vendedor(order: dict, cuenta_ml: str = "principal") -> float:
    """Cupones que ML le COBRÓ al vendedor: Σ `coupon_fee` de /collections de los
    pagos aprobados. Sólo se consulta si la orden trae `order_has_discount` o algún
    pago trae `coupon_amount > 0` (los demás no tienen cupón).

    🔴 `coupon_fee` es el único dato confiable (2026-12-07, ventas reales):
    - /orders/{id}/discounts lista cupones que ML NO cobró (2000019916371306:
      cupón de $20 listado, coupon_fee 0, Total = 838.47);
    - en carritos el pago trae coupon_amount=0 aunque ML SÍ lo cobró
      (2000019928371780: coupon_fee 20).
    Las ofertas de precio (type=discount) ya vienen restadas en total_amount."""
    pagos = [p for p in order.get("payments") or [] if p.get("status") == "approved" and p.get("id")]
    anuncia = "order_has_discount" in (order.get("tags") or []) or any(
        float(p.get("coupon_amount") or 0) > 0 for p in pagos)
    if not anuncia:
        return 0.0
    total = 0.0
    for p in pagos:
        col = ml_client.get_opcional(f"/collections/{p['id']}", cuenta_ml=cuenta_ml)
        if col is not None and col.get("coupon_fee") is not None:
            total += float(col.get("coupon_fee") or 0)
        else:
            total += float(p.get("coupon_amount") or 0)   # sin collection: lo que dice el pago
    return round(total, 2)


def neto_de_orden(order: dict, billing: Optional[dict], seller_id: Optional[str],
                  cuenta_ml: str = "principal") -> Tuple[Optional[float], Optional[str]]:
    """Calcula el Total de una orden con su resultado de facturación ya traído
    (traer_billing se pide por lotes: una llamada por página de órdenes)."""
    ingresos = ingresos_orden(order)
    if ingresos is None:
        return None, None
    pagos_envio = 0.0
    if desglose_billing(billing)["envio_comprador_esperado"] > 0:
        ship_id = (order.get("shipping") or {}).get("id")
        if ship_id:
            pagos_envio = traer_pagos_envio(ship_id, seller_id, cuenta_ml)
    cargo_pendiente = not billing and tiene_cargo_por_venta(order)
    provisional = _neto_collections(order, cuenta_ml) if cargo_pendiente else None
    # Cupón cobrado al vendedor: sólo consulta /collections si la orden lo anuncia.
    cupones = 0.0
    if not cargo_pendiente and ingresos > 0:
        cupones = traer_cupones_vendedor(order, cuenta_ml)
    return calcular_neto(ingresos, billing, pagos_envio, cargo_pendiente, provisional, cupones)


# ---------------------------------------------------------------------------
# Re-consulta de ventas ya guardadas (sync diaria + script del histórico)
# ---------------------------------------------------------------------------

def ventas_a_recalcular(conn, cuenta_ml: str, desde: str, hasta: Optional[str] = None,
                        incluir_canceladas: bool = True) -> list:
    """Ventas de `cuenta_ml` con fecha_venta >= desde, con el envío que las cubre
    (directo o por carrito: ENVIO_CUBRE_VENTA, pack_id contra pack_id)."""
    from services.envio_pack import ENVIO_CUBRE_VENTA
    filtros = ["v.cuenta_ml = ?", "v.fecha_venta >= ?"]
    params = [cuenta_ml, desde]
    if hasta:
        filtros.append("v.fecha_venta < ?")
        params.append(hasta)
    if not incluir_canceladas:
        filtros.append("(v.estado IS NULL OR v.estado != 'Cancelada')")
    filas = conn.execute(
        f"""SELECT v.num_venta_origen, v.total, v.total_neto, v.total_neto_fuente, v.estado,
                   (SELECT MIN(e.num_envio_origen) FROM envios_colecta e
                     WHERE {ENVIO_CUBRE_VENTA}) AS ship_id
            FROM ventas_ml v
            WHERE {' AND '.join(filtros)}
            ORDER BY v.fecha_venta""",
        params,
    ).fetchall()
    return [dict(f) for f in filas]


def recalcular_netos(filas: list, cuenta_ml: str, seller_id: Optional[str], traer_orden: bool,
                     aplicar: bool, espera: Callable[[float], None] = time.sleep,
                     al_terminar_lote: Optional[Callable[[], None]] = None) -> dict:
    """Recalcula el Total de ventas ya guardadas.

    - traer_orden=True (script del histórico): pide /orders/{id} para conocer
      reembolsos y comisión. Es la vía exacta.
    - traer_orden=False (re-consulta diaria): sólo revisa (y pide la orden de) las
      ventas a las que facturación ya les publicó movimientos. Sirve para el cargo
      de envío (CXD), que ML publica horas después de la venta. Las canceladas no
      van por aquí: el incremental las re-trae al cambiar la orden.

    Nunca degrada: (None, None) no escribe. Devuelve estadísticas y los cambios.
    """
    from database import get_db
    stats = {"revisadas": 0, "cambian": 0, "iguales": 0, "sin_dato": 0, "errores": 0,
             "detalle_errores": [], "cambios": []}
    ahora = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    saturados_seguidos = 0

    for i in range(0, len(filas), LOTE_BILLING):
        lote = filas[i:i + LOTE_BILLING]
        if i:
            espera(PAUSA_ENTRE_LOTES_SEG)   # facturación tiene un límite de tasa estricto
        try:
            billing = traer_billing([f["num_venta_origen"] for f in lote], cuenta_ml, espera)
            saturados_seguidos = 0
        except Exception as e:
            stats["errores"] += len(lote)
            stats["detalle_errores"] = stats["detalle_errores"][-4:] + [f"facturación: {type(e).__name__}: {e}"]
            if isinstance(e, ml_client.MLLimiteInterno):
                saturados_seguidos += 1
                if saturados_seguidos >= CORTE_SATURACION_LOTES:
                    # Facturación sigue saturada: no insistir lote tras lote. Lo que
                    # falta se reintenta en la próxima revisión.
                    stats["detalle_errores"] = stats["detalle_errores"][-4:] + [
                        f"facturación saturada {saturados_seguidos} lotes seguidos: se corta la revisión"]
                    break
            continue

        escrituras = []
        for f in lote:
            oid = str(f["num_venta_origen"])
            stats["revisadas"] += 1
            b = billing.get(oid)
            try:
                if not traer_orden and not b:
                    # Re-consulta diaria: sin movimientos en facturación no hay
                    # nada nuevo que aprender de esta venta.
                    stats["sin_dato"] += 1
                    continue
                # La orden completa: reembolsos, comisión y cupones viven ahí.
                order = ml_client.get(f"/orders/{oid}", cuenta_ml=cuenta_ml)
                monto, fuente = neto_de_orden(order, b, seller_id, cuenta_ml)
            except Exception as e:
                stats["errores"] += 1
                stats["detalle_errores"] = stats["detalle_errores"][-4:] + [f"orden {oid}: {type(e).__name__}: {e}"]
                continue
            if monto is None:
                stats["sin_dato"] += 1
                continue
            previo = f.get("total_neto")
            # "cambian" = cambia el MONTO. Igual se escribe (fuente y fecha de revisión).
            if previo is not None and abs(float(previo) - monto) < 0.005:
                stats["iguales"] += 1
            else:
                stats["cambian"] += 1
                stats["cambios"].append((oid, previo, monto, fuente))
            escrituras.append((monto, fuente, ahora, cuenta_ml, oid))

        if aplicar and escrituras:
            with get_db() as conn:
                conn.executemany(
                    """UPDATE ventas_ml SET total_neto=?, total_neto_fuente=?, total_neto_revisado_en=?
                       WHERE cuenta_ml=? AND num_venta_origen=?""",
                    escrituras,
                )
        if al_terminar_lote:
            al_terminar_lote()   # heartbeat de la corrida (o progreso del script)
    return stats
