"""Casos que NO son devolución física se ocultan por default (junta del 2026-12-08).

"Hay casos que aparecen en el portal como devoluciones pero no son devoluciones": el
retorno venció o se canceló, el reclamo cerró sin retorno, o el paquete se perdió.
Reglas fijadas aquí:
  1. Se OCULTAN, no se borran (selector si / no / todas; default "si").
  2. Ante un estado que no conocemos, se MUESTRA (nunca esconder una devolución real).
  3. Un reclamo ABIERTO sin retorno todavía se muestra (ML aún no lo crea).
  4. Etiqueta generada (el comprador aún no envía) sigue siendo devolución.
  5. Listado, contadores y `ocultos_sin_devolucion` usan el mismo universo.
Sin red: todo se calcula al servir sobre lo guardado.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

_tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(_tmp.name) / "test.db")
sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from database import get_db, init_database  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as _router_dev  # noqa: E402
from datetime import datetime as _dt, timezone as _tz  # noqa: E402
# Estas pruebas usan casos de oct-nov: se desactiva el corte "borrón y cuenta nueva"
# (7-dic-2026). El corte tiene su propia prueba en test_devoluciones_vencimiento.py.
_router_dev.INICIO_VISIBLE = _dt(2000, 1, 1, tzinfo=_tz.utc)
from models import UserInfo  # noqa: E402
from routers.auth import require_admin  # noqa: E402
from services.logistica_devoluciones import clasificar_devolucion_fisica as clasificar  # noqa: E402
from services.logistica_devoluciones import normalizar_devolucion  # noqa: E402

n_checks = 0


def check(cond, msg):
    global n_checks
    assert cond, msg
    n_checks += 1


def retorno(status, tramo, subtype="return_total"):
    return {"status": status, "subtype": subtype,
            "shipments": [{"type": "return", "status": tramo}] if tramo else []}


def claim(status="closed", reason=None):
    return {"status": status, "stage": "claim", "resolution": {"reason": reason} if reason else None}


def reclamo(raw_claim, raw_return):
    est = normalizar_devolucion(raw_return)["estado_logistico"]
    return clasificar("reclamo", raw_claim, raw_return, None, est)


# --- 1. Clasificador puro --------------------------------------------------------
ocultos = {
    "vencido": (claim(reason="no_bpp"), retorno("expired", "cancelled"), "Retorno vencido"),
    "vencido_retorno_exp": (claim(reason="return_expired"), retorno("expired", "cancelled"), "Retorno vencido"),
    "se_la_quedo": (claim(reason="prefered_to_keep_product"), retorno("cancelled", "cancelled"), "se quedó la pieza"),
    "con_vendedor": (claim(reason="worked_out_with_seller"), retorno("cancelled", "cancelled"), "con el vendedor"),
    "por_error": (claim(reason="opened_claim_by_mistake"), retorno("cancelled", "cancelled"), "por error"),
    "cobertura": (claim(reason="coverage_decision"), retorno("cancelled", "cancelled"), "sin retorno"),
    "cancelado_otro": (claim(reason="other"), retorno("cancelled", "cancelled"), "Retorno cancelado"),
    "cerrado_sin_retorno": (claim("closed", "item_returned"), None, "cerrado sin datos"),
    "low_cost": (claim(reason="low_cost"), retorno("closed", None, subtype="low_cost"), "reembolsó sin pedir"),
    "fallido": (claim(reason="coverage_decision"), retorno("failed", None), "sin retorno"),
    "fallido_sin_razon": (claim(), retorno("failed", None), "Retorno fallido"),
}
for nombre, (c, r, texto) in ocultos.items():
    res = reclamo(c, r)
    check(res["devolucion_fisica"] is False and texto in (res["sin_devolucion_motivo"] or ""), (nombre, res))

visibles = {
    "entregado": (claim(reason="item_returned"), retorno("delivered", "delivered")),
    "en_camino": (claim("opened"), retorno("shipped", "shipped")),
    "etiqueta_generada": (claim("opened"), retorno("label_generated", "ready_to_ship")),
    "incidencia_retorno": (claim(reason="item_returned"), retorno("not_delivered", "not_delivered")),
    "failed_pero_entregado": (claim(reason="warehouse_decision"), retorno("failed", "delivered")),
    "abierto_sin_retorno": (claim("opened"), None),
    "status_nuevo_desconocido": (claim(), retorno("algo_nuevo_de_ml", None)),
}
for nombre, (c, r) in visibles.items():
    res = reclamo(c, r)
    check(res == {"devolucion_fisica": True, "sin_devolucion_motivo": None}, (nombre, res))

for sub in ("lost", "damaged", "stolen", "destroyed", "return_failed"):
    res = clasificar("envio", None, None, json.dumps({"substatus": sub}), "incidencia")
    check(res["devolucion_fisica"] is False and res["sin_devolucion_motivo"], (sub, res))
for sub in ("returned", "returned_to_hub", "returned_to_warehouse", "pending_recovery", "delayed", None):
    res = clasificar("envio", None, None, {"substatus": sub}, "en_camino")
    check(res["devolucion_fisica"] is True, (sub, res))
# Crudos corruptos no truenan y no esconden nada de envío.
check(clasificar("envio", None, None, "{", "desconocido")["devolucion_fisica"] is True, "envío corrupto")
check(reclamo("{", "{")["devolucion_fisica"] is True, "reclamo con crudos corruptos (no se sabe si cerró) se muestra")

# --- 2. API ------------------------------------------------------------------------
init_database()
casos = {  # claim_id -> (raw_claim, raw_return, devolucion_fisica esperada)
    "1": (claim("opened"), retorno("shipped", "shipped"), True),
    "2": (claim(reason="item_returned"), retorno("delivered", "delivered"), True),
    "3": (claim(reason="no_bpp"), retorno("expired", "cancelled"), False),
    "4": (claim("closed", "item_returned"), None, False),
    "5": (claim("opened"), retorno("label_generated", "ready_to_ship"), True),
}
with get_db() as conn:
    for cid, (c, r, _) in casos.items():
        conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, order_id, estado_ml, raw_claim, raw_return,
            creado_ml, fecha_limite) VALUES ('principal', ?, ?, ?, ?, ?, '2026-11-20T10:00:00.000-04:00', ?)""",
            (cid, f"o{cid}", c["status"], json.dumps(c), json.dumps(r) if r else None,
             "2026-11-21T10:00:00+00:00" if cid == "3" else None))
    conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, order_id, origen, shipment_id, raw_envio, creado_ml)
        VALUES ('principal', 'envio-9', 'o9', 'envio', '9', ?, '2026-11-20T10:00:00.000-04:00')""",
        (json.dumps({"id": 9, "status": "not_delivered", "substatus": "lost"}),))
    conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, order_id, origen, shipment_id, raw_envio, creado_ml)
        VALUES ('principal', 'envio-10', 'o10', 'envio', '10', ?, '2026-11-20T10:00:00.000-04:00')""",
        (json.dumps({"id": 10, "status": "not_delivered", "substatus": "returned_to_hub"}),))

