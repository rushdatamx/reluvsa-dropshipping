"""Devoluciones: filtro y tarjeta por FECHA DE REVISIÓN (pedido de Gaby, 2026-12-22).

Reglas (Mario):
- La fecha es `seguimiento_fecha`: el momento en que se marcó Revisado en el portal. Si se
  desmarca y se vuelve a marcar, cuenta el ÚLTIMO cambio.
- El día se decide en hora de Monterrey (el PATCH guarda UTC).
- Con rango exige Revisado ✓: un caso desmarcado conserva la fecha y NO entra.
- Filtra dentro de listar → tabla, contador y Excel comparten universo.
- Tarjeta `revisadas_rango`: mismo universo de las tarjetas (corte + solicitud + cuenta +
  devolución física) + rango de revisión; sin rango = HOY. Las otras tarjetas no se mueven.
- Excel: columnas "Fecha de revisión" y "Revisado por", vacías si no está revisado.
Sin red ni base de producción.
"""
import json
import os
import sys
import tempfile
from io import BytesIO
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(tmp.name) / "test.db")
sys.path.insert(0, str(Path(__file__).parent.parent))

from datetime import date, datetime, timezone  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from database import get_db  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as router_dev  # noqa: E402
from models import UserInfo  # noqa: E402
from routers.auth import require_admin  # noqa: E402

router_dev.INICIO_VISIBLE = datetime(2000, 1, 1, tzinfo=timezone.utc)
router_dev._hoy_monterrey = lambda: date(2026, 12, 22)
verificaciones = 0


def check(cond, msg):
    global verificaciones
    assert cond, msg
    verificaciones += 1


def retorno(status_envio, status="shipped"):
    return json.dumps({"status": status, "shipments": [
        {"shipment_id": 1, "type": "return", "status": status_envio, "destination": {"name": "seller_address"}}]})


