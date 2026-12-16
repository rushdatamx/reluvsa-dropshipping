"""Devoluciones → subsección «Con fotos», sin red ni base de producción.

Regla (Mario, 2026-12-16): un caso entra AUTOMÁTICAMENTE cuando tiene al menos una FOTO
activa (JPG/PNG no anulada; un PDF no cuenta) subida desde FOTOS_DESDE (16-dic,
medianoche de Monterrey), sin importar la fecha del caso (no aplica el corte del 7-dic)
ni el estado logístico ni si hay devolución física. Anular la última foto lo saca solo.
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

verificaciones = 0


def check(cond, msg):
    global verificaciones
    assert cond, msg
    verificaciones += 1


check(router_dev.FOTOS_DESDE == datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc),
      "el corte de producción es el 16-dic a medianoche de Monterrey")
check(router_dev.INICIO_VISIBLE == datetime(2026, 12, 7, 6, 0, tzinfo=timezone.utc), "corte de casos intacto")
# Las subidas del test llevan la hora real: el corte se adelanta para que entren,
# y las fotos "viejas" se fechan por SQL antes del corte.
router_dev.FOTOS_DESDE = datetime(2026, 12, 1, 6, 0, tzinfo=timezone.utc)

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20 + b"IEND\xaeB`\x82"
JPG = b"\xff\xd8\xffabc\xff\xd9"
PDF = b"%PDF-1.4 contenido %%EOF"

PRODUCTOS_ENVIO = json.dumps([{"sku": "SKU-E", "titulo": "Bomba de agua", "unidades_vendidas": 2},
                              {"sku": "SKU-E2", "titulo": "Junta", "unidades_vendidas": 1}])
with get_db() as conn:
    conn.execute("""INSERT INTO ventas_ml (num_venta, num_venta_origen, cuenta_ml, sku, titulo, deposito, pack_id)
        VALUES ('o-301','o-301','principal','KR-1095WP','Radiador Aveo 2012','KG','pack-77')""")
    conn.execute("""INSERT INTO ventas_ml (num_venta, num_venta_origen, cuenta_ml, sku, titulo, deposito)
        VALUES ('secundaria::o-302','o-302','secundaria','CAU2692','Manguera superior','CAUPLAS')""")
    casos = [
        # claim, cuenta, origen, order, estado_ml, unidades, motivo, creado, raw_claim, raw_return, shipment, productos
        ("301", "principal", "reclamo", "o-301", "opened", 1, "Producto dañado", "2026-12-10T10:00:00.000-04:00",
         json.dumps({"stage": "dispute"}), None, None, "[]"),
        ("302", "secundaria", "reclamo", "o-302", "closed", 3, "Producto diferente", "2026-12-11T10:00:00.000-04:00",
         None, json.dumps({"status": "expired"}), None, "[]"),
        ("303", "principal", "reclamo", "o-303", "closed", 1, "Producto dañado", "2026-11-20T10:00:00.000-04:00",
         None, None, None, "[]"),
        ("envio-9", "principal", "envio", "o-309", None, None, "Comprador ausente", "2026-12-12T10:00:00.000-04:00",
         None, None, "9", PRODUCTOS_ENVIO),
        ("304", "principal", "reclamo", "o-304", "closed", 1, "Otro", "2026-12-13T10:00:00.000-04:00", None, None, None, "[]"),
        ("305", "principal", "reclamo", "o-305", "closed", 1, "Otro", "2026-12-13T10:00:00.000-04:00", None, None, None, "[]"),
        ("306", "principal", "reclamo", "o-306", "closed", 1, "Otro", "2026-12-13T10:00:00.000-04:00", None, None, None, "[]"),
    ]
    for (claim_id, cuenta, origen, order, estado, unidades, motivo, creado, raw_claim, raw_return, ship, prods) in casos:
        conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, origen, order_id, estado_ml,
            unidades_reclamadas, motivo, creado_ml, raw_claim, raw_return, shipment_id, productos_json)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (cuenta, claim_id, origen, order, estado, unidades, motivo, creado, raw_claim, raw_return, ship, prods))
    conn.execute("UPDATE ml_devoluciones SET mediacion_iniciada_por='cliente' WHERE claim_id='301'")
    conn.execute("UPDATE ml_devoluciones SET mediacion_reabierta_por='reluvsa' WHERE claim_id='302'")

app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="gaby@test.mx", rol="admin", proveedor_id=None)
client = TestClient(app)
LISTA = "/api/devoluciones/con-fotos"


def url(cuenta, claim_id):
    return f"/api/devoluciones/{cuenta}/{claim_id}"


def subir(cuenta, claim_id, nombre, contenido, tipo):
    r = client.post(url(cuenta, claim_id) + "/evidencias", files={"file": (nombre, contenido, tipo)})
    assert r.status_code == 200, r.text
    with get_db() as conn:
        return conn.execute("SELECT MAX(id) FROM ml_devolucion_archivos").fetchone()[0]


def fechar(archivo_id, creado_en):
    with get_db() as conn:
        conn.execute("UPDATE ml_devolucion_archivos SET creado_en=? WHERE id=?", (creado_en, archivo_id))


def lista(**params):
    r = client.get(LISTA, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def ids(datos):
    return [i["claim_id"] for i in datos["items"]]


try:
    # --- 1. Vacío al inicio ----------------------------------------------------------
    d = lista()
    check(d["total"] == 0 and d["items"] == [] and d["total_fotos"] == 0, "sin fotos no hay casos")

    # --- 2. Entra por foto activa JPG/PNG desde el corte -----------------------------
    f301a = subir("principal", "301", "pieza.jpg", JPG, "image/jpeg")
    fechar(f301a, "2026-12-16T15:00:00+00:00")
    f301b = subir("principal", "301", "pieza2.png", PNG, "image/png")
    fechar(f301b, "2026-12-17T15:00:00+00:00")
    f302 = subir("secundaria", "302", "manguera.png", PNG, "image/png")
    fechar(f302, "2026-12-18T15:00:00+00:00")
    f303 = subir("principal", "303", "vieja.png", PNG, "image/png")  # caso anterior al 7-dic
    fechar(f303, "2026-12-16T20:00:00+00:00")
    fenv = subir("principal", "envio-9", "caja.jpg", JPG, "image/jpeg")
    fechar(fenv, "2026-12-16T18:00:00+00:00")
    # No entran: sólo PDF, foto anulada, foto anterior al corte
    subir("principal", "304", "factura.pdf", PDF, "application/pdf")
    f305 = subir("principal", "305", "error.png", PNG, "image/png")
    client.patch(url("principal", "305") + f"/evidencias/{f305}", json={"anulada": True, "motivo": "otro caso"})
    f306 = subir("principal", "306", "antes.png", PNG, "image/png")
    fechar(f306, "2026-11-30T23:00:00+00:00")

    d = lista()
    check(set(ids(d)) == {"301", "302", "303", "envio-9"}, f"universo con fotos: {ids(d)}")
    check("304" not in ids(d), "un PDF solo NO entra")
    check("305" not in ids(d), "una foto anulada NO entra")
    check("306" not in ids(d), "una foto anterior al corte NO entra")
    check("303" in ids(d), "un caso anterior al 7-dic con foto nueva SÍ entra (no aplica INICIO_VISIBLE)")
    check("302" in ids(d), "entra aunque el retorno esté vencido (sin devolución física)")
    check(ids(d) == ["302", "301", "303", "envio-9"], f"orden: última foto, más reciente primero ({ids(d)})")
    check(d["total"] == 4 and d["total_fotos"] == 5, "contadores de casos y fotos")
    check(d["sin_revisar"] == 4 and d["completas"] == 0, "sin revisar / completas")
    check(d["motivos"] == ["Comprador ausente", "Producto dañado", "Producto diferente"], d["motivos"])
    check(d["almacenes"] == ["CAUPLAS", "KG", "No informado por ML"], d["almacenes"])

    # --- 3. Campos de cada caso --------------------------------------------------------
    por_id = {i["claim_id"]: i for i in d["items"]}
    c = por_id["301"]
    check(c["numero_mediacion"] == "301" and c["numero_venta"] == "pack-77", "# de mediación y venta (pack)")
    check(c["sku"] == "KR-1095WP" and c["titulo"] == "Radiador Aveo 2012", "SKU y título de la venta")
    check(c["unidades"] == 1 and c["motivo"] == "Producto dañado", "unidades e incidencia")
    check(c["num_fotos"] == 2 and [f["id"] for f in c["fotos"]] == [f301b, f301a], "fotos de la más reciente a la más vieja")
    check(c["ultima_foto_en"] == "2026-12-17T15:00:00+00:00" and c["ultima_foto_por"] == "gaby@test.mx", "última foto")
    check(c["mediacion"] is True and c["almacen"] == "KG", "mediación y almacén")
    check("_dt" not in c["fotos"][0], "sin campos internos en la respuesta")
    e = por_id["envio-9"]
    check(e["numero_mediacion"] == "9" and e["origen"] == "envio", "No entregado: el número es el envío")
    check(e["unidades"] == 3, "No entregado: unidades desde los productos")
    check(e["titulo"] == "Bomba de agua · Junta" and e["sku"] == "SKU-E, SKU-E2", "título y SKU de los productos")

    # --- 4. Anular la única foto lo saca; restaurarla lo regresa ---------------------
    client.patch(url("secundaria", "302") + f"/evidencias/{f302}", json={"anulada": True, "motivo": "borrosa"})
    check("302" not in ids(lista()), "anular la única foto lo saca")
    client.patch(url("secundaria", "302") + f"/evidencias/{f302}", json={"anulada": False})
    check("302" in ids(lista()), "restaurarla lo regresa")
    # Una foto anulada no cuenta en num_fotos
    client.patch(url("principal", "301") + f"/evidencias/{f301b}", json={"anulada": True, "motivo": "repetida"})
    c = {i["claim_id"]: i for i in lista()["items"]}["301"]
    check(c["num_fotos"] == 1 and c["ultima_foto_en"] == "2026-12-16T15:00:00+00:00", "la anulada no cuenta")
    client.patch(url("principal", "301") + f"/evidencias/{f301b}", json={"anulada": False})

    # --- 5. Filtros ------------------------------------------------------------------
    check(ids(lista(cuenta="secundaria")) == ["302"], "cuenta")
    check(ids(lista(tipo="no_entregado")) == ["envio-9"], "tipo no entregado")
    check("envio-9" not in ids(lista(tipo="reclamo")), "tipo reclamo")
    check(set(ids(lista(motivo="Producto dañado"))) == {"301", "303"}, "incidencia (motivo)")
    check(ids(lista(almacen="CAUPLAS")) == ["302"], "almacén")
    check(ids(lista(mediacion="true")) == ["301"], "con mediación")
    check(ids(lista(mediacion_por="cliente")) == ["301"], "mediación abierta por el cliente")
    check(ids(lista(mediacion_por="vendedor")) == ["302"], "abierta o reabierta por RELUVSA/NEREUS")
    client.patch(url("principal", "301"), json={"revisado": True, "comentario": "Pieza golpeada"})
    check(ids(lista(revisado="true")) == ["301"], "revisado")
    check(ids(lista(completa="si")) == ["301"] and "301" not in ids(lista(completa="no")), "completa sí/no")
    check(lista()["completas"] == 1 and lista()["sin_revisar"] == 3, "contadores tras revisar")
    # Fecha de la última foto en hora de Monterrey (UTC-6): 2026-12-17T15:00Z = 17-dic 09:00
    check(ids(lista(foto_desde="2026-12-17", foto_hasta="2026-12-17")) == ["301"], "rango de fecha de foto")
    check(ids(lista(foto_desde="2026-12-18")) == ["302"], "foto desde")
    check(set(ids(lista(foto_hasta="2026-12-16"))) == {"303", "envio-9"}, "foto hasta")
    check(client.get(LISTA, params={"foto_desde": "2026-12-18", "foto_hasta": "2026-12-01"}).status_code == 422,
          "rango invertido = 422")
    check(ids(lista(q="302")) == ["302"], "búsqueda por reclamo")
    check(ids(lista(q="PACK-77")) == ["301"], "búsqueda por venta (pack), sin mayúsculas")
    check(ids(lista(q="cau2692")) == ["302"], "búsqueda por SKU")
    check(ids(lista(q="   ")) == ids(lista()), "búsqueda vacía no filtra")

    # --- 6. Excel: mismos filtros, mismo orden ----------------------------------------
    r = client.get(LISTA + "/export.xlsx")
    check(r.status_code == 200 and "spreadsheetml" in r.headers["content-type"], "la ruta del Excel no cae en el detalle")
    hoja = load_workbook(BytesIO(r.content)).active
    filas = list(hoja.iter_rows(values_only=True))
    check(list(filas[0]) == router_dev.COLUMNAS_EXCEL_FOTOS, "encabezados")
    col = {n: i for i, n in enumerate(filas[0])}
    check([f[col["# de mediación / envío"]] for f in filas[1:]] == ["302", "301", "303", "9"], "mismo orden que la lista")
    check(filas[1][col["Cuenta"]] == "NEREUS" and filas[2][col["Cuenta"]] == "RELUVSA", "RELUVSA/NEREUS")
    check(filas[1][col["Mediación reabierta por"]] == "NEREUS", "reabierta por NEREUS en la secundaria")
    check(filas[2][col["Incidencia (motivo)"]] == "Producto dañado" and filas[2][col["Fotos"]] == 2, "incidencia y fotos")
    check(filas[2][col["Completa"]] == "Sí" and filas[2][col["Comentario"]] == "Pieza golpeada", "completa y comentario")
    check(isinstance(filas[2][col["Última foto"]], datetime) and filas[2][col["Última foto"]].hour == 9,
          "última foto en hora de Monterrey")
    check(filas[4][col["Mediación"]] == "No aplica" and filas[4][col["Unidades"]] == 3, "No entregado en el Excel")
    r = client.get(LISTA + "/export.xlsx", params={"cuenta": "secundaria"})
    check(len(list(load_workbook(BytesIO(r.content)).active.iter_rows())) == 2, "el Excel respeta los filtros")

    # --- 7. La lista principal no cambia ---------------------------------------------
    principal = client.get("/api/devoluciones", params={"estado_logistico": "todos", "devolucion_fisica": "todas"}).json()
    check("303" not in [i["claim_id"] for i in principal["items"]], "la lista principal conserva el corte del 7-dic")
    check(client.get("/api/devoluciones").json()["total"] == 0, "la lista principal conserva sus defaults")
    check(client.get(url("principal", "301")).status_code == 200, "el detalle sigue funcionando")
finally:
    app.dependency_overrides.clear()

print(f"✅ devoluciones con fotos: {verificaciones} verificaciones")
