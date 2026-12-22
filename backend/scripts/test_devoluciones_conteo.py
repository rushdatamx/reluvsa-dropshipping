"""Devoluciones: tarjetas de conteo del periodo y filtro único "Revisión" (2026-12-16).

Reglas (Mario):
- Las tarjetas cuentan TODOS los casos del periodo: corte del 7-dic + rango de fechas +
  cuenta + devolución física. Ignoran los demás filtros de la tabla (si no, el default
  "En camino" las dejaría casi en cero).
- "Revisión" une Revisado y Completa en orden de avance: sin_revisar →
  revisado_incompleto (falta foto o comentario) → completado; "revisado" = todos los
  revisados. Los parámetros viejos `revisado` y `completa` siguen funcionando.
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

from datetime import datetime, timezone  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from database import get_db  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as router_dev  # noqa: E402
from models import UserInfo  # noqa: E402
from routers.auth import require_admin  # noqa: E402

router_dev.INICIO_VISIBLE = datetime(2000, 1, 1, tzinfo=timezone.utc)
verificaciones = 0


def check(cond, msg):
    global verificaciones
    assert cond, msg
    verificaciones += 1


PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20 + b"IEND\xaeB`\x82"


def retorno(status_envio, status="shipped"):
    return json.dumps({"status": status, "shipments": [
        {"shipment_id": 1, "type": "return", "status": status_envio, "destination": {"name": "seller_address"}}]})


# claim_id -> (cuenta, stage, raw_return, creado)
CASOS = {
    "A": ("principal", "dispute", retorno("shipped"), "2026-12-10"),             # mediación, en camino
    "B": ("principal", "claim", retorno("delivered", "delivered"), "2026-12-10"),  # revisado incompleto
    "C": ("principal", "claim", retorno("delivered", "delivered"), "2026-12-11"),  # completado
    "D": ("principal", "claim", retorno("not_delivered", "not_delivered"), "2026-12-12"),  # incidencia
    "E": ("principal", "claim", retorno("cancelled", "expired"), "2026-12-12"),   # sin devolución física
    "F": ("secundaria", "dispute", retorno("shipped"), "2026-12-13"),            # otra cuenta
    "G": ("principal", "claim", retorno("shipped"), "2026-11-20"),               # fuera del rango
}
with get_db() as conn:
    for claim_id, (cuenta, stage, raw_return, creado) in CASOS.items():
        conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, origen, order_id, estado_ml,
            raw_claim, raw_return, creado_ml) VALUES (?, ?, 'reclamo', ?, 'opened', ?, ?, ?)""",
            (cuenta, claim_id, f"o-{claim_id}", json.dumps({"stage": stage, "status": "opened"}),
             raw_return, f"{creado}T10:00:00.000-04:00"))

app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="gaby@test.mx", rol="admin", proveedor_id=None)
client = TestClient(app)
URL = "/api/devoluciones/{}/{}"


def listar(**params):
    r = client.get("/api/devoluciones", params=params)
    assert r.status_code == 200, r.text
    return r.json()


TARJETAS = ("total", "mediacion", "revisadas", "sin_revisar", "completas", "incidencia")


def tarjetas(resumen):
    """Las 6 tarjetas del periodo (la de fecha de revisión tiene su propia suite)."""
    return {k: resumen[k] for k in TARJETAS}


def ids(datos):
    return sorted(i["claim_id"] for i in datos["items"])


