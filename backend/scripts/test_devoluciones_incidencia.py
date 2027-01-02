"""Check «Incidencia» por caso (docs/devoluciones.md §5l), sin red.

Marca interna del equipo; la explicación va en el comentario. No es la incidencia
logística de ML ni crea registros en el módulo Incidencias.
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

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from database import _migrar_marca_incidencia_devoluciones, get_db  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as router_dev  # noqa: E402
from models import UserInfo  # noqa: E402
from routers.auth import require_admin  # noqa: E402
from services import envios_no_entregados, ml_client, sync_devoluciones  # noqa: E402

verificaciones = 0


def check(cond, msg):
    global verificaciones
    assert cond, msg
    verificaciones += 1


RETORNO = {"id": 9, "status": "delivered",
           "shipments": [{"type": "return", "status": "delivered", "destination": {"name": "seller_address"}}]}
NUEVO = "2026-12-10T10:00:00.000-04:00"


def insertar(claim_id, cuenta="principal", origen="reclamo", **extra):
    fila = {"cuenta_ml": cuenta, "claim_id": claim_id, "order_id": f"o-{claim_id}", "estado_ml": "closed",
            "creado_ml": NUEVO, "origen": origen, "raw_claim": json.dumps({"stage": "claim", "status": "closed"}),
            "raw_return": json.dumps(RETORNO), **extra}
    with get_db() as conn:
        conn.execute(f"INSERT INTO ml_devoluciones ({','.join(fila)}) VALUES ({','.join('?' * len(fila))})",
                     list(fila.values()))


insertar("A")
insertar("B", cuenta="secundaria", comentario="Le falta la rosca", motivo="Producto dañado")
insertar("C")
insertar("envio-1", origen="envio", shipment_id="1", raw_claim=None, raw_return=None,
         raw_envio=json.dumps({"status": "not_delivered", "substatus": "returned"}))
insertar("envio-2", origen="envio", shipment_id="2", raw_claim=None, raw_return=None,  # incidencia LOGÍSTICA
         raw_envio=json.dumps({"status": "not_delivered", "substatus": "pending_recovery"}))
with get_db() as conn:
    for cuenta, claim in (("principal", "A"), ("secundaria", "B")):
        conn.execute("""INSERT INTO ml_devolucion_archivos (cuenta_ml, claim_id, nombre_original, nombre_servidor, tipo, tamano, usuario, creado_en)
            VALUES (?,?,'f.jpg',?,'image/jpeg',10,'gaby@test.mx','2026-12-20T15:00:00+00:00')""", (cuenta, claim, f"{claim}.jpg"))

app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="gaby@test.mx", rol="admin", proveedor_id=None)
client = TestClient(app)
TODOS = {"estado_logistico": "todos"}


def listar(ruta="", **params):
    r = client.get("/api/devoluciones" + ruta, params={**({} if ruta else TODOS), **params})
    assert r.status_code == 200, r.text
    return r.json()


def ids(d):
    return {i["claim_id"] for i in d["items"]}


def patch(claim_id, cuenta="principal", **cuerpo):
    return client.patch(f"/api/devoluciones/{cuenta}/{claim_id}", json=cuerpo)


def excel(ruta="", **params):
    r = client.get(f"/api/devoluciones{ruta}/export.xlsx", params={**({} if ruta else TODOS), **params})
    assert r.status_code == 200, r.text
    hoja = list(load_workbook(BytesIO(r.content)).active.iter_rows(values_only=True))
    return hoja, [dict(zip(hoja[0], f)) for f in hoja[1:]]


old_get, old_optional = ml_client.get, ml_client.get_opcional
try:
    base = listar()
    check(base["total"] == 5 and base["resumen"]["incidencia_marcada"] == 0, "nadie empieza marcado")
    logistica = base["resumen"]["incidencia"]
    check(logistica == 1, "una incidencia logística de ML")

    # ── Marcar ───────────────────────────────────────────────────────────────
    antes = client.get("/api/devoluciones/principal/A").json()
    r = patch("A", incidencia_marcada=True)
    check(r.status_code == 200 and r.json()["incidencia_marcada"] is True, r.text)
    a = client.get("/api/devoluciones/principal/A").json()
    check(a["incidencia_marcada_usuario"] == "gaby@test.mx" and a["incidencia_marcada_fecha"], "quién y cuándo")
    cambiados = {k for k in a if a[k] != antes[k]}
    check(cambiados == {"incidencia_marcada", "incidencia_marcada_usuario", "incidencia_marcada_fecha",
                        "incidencia_sin_comentario"}, f"no altera nada más ({cambiados})")
    check(a["incidencia_sin_comentario"] is True, "sin comentario → aviso, sin bloquear")
    check(patch("A", comentario="   ").json()["incidencia_sin_comentario"] is True, "espacios no cuentan")
    a = patch("A", comentario="Llegó golpeada").json()
    check(a["incidencia_marcada"] and not a["incidencia_sin_comentario"], "con comentario se quita el aviso")
    b = patch("B", cuenta="secundaria", incidencia_marcada=True).json()
    check(b["comentario"] == "Le falta la rosca" and not b["incidencia_sin_comentario"], "conserva el comentario")
    check(patch("envio-1", incidencia_marcada=True).json()["incidencia_marcada"], "aplica a No entregado")
    check(patch("A", revisado=True).json()["completa"] is True, "Completa no cambia de regla")
    check(patch("NADA", incidencia_marcada=True).status_code == 404, "inexistente → 404")
    check(patch("A").status_code == 400, "sin campos → 400")
    check(patch("A", incidencia=True).status_code == 422, "campo desconocido → 422")
    with get_db() as conn:
        check(conn.execute("SELECT COUNT(*) FROM incidencias").fetchone()[0] == 0, "no toca el módulo Incidencias")

    # ── Filtro, tarjeta y Excel ──────────────────────────────────────────────
    con = listar(incidencia_marcada="true")
    check(ids(con) == {"A", "B", "envio-1"}, f"con incidencia ({ids(con)})")
    check(con["total"] == con["resumen"]["incidencia_marcada"] == 3, "tarjeta = filtro")
    check(ids(listar(incidencia_marcada="false")) == {"C", "envio-2"}, "sin incidencia")
    check(con["resumen"]["incidencia"] == logistica, "incidencia logística intacta")
    check(client.get("/api/devoluciones").json()["resumen"]["incidencia_marcada"] == 3, "no depende de En camino")
    check(listar(cuenta="secundaria")["resumen"]["incidencia_marcada"] == 1, "la tarjeta respeta la cuenta")
    check(ids(listar("/con-fotos", incidencia_marcada="true")) == {"A", "B"}, "filtro en Con fotos")
    check(ids(listar("/con-fotos", incidencia_marcada="false")) == set(), "Con fotos: sin incidencia")

    hoja, filas = excel()
    check(list(hoja[0]) == router_dev.COLUMNAS_EXCEL and all(len(f) == 30 for f in hoja), "30 columnas alineadas")
    por_id = {f["Reclamo / envío"]: f for f in filas}
    check(por_id["A"]["Incidencia"] == "Sí" and por_id["A"]["Comentario"] == "Llegó golpeada", "fila marcada")
    check(por_id["C"]["Incidencia"] == "No", "fila sin marca")
    check(len(excel(incidencia_marcada="true")[1]) == 3, "Excel = tabla")
    hoja, filas = excel("/con-fotos")
    check(list(hoja[0]) == router_dev.COLUMNAS_EXCEL_FOTOS and all(len(f) == 22 for f in hoja), "22 columnas")
    b = next(f for f in filas if f["# de mediación / envío"] == "B")
    check((b["Motivo"], b["Incidencia"], b["Comentario"]) == ("Producto dañado", "Sí", "Le falta la rosca"), "Con fotos alineado")
    check(len(excel("/con-fotos", incidencia_marcada="false")[1]) == 0, "Excel Con fotos filtra")

    # ── Sobrevive a la resincronización ──────────────────────────────────────
    ml_client.get = lambda path, **kw: {"id": "A", "type": "mediations", "stage": "dispute", "status": "opened",
                                        "date_created": NUEVO, "players": []}
    ml_client.get_opcional = lambda path, **kw: RETORNO if path.endswith("/returns") else (
        [] if "history" in path else None)
    sync_devoluciones.procesar_reclamo("principal", "A")
    a = client.get("/api/devoluciones/principal/A").json()
    check(a["estado_ml"] == "opened" and a["incidencia_marcada"] and a["comentario"] == "Llegó golpeada", "reclamo")
    envio = {"id": 1, "status": "not_delivered", "substatus": "returned_to_hub", "logistic_type": "cross_docking",
             "last_updated": "2026-12-12T10:00:00.000-04:00",
             "status_history": {"date_shipped": "2026-12-08T10:00:00.000-04:00",
                                "date_not_delivered": "2026-12-10T10:00:00.000-04:00"}}
    ml_client.get = ml_client.get_opcional = lambda path, **kw: envio
    check(envios_no_entregados.procesar_envio("principal", "1", "o-envio-1") is True, "se reprocesa el envío")
    e = client.get("/api/devoluciones/principal/envio-1").json()
    check(e["estado_devolucion"] == "returned_to_hub" and e["incidencia_marcada"], "No entregado")

    # ── Desmarcar ────────────────────────────────────────────────────────────
    a = patch("A", incidencia_marcada=False).json()
    check(not a["incidencia_marcada"] and not a["incidencia_sin_comentario"] and a["comentario"] == "Llegó golpeada",
          "desmarcar conserva el comentario")
    check("A" not in ids(listar(incidencia_marcada="true")), "sale del filtro")

    # ── Migración idempotente ────────────────────────────────────────────────
    legacy = sqlite3.connect(":memory:")
    legacy.execute("CREATE TABLE ml_devoluciones (claim_id TEXT)")
    legacy.execute("INSERT INTO ml_devoluciones VALUES ('1')")
    _migrar_marca_incidencia_devoluciones(legacy.cursor())
    check(legacy.execute("SELECT incidencia_marcada FROM ml_devoluciones").fetchone() == (0,), "nace sin marca")
    legacy.execute("UPDATE ml_devoluciones SET incidencia_marcada=1")
    _migrar_marca_incidencia_devoluciones(legacy.cursor())
    check(legacy.execute("SELECT incidencia_marcada, incidencia_marcada_fecha FROM ml_devoluciones").fetchone()
          == (1, None), "migración doble sin perder la marca")
    legacy.close()
    print(f"✅ incidencia: {verificaciones} verificaciones")
finally:
    ml_client.get, ml_client.get_opcional = old_get, old_optional
    app.dependency_overrides.clear()
    tmp.cleanup()
