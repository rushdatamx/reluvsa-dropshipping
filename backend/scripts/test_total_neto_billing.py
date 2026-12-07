"""Regresión del "Total (MXN)" calculado con la API de facturación de ML.

Fija la fórmula de services/neto_ml.py con los datos REALES de las ventas que
reportó Gaby (2026-12-07) y las trampas del diseño. Sin red: httpx.MockTransport.

Uso: backend/.venv/bin/python backend/scripts/test_total_neto_billing.py
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

_tmpdb = tempfile.mktemp(suffix=".db")
os.environ["DATABASE_PATH"] = _tmpdb
os.environ["ML_CLIENT_ID"] = "TEST_APP_ID"
os.environ["ML_CLIENT_SECRET"] = "TEST_APP_SECRET"
sys.path.insert(0, str(Path(__file__).parent.parent))

import httpx  # noqa: E402

import database  # noqa: E402
from services import ml_client, neto_ml  # noqa: E402

SELLER = "389112733"


def ok(cond, msg):
    print(("✅" if cond else "❌") + " " + msg)
    if not cond:
        raise SystemExit(1)


def _detalle(sub, monto, tipo="CHARGE", envio_comprador=0):
    return {"charge_info": {"detail_type": tipo, "detail_sub_type": sub, "detail_amount": monto},
            "shipping_info": {"receiver_shipping_cost": envio_comprador}}


def _impuestos(isr, iva, reemb_isr=0, reemb_iva=0):
    return [{"tax_details": [
        {"original_amount": isr, "refunded_amount": reemb_isr, "mov_financial_entity": "isr"},
        {"original_amount": iva, "refunded_amount": reemb_iva, "mov_financial_entity": "iva"},
    ]}]


def _orden(oid, total, ship=None, sale_fee=None, pagos=None):
    return {"id": oid, "total_amount": total,
            "order_items": [{"sale_fee": sale_fee, "quantity": 1}],
            "payments": pagos if pagos is not None else [
                {"id": f"P{oid}", "status": "approved", "transaction_amount": total,
                 "transaction_amount_refunded": 0.0}],
            "shipping": {"id": ship} if ship else {}}


# --- Datos REALES (producción, 2026-12-07) ---
# Venta 1: pack 2000016376128717 → ML muestra 270.05; /collections decía 326.05.
O1 = _orden("2000019908161916", 418.3, ship="48690689164", sale_fee=54.38)
B1 = {"order_id": 2000019908161916, "payment_info": _impuestos(9.02, 28.85),
      "details": [_detalle("CV", 54.38), _detalle("CXD", 56.0)]}
# Venta 2: pack 2000016261885023 → ML muestra 235.26; /collections decía 156.26.
# El comprador pagó $79 de envío: ML lo cobra dentro del CXD y lo regresa aparte.
O2 = _orden("2000019779293836", 404.1, ship="48632462288", sale_fee=64.66)
B2 = {"order_id": 2000019779293836, "payment_info": _impuestos(8.71, 27.87),
      "details": [_detalle("CV", 64.66, envio_comprador=79), _detalle("CXD", 146.6, envio_comprador=79)]}
# Venta 3: sin comisión ni retenciones (facturación no la devuelve) → ML muestra 1,209.52.
O3 = _orden("2000019697541238", 1209.52, ship="SHIP-3", sale_fee=None)
# Venta cancelada y reembolsada: ML anula los cargos (BONUS) y regresa el dinero.
O4 = _orden("2000019400892844", 660.77, ship="SHIP-4", sale_fee=79.29, pagos=[
    {"id": "P4", "status": "refunded", "transaction_amount": 660.77, "transaction_amount_refunded": 660.77}])
B4 = {"order_id": 2000019400892844, "payment_info": _impuestos(15.0, 44.81, 15.0, 44.81),
      "details": [_detalle("CXD", 139.5), _detalle("CV", 79.29),
                  _detalle("BXD", 139.5, "BONUS"), _detalle("BV", 79.29, "BONUS")]}

SHIP_PAYMENTS = {
    "48632462288": [{"amount": 79, "user_id": int(SELLER), "payment_id": 190543330321, "status": "approved"}],
    "48690689164": [],
}
COLLECTIONS = {}
BILLING = {}
# /discounts NO se consulta: lista cupones que ML no cobra al vendedor. Si el
# código vuelve a pedirlo, este contador lo delata.
LLAMADAS_DISCOUNTS = [0]
LIMITE_429 = [0]
LLAMADAS = {"billing": 0, "limite": 0, "ship_payments": 0, "oauth": 0}
LIMITE_PENDIENTE = [0]


def _handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path == "/oauth/token":
        LLAMADAS["oauth"] += 1
        return httpx.Response(500, json={})
    if path == neto_ml.BILLING_PATH:
        LLAMADAS["billing"] += 1
        if LIMITE_PENDIENTE[0] > 0:
            LIMITE_PENDIENTE[0] -= 1
            LLAMADAS["limite"] += 1
            return httpx.Response(400, json={
                "status": 400, "type": "BAD_REQUEST_ERROR",
                "message": "Error getting data from [REPORTING_CORE_API][ML_DETAILS_BY_ORDER][429]"})
        if LIMITE_429[0] > 0:
            LIMITE_429[0] -= 1
            return httpx.Response(429, json={"message": "too many requests"})
        if BILLING.get("__caido__"):
            return httpx.Response(500, json={"message": "boom"})
        ids = request.url.params.get("order_ids", "").split(",")
        res = [BILLING[i] for i in ids if i in BILLING]
        return httpx.Response(200, json={"offset": 0, "limit": 250, "total": len(res), "results": res})
    if path.startswith("/orders/") and path.endswith("/discounts"):
        LLAMADAS_DISCOUNTS[0] += 1
        return httpx.Response(200, json={"details": [{"type": "coupon",
                                                      "items": [{"amounts": {"seller": 20.0}}]}]})
    if path.startswith("/shipments/") and path.endswith("/payments"):
        LLAMADAS["ship_payments"] += 1
        return httpx.Response(200, json=SHIP_PAYMENTS.get(path.split("/")[2], []))
    if path.startswith("/collections/"):
        col = COLLECTIONS.get(path.split("/")[2])
        return httpx.Response(200, json=col) if col else httpx.Response(404, json={})
    if path.startswith("/orders/"):
        oid = path.split("/")[2]
        for o in (O1, O2, O3, O4):
            if o["id"] == oid:
                return httpx.Response(200, json=o)
    return httpx.Response(404, json={"message": f"sin fixture {path}"})


def _instalar():
    transport = httpx.MockTransport(_handler)
    ml_client._http = lambda: httpx.Client(transport=transport, timeout=30.0)
    ahora = datetime.utcnow()
    with database.get_db() as conn:
        conn.execute(
            """INSERT INTO ml_tokens (id, access_token, refresh_token, token_type, scope, ml_user_id,
                                      expira_en, obtenido_en, actualizado_en)
               VALUES (1, 'A', 'R', 'Bearer', 'read', ?, ?, ?, ?)""",
            (SELLER, (ahora + timedelta(hours=5)).isoformat(timespec="seconds"),
             ahora.isoformat(timespec="seconds"), ahora.isoformat(timespec="seconds")))


def _sin_espera(_):
    pass


def main():
    database.init_database()
    _instalar()

    # 1) La fórmula pura con los datos reales.
    ok(neto_ml.calcular_neto(418.3, B1, 0.0, False, None) == (270.05, "billing"),
       "venta 1 (pack 2000016376128717): 418.30 − 54.38 − 56.00 − 37.87 = 270.05 (no 326.05)")
    ok(neto_ml.calcular_neto(404.1, B2, 79.0, False, None) == (235.26, "billing"),
       "venta 2 (pack 2000016261885023): 404.10 − 64.66 − 146.60 − 36.58 + 79 = 235.26 (no 156.26)")
    ok(neto_ml.calcular_neto(1209.52, None, 0.0, False, None) == (1209.52, "billing"),
       "venta sin comisión ni retenciones: Total = ingresos (1,209.52, confirmado por Gaby)")
    ok(neto_ml.calcular_neto(neto_ml.ingresos_orden(O4), B4, 0.0, False, None) == (0.0, "billing"),
       "cancelada y reembolsada: los BONUS anulan los cargos y el reembolso deja 0.00")

    # 2) De punta a punta con la API simulada: orden + facturación por lote + pago del envío.
    BILLING.clear()
    BILLING.update({"2000019908161916": B1, "2000019779293836": B2, "2000019400892844": B4})
    billing = neto_ml.traer_billing([O1["id"], O2["id"], O3["id"], O4["id"]], espera=_sin_espera)
    ok(LLAMADAS["billing"] == 1, "facturación de 4 órdenes en UNA sola llamada (lote)")
    ok(set(billing) == {"2000019908161916", "2000019779293836", "2000019400892844"},
       "la orden sin cargos no viene en facturación (y eso NO es un error)")
    ok(neto_ml.neto_de_orden(O1, billing.get(O1["id"]), SELLER) == (270.05, "billing"),
       "neto_de_orden venta 1 = 270.05")
    ok(neto_ml.neto_de_orden(O2, billing.get(O2["id"]), SELLER) == (235.26, "billing"),
       "neto_de_orden venta 2 = 235.26 (suma el pago aparte de $79 del comprador)")
    ok(neto_ml.neto_de_orden(O3, billing.get(O3["id"]), SELLER) == (1209.52, "billing"),
       "neto_de_orden venta sin cargos = 1,209.52")
    antes = LLAMADAS["ship_payments"]
    neto_ml.neto_de_orden(O1, billing.get(O1["id"]), SELLER)
    ok(LLAMADAS["ship_payments"] == antes,
       "sin envío pagado por el comprador NO se consulta /shipments/{id}/payments (ahorra llamadas)")

    ok(neto_ml.traer_cupones_vendedor(O1) == 0.0 and LLAMADAS_DISCOUNTS[0] == 0,
       "sin coupon_amount en el pago no se resta nada ni se consulta /discounts (venta 1 sigue en 270.05)")

    # 2b) Intentos de pago rechazados repiten las retenciones en facturación (real).
    b_rech = {"order_id": 2000019919486214, "details": [_detalle("CV", 65.64), _detalle("CXD", 65.5)],
              "payment_info": [dict(_impuestos(10.88, 34.82)[0], status="rejected"),
                               dict(_impuestos(10.88, 34.82)[0], status="approved")]}
    ok(neto_ml.calcular_neto(504.92, b_rech, 0.0, False, None) == (328.08, "billing"),
       "2 intentos de pago (1 rechazado): retenciones sólo del aprobado → 328.08 (no 282.38)")

    # 2c) Cupón COBRADO al vendedor (real, secundaria): pago con coupon_amount=20 y
    #     collection con coupon_fee=20 → ML lo descuenta del pago.
    o_cup = _orden("2000019924594504", 1013.9, ship="SHIP-C", sale_fee=159.02, pagos=[
        {"id": "PCUP", "status": "approved", "transaction_amount": 1013.9,
         "transaction_amount_refunded": 0.0, "coupon_amount": 20.0}])
    COLLECTIONS["PCUP"] = {"coupon_fee": 20, "coupon_amount": 20, "net_received_amount": 668.61}
    b_cup = {"order_id": 2000019924594504, "payment_info": _impuestos(21.85, 69.92),
             "details": [_detalle("CXD", 74.5), _detalle("CV", 159.02)]}
    ok(neto_ml.neto_de_orden(o_cup, b_cup, SELLER) == (668.61, "billing"),
       "cupón cobrado al vendedor ($20) se resta: 1013.90 − 159.02 − 74.50 − 91.77 − 20 = 668.61")
    # Cupón que /discounts lista pero ML NO cobró (real, 2000019916371306): coupon_amount=0.
    o_no_cobrado = _orden("2000019916371306", 838.47, sale_fee=None, pagos=[
        {"id": "PNC", "status": "approved", "transaction_amount": 838.47,
         "transaction_amount_refunded": 0.0, "coupon_amount": 0.0}])
    o_no_cobrado["tags"] = ["order_has_discount", "paid"]
    COLLECTIONS["PNC"] = {"coupon_fee": 0, "net_received_amount": 838.47}
    ok(neto_ml.neto_de_orden(o_no_cobrado, None, SELLER) == (838.47, "billing")
       and LLAMADAS_DISCOUNTS[0] == 0,
       "cupón listado en /discounts pero NO cobrado (coupon_fee 0) → no se resta: 838.47")
    # Carrito: el pago trae coupon_amount=0 pero ML SÍ cobró el cupón (real, 2000019928371780).
    o_pack = _orden("2000019928371780", 1023.02, sale_fee=160.48, pagos=[
        {"id": "PPK", "status": "approved", "transaction_amount": 1023.02,
         "transaction_amount_refunded": 0.0, "coupon_amount": 0.0}])
    o_pack["tags"] = ["order_has_discount", "pack_order"]
    COLLECTIONS["PPK"] = {"coupon_fee": 20, "net_received_amount": 684.44}
    b_pack = {"order_id": 2000019928371780, "details": [_detalle("CXD", 65.5), _detalle("CV", 160.48)],
              "payment_info": [{"status": "approved", "tax_details": [{"original_amount": 92.6}]}]}
    ok(neto_ml.neto_de_orden(o_pack, b_pack, SELLER) == (684.44, "billing"),
       "carrito con coupon_amount=0 pero coupon_fee=20 → SÍ se resta: 1023.02 − 160.48 − 65.50 − 92.60 − 20 = 684.44")

    # 3) Carrito de 2 órdenes con UN envío: los $79 se cuentan una sola vez.
    hermana = _orden("2000019779293837", 100.0, ship="48632462288", sale_fee=10.0)
    b_hermana = {"order_id": 2000019779293837, "payment_info": _impuestos(1.0, 2.0),
                 "details": [_detalle("CV", 10.0, envio_comprador=79)]}   # sin CXD
    ok(neto_ml.neto_de_orden(hermana, b_hermana, SELLER) == (87.0, "billing"),
       "carrito: la hermana SIN cargo de envío no vuelve a sumar los $79 (100 − 10 − 3 = 87)")

    # 4) Pago del envío de OTRO usuario o no aprobado: no cuenta.
    SHIP_PAYMENTS["X"] = [{"amount": 50, "user_id": 1, "status": "approved"},
                          {"amount": 30, "user_id": int(SELLER), "status": "rejected"}]
    ok(neto_ml.traer_pagos_envio("X", SELLER) == 0.0,
       "pagos del envío ajenos al vendedor o no aprobados se ignoran")

    # 5) Provisional: hay comisión pero facturación aún no la publica.
    o5 = _orden("5000000000000005", 500.0, ship="SHIP-5", sale_fee=60.0)
    COLLECTIONS["P5000000000000005"] = {"net_received_amount": 395.0}
    ok(neto_ml.neto_de_orden(o5, None, SELLER) == (395.0, "provisional"),
       "comisión sin publicar en facturación → /collections como PROVISIONAL (se re-consulta)")
    o6 = _orden("6000000000000006", 500.0, sale_fee=60.0)
    ok(neto_ml.neto_de_orden(o6, None, SELLER) == (None, None),
       "provisional sin dato de /collections → None, NUNCA 0.0 ni el total bruto")

    # 6) Pago que no movió dinero → no se reporta.
    o7 = _orden("7000000000000007", 300.0, pagos=[{"id": "P7", "status": "rejected", "transaction_amount": 300.0}])
    ok(neto_ml.neto_de_orden(o7, None, SELLER) == (None, None),
       "orden cuyo único pago fue rechazado → None (no hay ingreso que reportar)")

    # 7) El 429 de facturación llega disfrazado de 400: se reintenta.
    LIMITE_PENDIENTE[0] = 2
    esperas = []
    billing = neto_ml.traer_billing([O1["id"]], espera=esperas.append)
    ok(O1["id"] in billing and LLAMADAS["limite"] == 2 and esperas == [3, 6],
       "400 con '[429]' (límite interno de facturación) → reintenta con espera 3 s, 6 s")
    LIMITE_PENDIENTE[0] = 99
    try:
        neto_ml.traer_billing([O1["id"]], espera=_sin_espera)
        ok(False, "agotar los reintentos debe lanzar MLLimiteInterno")
    except ml_client.MLLimiteInterno:
        ok(True, "agotados los reintentos → MLLimiteInterno (el llamador no escribe)")
    ok(LLAMADAS["oauth"] == 0,
       "el 400 de límite interno NUNCA dispara POST /oauth/token (el refresh es de un solo uso)")

    # Sin reintentos internos de _request (que duermen de verdad): el 429 sube
    # como MLLimiteInterno y lo reintenta neto_ml con su propia espera.
    LIMITE_PENDIENTE[0] = 0
    max_429 = ml_client.MAX_REINTENTOS_429
    ml_client.MAX_REINTENTOS_429 = 0
    LIMITE_429[0] = 1
    esperas = []
    try:
        billing = neto_ml.traer_billing([O1["id"]], espera=esperas.append)
    finally:
        ml_client.MAX_REINTENTOS_429 = max_429
    ok(O1["id"] in billing and LIMITE_429[0] == 0 and esperas == [3],
       "429 real de facturación (tras los reintentos de ml_client) también se reintenta")
    LIMITE_429[0] = 0

    # Saturación continua: la revisión se corta tras 2 lotes seguidos, no insiste.
    LIMITE_PENDIENTE[0] = 10 ** 6
    antes = LLAMADAS["billing"]
    muchas = [{"num_venta_origen": str(9000000000000000 + n), "total": 1.0, "total_neto": None,
               "total_neto_fuente": None, "ship_id": None} for n in range(200)]   # 4 lotes
    corte = neto_ml.recalcular_netos(muchas, "principal", SELLER, traer_orden=False, aplicar=False,
                                     espera=_sin_espera)
    ok(LLAMADAS["billing"] - antes == 2 * (neto_ml.REINTENTOS_LIMITE + 1) and corte["errores"] == 100,
       "facturación saturada: se corta tras 2 lotes seguidos (no martillea los 4)")
    LIMITE_PENDIENTE[0] = 0

    # 8) recalcular_netos: escribe con --aplicar, nunca degrada, facturación caída no escribe.
    with database.get_db() as conn:
        for oid, total, neto in (("2000019908161916", 418.3, 326.05), ("2000019779293836", 404.1, 156.26),
                                 ("2000019697541238", 1209.52, 1209.52)):
            conn.execute("""INSERT INTO ventas_ml (num_venta, num_venta_origen, cuenta_ml, sku, fecha_venta,
                            estado, titulo, total, total_neto) VALUES (?, ?, 'principal', 'S', '2026-11-20',
                            'Entregado', 'T', ?, ?)""", (oid, oid, total, neto))
        conn.execute("""INSERT INTO envios_colecta (num_envio, num_envio_origen, cuenta_ml, num_venta, num_venta_ml)
                        VALUES ('48632462288', '48632462288', 'principal', '2000019779293836', '2000019779293836')""")
        filas = neto_ml.ventas_a_recalcular(conn, "principal", "2026-11-01")
    ok(len(filas) == 3 and {f["ship_id"] for f in filas} >= {"48632462288"},
       "ventas_a_recalcular trae las ventas del rango con el envío que las cubre")

    sim = neto_ml.recalcular_netos(filas, "principal", SELLER, traer_orden=True, aplicar=False,
                                   espera=_sin_espera)
    with database.get_db() as conn:
        sin_cambio = conn.execute("SELECT total_neto FROM ventas_ml WHERE num_venta='2000019908161916'").fetchone()[0]
    ok(sim["cambian"] == 2 and sim["iguales"] == 1 and sin_cambio == 326.05,
       "simulación: reporta 2 cambios y 1 igual, y NO escribe nada")

    BILLING["__caido__"] = True
    caido = neto_ml.recalcular_netos(filas, "principal", SELLER, traer_orden=True, aplicar=True,
                                     espera=_sin_espera)
    BILLING.pop("__caido__")
    with database.get_db() as conn:
        sigue = conn.execute("SELECT total_neto FROM ventas_ml WHERE num_venta='2000019908161916'").fetchone()[0]
    ok(caido["errores"] == 3 and sigue == 326.05,
       "facturación caída: cuenta errores y NO toca el neto existente")

    lotes = []
    res = neto_ml.recalcular_netos(filas, "principal", SELLER, traer_orden=True, aplicar=True,
                                   espera=_sin_espera, al_terminar_lote=lambda: lotes.append(1))
    with database.get_db() as conn:
        v = {r["num_venta"]: (r["total_neto"], r["total_neto_fuente"]) for r in conn.execute(
            "SELECT num_venta, total_neto, total_neto_fuente FROM ventas_ml")}
    ok(v["2000019908161916"] == (270.05, "billing") and v["2000019779293836"] == (235.26, "billing")
       and v["2000019697541238"] == (1209.52, "billing"),
       "--aplicar: 270.05 / 235.26 / 1,209.52 escritos con fuente 'billing'")
    ok(lotes == [1], "el callback de latido corre una vez por lote (heartbeat de la corrida)")

    # 9) Re-consulta diaria (sin traer la orden): sólo actualiza si facturación ya publicó.
    with database.get_db() as conn:
        conn.execute("UPDATE ventas_ml SET total_neto=999.0 WHERE num_venta IN ('2000019908161916','2000019697541238')")
        filas = neto_ml.ventas_a_recalcular(conn, "principal", "2026-11-01", incluir_canceladas=False)
    neto_ml.recalcular_netos(filas, "principal", SELLER, traer_orden=False, aplicar=True, espera=_sin_espera)
    with database.get_db() as conn:
        v1 = conn.execute("SELECT total_neto FROM ventas_ml WHERE num_venta='2000019908161916'").fetchone()[0]
        v3 = conn.execute("SELECT total_neto FROM ventas_ml WHERE num_venta='2000019697541238'").fetchone()[0]
    ok(v1 == 270.05, "re-consulta diaria: la venta con cargos publicados se corrige (CXD tardío)")
    ok(v3 == 999.0, "re-consulta diaria: sin movimientos en facturación NO se toca (no adivina)")

    print("\n🎉 TOTAL NETO POR FACTURACIÓN — TODO PASÓ")


if __name__ == "__main__":
    try:
        main()
    finally:
        Path(_tmpdb).unlink(missing_ok=True)
