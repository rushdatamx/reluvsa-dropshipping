"""Botón «Mediación» y mediaciones nuestras (docs/devoluciones.md §5j), sin red.

Nuestra = ML dice que la abrió/reabrió RELUVSA o NEREUS, O el equipo la marcó.
"""
import os
import sys
import tempfile
from io import BytesIO
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(tmp.name) / "test.db")
sys.path.insert(0, str(Path(__file__).parent.parent))

import json  # noqa: E402
import sqlite3  # noqa: E402
from datetime import datetime  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from database import _migrar_marca_mediacion_devoluciones, get_db  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as router_dev  # noqa: E402
from models import UserInfo  # noqa: E402
from routers.auth import require_admin  # noqa: E402
from services import ml_client, sync_devoluciones  # noqa: E402

verificaciones = 0


def check(cond, msg):
    global verificaciones
    assert cond, msg
    verificaciones += 1


RETORNO = {"id": 9, "status": "delivered",
           "shipments": [{"type": "return", "status": "delivered", "destination": {"name": "seller_address"}}]}
NUEVO, VIEJO = "2026-12-10T10:00:00.000-04:00", "2026-11-30T10:00:00.000-04:00"


def insertar(claim_id, cuenta="principal", creado=NUEVO, stage="dispute", origen="reclamo", **extra):
    fila = {"cuenta_ml": cuenta, "claim_id": claim_id, "order_id": f"o-{claim_id}", "estado_ml": "closed",
            "creado_ml": creado, "origen": origen, "raw_claim": json.dumps({"stage": stage, "status": "closed"}),
            "raw_return": json.dumps(RETORNO), **extra}
    with get_db() as conn:
        conn.execute(f"INSERT INTO ml_devoluciones ({','.join(fila)}) VALUES ({','.join('?' * len(fila))})",
                     list(fila.values()))


insertar("CLI", mediacion_iniciada_por="cliente", mediacion_fecha_apertura="2026-12-10T14:00:00+00:00")
insertar("REA", stage="recontact", mediacion_iniciada_por="cliente", mediacion_fecha_apertura="2026-12-10T14:00:00+00:00",
         mediacion_reabierta_por="reluvsa", mediacion_fecha_reapertura="2026-12-24T15:54:34+00:00")
insertar("ABR", cuenta="secundaria", mediacion_iniciada_por="reluvsa", mediacion_fecha_apertura="2026-12-11T14:00:00+00:00")
insertar("NOI", stage="recontact", mediacion_reabierta_por="no_identificado")
insertar("SIN", stage="claim")
# Anteriores al corte del 7-dic.
insertar("V_SI", creado=VIEJO, stage="recontact", mediacion_reabierta_por="reluvsa",
         mediacion_fecha_reapertura="2026-12-08T21:17:57+00:00")
insertar("V_NO", creado=VIEJO, stage="recontact", mediacion_reabierta_por="reluvsa",
         mediacion_fecha_reapertura="2026-12-03T20:53:46+00:00")
insertar("V_CLI", creado=VIEJO, mediacion_iniciada_por="cliente", mediacion_fecha_apertura="2026-12-09T14:00:00+00:00")
insertar("envio-1", origen="envio", shipment_id="1", raw_claim=None, raw_return=None,
         raw_envio=json.dumps({"status": "not_delivered", "substatus": "returned"}))

app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="gaby@test.mx", rol="admin", proveedor_id=None)
client = TestClient(app)
TODOS = {"estado_logistico": "todos"}


def listar(**params):
    r = client.get("/api/devoluciones", params={**TODOS, **params})
    assert r.status_code == 200, r.text
    return r.json()


def ids(d):
    return {i["claim_id"] for i in d["items"]}


def marcar(claim_id, valor, cuenta="principal"):
    return client.patch(f"/api/devoluciones/{cuenta}/{claim_id}", json={"mediacion_marcada": valor})