app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="admin@test.mx", rol="admin", proveedor_id=None)
client = TestClient(app)


def ids(**params):
    data = client.get("/api/devoluciones", params={"estado_logistico": "todos", **params}).json()
    return {i["claim_id"] for i in data["items"]}, data


si, data_si = ids()
check(si == {"1", "2", "5", "envio-10"}, sorted(si))  # default = sólo devoluciones reales
check(data_si["total"] == 4 and data_si["ocultos_sin_devolucion"] == 3, data_si["ocultos_sin_devolucion"])
check(data_si["sin_revisar"] == 4, "contadores sobre el mismo universo")
no, data_no = ids(devolucion_fisica="no")
check(no == {"3", "4", "envio-9"} and data_no["ocultos_sin_devolucion"] == 0, sorted(no))
check(all(i["sin_devolucion_motivo"] for i in data_no["items"]), "cada oculto dice por qué")
todas, data_todas = ids(devolucion_fisica="todas")
check(len(todas) == 7 and data_todas["ocultos_sin_devolucion"] == 0, sorted(todas))
check(client.get("/api/devoluciones", params={"devolucion_fisica": "quizas"}).status_code == 422, "valor inválido")

# Default real (En camino): no cambia; los ocultos se cuentan sobre ese mismo filtro.
default = client.get("/api/devoluciones").json()
check({i["claim_id"] for i in default["items"]} == {"1", "envio-10"}, default["items"])
check(default["ocultos_sin_devolucion"] == 0, "ningún en-camino es no-devolución")
# "Cancelado" por default sale vacío pero avisa cuántos hay ocultos.
cancelado = client.get("/api/devoluciones", params={"estado_logistico": "cancelado"}).json()
check(cancelado["total"] == 0 and cancelado["ocultos_sin_devolucion"] == 1, cancelado)
# El contador respeta los otros filtros (aquí: tipo).
_, solo_envio = ids(tipo="no_entregado")
check(solo_envio["ocultos_sin_devolucion"] == 1, solo_envio["ocultos_sin_devolucion"])

# Detalle trae la clasificación y no expone crudos.
d = client.get("/api/devoluciones/principal/3").json()
check(d["devolucion_fisica"] is False and "vencido" in d["sin_devolucion_motivo"], d["sin_devolucion_motivo"])
check("raw_claim" not in d and "raw_return" not in d, "sin crudos")
d9 = client.get("/api/devoluciones/principal/envio-9").json()
check(d9["devolucion_fisica"] is False and "perdido" in d9["sin_devolucion_motivo"] and "raw_envio" not in d9, d9)

# Ocultar NO borra ni toca marcas internas.
check(client.patch("/api/devoluciones/principal/3", json={"revisado": True}).status_code == 200, "patch a un oculto")
with get_db() as conn:
    check(conn.execute("SELECT COUNT(*) FROM ml_devoluciones").fetchone()[0] == 7, "nada se borra")

print(f"✅ sin devolución física: {n_checks} verificaciones")