ENTREGADO = retorno("delivered", "delivered")
EXPIRADO = retorno("cancelled", "expired")
# claim_id -> (cuenta, raw_return, creado, revisado, seguimiento_fecha UTC, usuario)
CASOS = {
    "H1": ("principal", ENTREGADO, "2026-12-07", 1, "2026-12-22T15:00:00+00:00", "gaby@test.mx"),     # hoy
    "H2": ("principal", ENTREGADO, "2026-12-15", 1, "2026-12-23T05:30:00+00:00", "michelle@test.mx"),  # 22-dic 23:30 MTY
    "AY": ("principal", ENTREGADO, "2026-12-10", 1, "2026-12-22T05:30:00+00:00", "gaby@test.mx"),     # 21-dic 23:30 MTY
    "DS": ("principal", ENTREGADO, "2026-12-11", 0, "2026-12-22T16:00:00+00:00", "gaby@test.mx"),     # desmarcado hoy
    "SF": ("principal", ENTREGADO, "2026-12-11", 1, None, None),                                       # revisado sin fecha
    "NR": ("principal", retorno("shipped"), "2026-12-12", 0, None, None),                              # sin revisar
    "SE": ("secundaria", ENTREGADO, "2026-12-13", 1, "2026-12-22T18:00:00+00:00", "gaby@test.mx"),    # otra cuenta, hoy
    "EX": ("principal", EXPIRADO, "2026-12-13", 1, "2026-12-22T18:00:00+00:00", "gaby@test.mx"),      # sin devolución física
}
with get_db() as conn:
    for claim_id, (cuenta, raw_return, creado, revisado, fecha, usuario) in CASOS.items():
        conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, origen, order_id, estado_ml,
            raw_claim, raw_return, creado_ml, revisado, seguimiento_fecha, seguimiento_usuario)
            VALUES (?, ?, 'reclamo', ?, 'opened', ?, ?, ?, ?, ?, ?)""",
            (cuenta, claim_id, f"o-{claim_id}", json.dumps({"stage": "claim", "status": "opened"}),
             raw_return, f"{creado}T10:00:00.000-04:00", revisado, fecha, usuario))

app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="gaby@test.mx", rol="admin", proveedor_id=None)
client = TestClient(app)
URL = "/api/devoluciones/{}/{}"
TODOS = {"estado_logistico": "todos"}


def listar(**params):
    r = client.get("/api/devoluciones", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def ids(datos):
    return sorted(i["claim_id"] for i in datos["items"])


def excel(**params):
    r = client.get("/api/devoluciones/export.xlsx", params=params)
    assert r.status_code == 200, r.text
    filas = list(load_workbook(BytesIO(r.content)).active.iter_rows(values_only=True))
    return filas[0], [dict(zip(filas[0], f)) for f in filas[1:]]


try:
    # --- 1. Filtro: día en hora de Monterrey, exige Revisado ✓ ---------------------
    hoy = {**TODOS, "revisado_desde": "2026-12-22", "revisado_hasta": "2026-12-22"}
    check(ids(listar(**hoy)) == ["H1", "H2", "SE"], f"revisadas hoy: {ids(listar(**hoy))}")
    check(ids(listar(**hoy, cuenta="principal")) == ["H1", "H2"], "se combina con cuenta")
    check(ids(listar(**hoy, devolucion_fisica="todas")) == ["EX", "H1", "H2", "SE"], "con Todas entra el expirado")
    ayer = {**TODOS, "revisado_desde": "2026-12-21", "revisado_hasta": "2026-12-21"}
    check(ids(listar(**ayer)) == ["AY"], "05:30 UTC del 22 es el 21 en Monterrey")
    check(ids(listar(**TODOS, revisado_desde="2026-12-21")) == ["AY", "H1", "H2", "SE"], "sólo desde, inclusivo")
    check(ids(listar(**TODOS, revisado_hasta="2026-12-21")) == ["AY"], "sólo hasta, inclusivo")
    check(ids(listar(**TODOS)) == ["AY", "DS", "H1", "H2", "NR", "SE", "SF"], "sin rango no filtra")
    check("DS" not in ids(listar(**hoy)), "desmarcado con fecha de hoy no entra")
    check("SF" not in ids(listar(**TODOS, revisado_desde="2000-01-01")), "revisado sin fecha no entra con rango")
    check(listar(**hoy)["total"] == 3, "el contador usa el mismo universo")
    check(ids(listar(revisado_desde="2026-12-22", revisado_hasta="2026-12-22")) == [],
          "el backend no cambia el estado logístico: con el default En camino no salen (lo hace la pantalla)")
    r = client.get("/api/devoluciones", params={"revisado_desde": "2026-12-23", "revisado_hasta": "2026-12-22"})
    check(r.status_code == 422, "desde > hasta → 422")
    check(client.get("/api/devoluciones", params={"revisado_desde": "hoy"}).status_code == 422, "fecha inválida → 422")

    # --- 2. Tarjeta revisadas_rango -------------------------------------------------
    base = listar()["resumen"]
    check(base["revisadas_rango"] == 3 and base["revisadas_rango_desde"] == "2026-12-22"
          and base["revisadas_rango_hasta"] == "2026-12-22", f"sin rango = hoy: {base}")
    r = listar(revisado_desde="2026-12-21", revisado_hasta="2026-12-21")["resumen"]
    check(r["revisadas_rango"] == 1 and r["revisadas_rango_desde"] == "2026-12-21", "con rango")
    for k in ("total", "mediacion", "revisadas", "sin_revisar", "completas", "incidencia"):
        check(r[k] == base[k], f"la tarjeta {k} no se mueve con el rango de revisión")
    check(listar(cuenta="secundaria")["resumen"]["revisadas_rango"] == 1, "la tarjeta respeta la cuenta")
    check(listar(devolucion_fisica="todas")["resumen"]["revisadas_rango"] == 4, "y la devolución física")
    check(listar(fecha_desde="2026-12-12")["resumen"]["revisadas_rango"] == 2, "y el rango de solicitud (H2 y SE; H1 es del 7-dic)")
    check(listar(mediacion="true", tipo="no_entregado")["resumen"]["revisadas_rango"] == 3,
          "no depende de los demás filtros de la tabla")
    check(listar(**hoy)["total"] == listar(**hoy)["resumen"]["revisadas_rango"], "tarjeta = filtro")

    # --- 3. Último cambio: desmarcar y volver a marcar mueve el día -----------------
    client.patch(URL.format("principal", "AY"), json={"revisado": False})
    check("AY" not in ids(listar(**ayer)), "desmarcado sale")
    client.patch(URL.format("principal", "AY"), json={"revisado": True})
    with get_db() as conn:
        fecha = conn.execute("SELECT seguimiento_fecha FROM ml_devoluciones WHERE claim_id='AY'").fetchone()[0]
    dia = router_dev._fecha_revision_local({"seguimiento_fecha": fecha}).date().isoformat()
    check(ids(listar(**TODOS, revisado_desde=dia, revisado_hasta=dia)).count("AY") == 1, "re-marcado cuenta el nuevo día")
    check(dia == "2026-12-21" or "AY" not in ids(listar(**ayer)), "ya no está en el día anterior")
    with get_db() as conn:  # deja AY como estaba
        conn.execute("UPDATE ml_devoluciones SET seguimiento_fecha='2026-12-22T05:30:00+00:00', seguimiento_usuario='gaby@test.mx' WHERE claim_id='AY'")

    # --- 4. Excel -----------------------------------------------------------------------
    enc, filas = excel(**hoy)
    check(list(enc) == router_dev.COLUMNAS_EXCEL and len(enc) == 28, "encabezados (28)")
    check(enc.index("Fecha de revisión") == enc.index("Revisión") + 1
          and enc.index("Revisado por") == enc.index("Revisión") + 2, "van junto a Revisión")
    check(sorted(f["Reclamo / envío"] for f in filas) == ["H1", "H2", "SE"], "el Excel respeta el rango")
    h2 = next(f for f in filas if f["Reclamo / envío"] == "H2")
    check(h2["Fecha de revisión"] == datetime(2026, 12, 22, 23, 30) and h2["Revisado por"] == "michelle@test.mx",
          f"fecha en hora de Monterrey y usuario: {h2['Fecha de revisión']} {h2['Revisado por']}")
    _, todas = excel(**TODOS)
    ds = next(f for f in todas if f["Reclamo / envío"] == "DS")
    check(ds["Fecha de revisión"] is None and ds["Revisado por"] is None, "vacías si está desmarcado")
    sf = next(f for f in todas if f["Reclamo / envío"] == "SF")
    check(sf["Revisión"] == "Revisado" and sf["Fecha de revisión"] is None, "revisado sin fecha: celda vacía")
    r = client.get("/api/devoluciones/export.xlsx", params={"revisado_desde": "2026-12-23", "revisado_hasta": "2026-12-22"})
    check(r.status_code == 422, "Excel: desde > hasta → 422")
finally:
    app.dependency_overrides.clear()

print(f"✅ fecha de revisión: {verificaciones} verificaciones")