old_get, old_optional = ml_client.get, ml_client.get_opcional
try:
    # ── Detección automática y corte ────────────────────────────────────────
    d = listar()
    items = {i["claim_id"]: i for i in d["items"]}
    check(set(items) == {"CLI", "REA", "ABR", "NOI", "SIN", "V_SI", "envio-1"},
          f"corte: anterior sólo con mediación nuestra desde el 7-dic ({set(items)})")
    check(items["REA"]["mediacion_nuestra_origen"] == "ml"
          and items["REA"]["mediacion_nuestra_fecha"] == "2026-12-24T15:54:34+00:00", "reabierta por nosotros")
    check(items["ABR"]["mediacion_nuestra"], "abierta por nosotros (NEREUS)")
    check(not any(items[k]["mediacion_nuestra"] for k in ("CLI", "NOI", "SIN", "envio-1")),
          "cliente, no identificado, sin mediación y No entregado no son nuestras")
    ambas = router_dev.mediacion_nuestra({"mediacion_iniciada_por": "reluvsa", "mediacion_fecha_apertura": "2026-12-08T00:00:00+00:00",
        "mediacion_reabierta_por": "reluvsa", "mediacion_fecha_reapertura": "2026-12-20T00:00:00+00:00"})
    check(ambas["mediacion_nuestra_fecha"].startswith("2026-12-20"), "gana la fecha más reciente de ML")

    # ── Marcar / desmarcar ───────────────────────────────────────────────────
    r = marcar("CLI", True)
    check(r.status_code == 200, r.text)
    cli = r.json()
    check(cli["mediacion_nuestra_origen"] == "manual" and cli["mediacion_marcada"] is True, "marca manual")
    check(cli["mediacion_marcada_usuario"] == "gaby@test.mx"
          and cli["mediacion_nuestra_fecha"] == cli["mediacion_marcada_fecha"], "guarda quién y cuándo")
    check(cli["mediacion_iniciada_por"] == "cliente" and cli["mediacion"] is True, "no altera los datos de ML")
    check(not cli["revisado"] and cli["seguimiento_fecha"] is None and not cli["completa"], "ni Revisado ni Completa")
    check(marcar("REA", True).json()["mediacion_nuestra_origen"] == "ambas", "ML + marca = ambas")
    check(marcar("REA", False).json()["mediacion_nuestra_origen"] == "ml", "desmarcar no quita lo que ML detectó")
    check(marcar("envio-1", True).status_code == 400, "No entregado → 400")
    check(marcar("NADA", True).status_code == 404, "caso inexistente → 404")
    check(client.patch("/api/devoluciones/principal/CLI", json={}).status_code == 400, "sin campos → 400")
    check(client.patch("/api/devoluciones/principal/CLI", json={"mediacion": True}).status_code == 422,
          "el dato de ML no se edita")
    marcar("SIN", True)
    sin = marcar("SIN", False).json()
    check(not sin["mediacion_nuestra"] and sin["mediacion_nuestra_fecha"] is None, "desmarcada deja de ser nuestra")

    # ── La marca sobrevive a la resincronización ─────────────────────────────
    ml_client.get = lambda path, **kw: {"id": "CLI", "type": "mediations", "stage": "claim", "status": "closed",
                                        "date_created": NUEVO, "players": []}
    ml_client.get_opcional = lambda path, **kw: RETORNO if path.endswith("/returns") else (
        [] if "history" in path else None)
    sync_devoluciones.procesar_reclamo("principal", "CLI")
    with get_db() as conn:
        fila = conn.execute("SELECT mediacion, mediacion_marcada, mediacion_marcada_usuario FROM ml_devoluciones WHERE claim_id='CLI'").fetchone()
    check(tuple(fila) == (0, 1, "gaby@test.mx"), f"la sync reescribe mediacion pero no la marca ({tuple(fila)})")

    # ── Tarjeta = filtro ─────────────────────────────────────────────────────
    nuestras = listar(mediacion_por="vendedor")
    check(ids(nuestras) == {"CLI", "REA", "ABR", "V_SI"}, f"filtro: nuestras ({ids(nuestras)})")
    check(nuestras["total"] == nuestras["resumen"]["mediacion_nuestra"] == 4, "tarjeta = filtro")
    check(client.get("/api/devoluciones").json()["resumen"]["mediacion_nuestra"] == 4,
          "la tarjeta no depende del default En camino")
    check(listar(cuenta="secundaria")["resumen"]["mediacion_nuestra"] == 1, "respeta la cuenta")
    check(listar(fecha_desde="2026-12-07")["resumen"]["mediacion_nuestra"] == 3, "respeta la fecha de solicitud")

    # ── Pestaña «Mediaciones nuestras» (vista=nuestras, §5k) ──────────────────
    vista = listar(vista="nuestras", devolucion_fisica="todas")
    check(ids(vista) == {"CLI", "REA", "ABR", "V_SI"}, f"vista: sólo abiertas, reabiertas o marcadas ({ids(vista)})")
    check(vista["total"] == vista["resumen"]["total"] == vista["resumen"]["mediacion_nuestra"] == 4, "tarjetas = tabla")
    r = client.get("/api/devoluciones/export.xlsx", params={**TODOS, "vista": "nuestras", "devolucion_fisica": "todas"})
    hoja = list(load_workbook(BytesIO(r.content)).active.iter_rows(values_only=True))
    check(len(hoja) - 1 == 4 and "mediaciones_nuestras_" in r.headers["content-disposition"], "Excel = tabla")
    marcar("SIN", True)
    check("SIN" in ids(listar(vista="nuestras")), "marcar mete el caso")
    marcar("SIN", False)
    check("SIN" not in ids(listar(vista="nuestras")), "desmarcar lo saca")
    check(client.get("/api/devoluciones", params={"vista": "otra"}).status_code == 422, "vista inválida → 422")
    sin_vista = listar()
    check(sin_vista == listar(vista="todas") and sin_vista["otras_por_atender"] is None and "NOI" in ids(sin_vista),
          "sin vista = lista completa")
    check(vista["otras_por_atender"] == {"por_vencer": 0, "vencidos": 0}, "sin plazos no hay aviso")
    with get_db() as conn:
        for cid, limite in (("NOI", "2099-01-05T00:00:00+00:00"), ("SIN", "2026-12-12T00:00:00+00:00"),
                            ("REA", "2099-01-05T00:00:00+00:00")):
            conn.execute("UPDATE ml_devoluciones SET revision_fecha_limite=? WHERE claim_id=?", (limite, cid))
        conn.execute("""INSERT INTO ventas_ml (num_venta, num_venta_origen, cuenta_ml, deposito)
            VALUES ('o-NOI', 'o-NOI', 'principal', 'KIM'), ('o-REA', 'o-REA', 'principal', 'VAZLO')""")
    vista = listar(vista="nuestras")
    check(vista["otras_por_atender"] == {"por_vencer": 1, "vencidos": 1}, "cuenta sólo lo que queda fuera")
    check("VAZLO" in vista["almacenes"] and "KIM" not in vista["almacenes"], "almacenes sólo de la vista")
    check(listar(vista="nuestras", cuenta="secundaria")["otras_por_atender"] == {"por_vencer": 0, "vencidos": 0},
          "el aviso respeta la cuenta")
    client.patch("/api/devoluciones/principal/SIN", json={"revisado": True})
    check(listar(vista="nuestras")["otras_por_atender"]["vencidos"] == 0, "lo revisado no avisa")
    with get_db() as conn:
        conn.execute("DELETE FROM ventas_ml")

    # ── Excel ────────────────────────────────────────────────────────────────
    r = client.get("/api/devoluciones/export.xlsx", params=TODOS)
    hoja = list(load_workbook(BytesIO(r.content)).active.iter_rows(values_only=True))
    check(list(hoja[0]) == router_dev.COLUMNAS_EXCEL and all(len(f) == 29 for f in hoja), "29 columnas alineadas")
    filas = {f["SKU"] or f["Reclamo / envío"]: f for f in (dict(zip(hoja[0], h)) for h in hoja[1:])}
    check(filas["REA"]["Mediación nuestra"] == "Detectada por Mercado Libre"
          and filas["REA"]["Fecha mediación nuestra"] == datetime(2026, 12, 24, 9, 54, 34), "hora de Monterrey")
    check(filas["CLI"]["Mediación nuestra"] == "Marcada por el equipo", "marcada")
    check(filas["SIN"]["Mediación nuestra"] == "No" and filas["SIN"]["Fecha mediación nuestra"] is None, "no nuestra")
    check(filas["1"]["Mediación nuestra"] == "No aplica", "No entregado")

    # ── Migración idempotente ────────────────────────────────────────────────
    legacy = sqlite3.connect(":memory:")
    legacy.execute("CREATE TABLE ml_devoluciones (claim_id TEXT, mediacion INTEGER)")
    legacy.execute("INSERT INTO ml_devoluciones VALUES ('1', 1)")
    _migrar_marca_mediacion_devoluciones(legacy.cursor())
    legacy.execute("UPDATE ml_devoluciones SET mediacion_marcada=1")
    _migrar_marca_mediacion_devoluciones(legacy.cursor())
    check(legacy.execute("SELECT mediacion, mediacion_marcada, mediacion_marcada_fecha FROM ml_devoluciones").fetchone()
          == (1, 1, None), "migración doble sin perder la marca")
    legacy.close()
    print(f"✅ mediación nuestra: {verificaciones} verificaciones")
finally:
    ml_client.get, ml_client.get_opcional = old_get, old_optional
    app.dependency_overrides.clear()
    tmp.cleanup()