try:
    client.patch(URL.format("principal", "B"), json={"revisado": True})
    client.patch(URL.format("principal", "E"), json={"revisado": True})
    client.patch(URL.format("principal", "C"), json={"revisado": True, "comentario": "Llegó bien"})
    client.post(URL.format("principal", "C") + "/evidencias", files={"file": ("p.png", PNG, "image/png")})

    # --- 1. Tarjetas: todo el periodo, no sólo lo que ve la tabla ------------------
    d = listar()
    check(ids(d) == ["A", "F", "G"], f"la tabla conserva el default En camino: {ids(d)}")
    esperado = {"total": 6, "mediacion": 2, "revisadas": 2, "sin_revisar": 4, "completas": 1, "incidencia": 1}
    check(tarjetas(d["resumen"]) == esperado, d["resumen"])
    check(d["resumen"]["revisadas"] + d["resumen"]["sin_revisar"] == d["resumen"]["total"], "revisadas + sin revisar = total")

    # --- 2. Ignoran los demás filtros de la tabla ------------------------------------
    for params in ({"mediacion": "true"}, {"revision": "completado", "estado_logistico": "todos"},
                   {"tipo": "no_entregado"}, {"vencimiento": "vencido"}, {"almacen": "KIM"},
                   {"estado_logistico": "incidencia"}, {"mediacion_por": "cliente"}):
        check(tarjetas(listar(**params)["resumen"]) == esperado, f"el resumen no depende de {params}")

    # --- 3. Sí dependen de fechas, cuenta y devolución física -------------------------
    check(listar(fecha_desde="2026-12-01")["resumen"]["total"] == 5, "fecha desde deja fuera a G")
    check(listar(fecha_hasta="2026-12-10")["resumen"]["total"] == 3, "fecha hasta: A, B y G")
    r = tarjetas(listar(fecha_desde="2026-12-11", fecha_hasta="2026-12-12")["resumen"])
    check(r == {"total": 2, "mediacion": 0, "revisadas": 1, "sin_revisar": 1, "completas": 1, "incidencia": 1}, r)
    r = listar(cuenta="secundaria")["resumen"]
    check(r["total"] == 1 and r["mediacion"] == 1, "cuenta secundaria: sólo F")
    check(listar(cuenta="principal")["resumen"]["total"] == 5, "cuenta principal")
    r = listar(devolucion_fisica="todas")["resumen"]
    check(r["total"] == 7 and r["revisadas"] == 3, "con 'Todas' entra el caso sin devolución física")
    check(listar(devolucion_fisica="no")["resumen"]["total"] == 1, "sólo sin devolución física")

    # --- 4. Filtro único Revisión ------------------------------------------------------
    base = {"estado_logistico": "todos"}
    check(ids(listar(**base, revision="sin_revisar")) == ["A", "D", "F", "G"], "sin revisar")
    check(ids(listar(**base, revision="revisado")) == ["B", "C"], "revisado (todos) incluye completados")
    check(ids(listar(**base, revision="revisado_incompleto")) == ["B"], "revisado, falta foto o comentario")
    check(ids(listar(**base, revision="completado")) == ["C"], "completado")
    check(ids(listar(**base)) == ["A", "B", "C", "D", "F", "G"], "sin filtro de revisión")
    check(client.get("/api/devoluciones", params={"revision": "otro"}).status_code == 422, "valor desconocido → 422")
    # Las tarjetas y el filtro cuentan lo mismo dentro del periodo
    for clave, rev in (("sin_revisar", "sin_revisar"), ("revisadas", "revisado"), ("completas", "completado")):
        check(listar(**base, revision=rev)["total"] == esperado[clave], f"tarjeta {clave} = filtro {rev}")
    check(listar(estado_logistico="incidencia")["total"] == esperado["incidencia"], "tarjeta incidencia = filtro")
    check(listar(**base, mediacion="true")["total"] == esperado["mediacion"], "tarjeta mediación = filtro")

    # Completado se calcula: quitar el comentario lo regresa a "revisado, falta…"
    client.patch(URL.format("principal", "C"), json={"comentario": ""})
    check(ids(listar(**base, revision="revisado_incompleto")) == ["B", "C"], "sin comentario deja de estar completado")
    check(listar()["resumen"]["completas"] == 0, "la tarjeta también baja")
    client.patch(URL.format("principal", "C"), json={"comentario": "Llegó bien"})

    # --- 5. Compatibilidad: los parámetros viejos siguen funcionando -------------------
    check(ids(listar(**base, revisado="true")) == ["B", "C"], "revisado=true")
    check(ids(listar(**base, completa="si")) == ["C"], "completa=si")
    check(ids(listar(**base, completa="no", revisado="true")) == ["B"], "completa=no + revisado=true")

    # --- 6. El Excel respeta el filtro Revisión ---------------------------------------
    r = client.get("/api/devoluciones/export.xlsx", params={**base, "revision": "completado"})
    check(r.status_code == 200, r.text)
    filas = list(load_workbook(BytesIO(r.content)).active.iter_rows(values_only=True))
    check(len(filas) == 2, f"encabezado + 1 caso completado: {len(filas)}")
finally:
    app.dependency_overrides.clear()

print(f"✅ conteo del periodo y filtro Revisión: {verificaciones} verificaciones")
