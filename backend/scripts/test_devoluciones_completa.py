"""Devoluciones: comentario editable y estado COMPLETA, sin red ni base de producción.

Regla (Mario, 2026-12-16): una devolución está COMPLETA cuando tiene Revisado ✓, al
menos una FOTO activa (JPG/PNG no anulada; un PDF no cuenta) y un comentario no vacío.
Se calcula al servir (nunca se guarda) y aplica también a casos No entregado. Nada se
borra: una evidencia subida por error se ANULA con motivo y se puede restaurar.
"""
import os
import sys
import tempfile
from io import BytesIO
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(tmp.name) / "test.db")
sys.path.insert(0, str(Path(__file__).parent.parent))

import sqlite3  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from database import _migrar_comentario_y_anulacion_devoluciones, get_db  # noqa: E402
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
JPG = b"\xff\xd8\xffabc\xff\xd9"
PDF = b"%PDF-1.4 contenido %%EOF"
TODOS = {"estado_logistico": "todos", "devolucion_fisica": "todas"}

with get_db() as conn:
    for claim_id, origen in (("201", "reclamo"), ("202", "reclamo"), ("203", "reclamo"), ("envio-9", "envio")):
        conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, origen, order_id, estado_ml, creado_ml)
            VALUES ('principal', ?, ?, ?, ?, '2026-12-10T10:00:00.000-04:00')""",
            (claim_id, origen, f"o-{claim_id}", None if origen == "envio" else "closed"))

app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="gaby@test.mx", rol="admin", proveedor_id=None)
client = TestClient(app)
URL = "/api/devoluciones/principal/{}"


def caso(claim_id):
    return client.get(URL.format(claim_id)).json()


def subir(claim_id, nombre, contenido, tipo):
    return client.post(URL.format(claim_id) + "/evidencias", files={"file": (nombre, contenido, tipo)})


try:
    # --- 1. Punto de partida: nada capturado ---------------------------------------
    c = caso("201")
    check(c["completa"] is False and c["faltantes"] == ["revisado", "foto", "comentario"], c["faltantes"])
    check(c["comentario"] is None and c["fotos_validas"] == 0, "sin comentario ni fotos")

    # --- 2. Cada condición por separado no basta -----------------------------------
    check(client.patch(URL.format("201"), json={"revisado": True}).json()["faltantes"] == ["foto", "comentario"], "sólo revisado")
    check(subir("201", "factura.pdf", PDF, "application/pdf").status_code == 200, "sube PDF")
    c = caso("201")
    check(c["fotos_validas"] == 0 and "foto" in c["faltantes"], "un PDF NO cuenta como foto")
    check(c["evidencias"][0]["es_foto"] is False, "el detalle marca el PDF como no-foto")
    r = client.patch(URL.format("201"), json={"comentario": "   \n  "}).json()
    check(r["comentario"] is None and "comentario" in r["faltantes"], "un comentario de espacios no cuenta")

    # --- 3. Las tres juntas = COMPLETA ---------------------------------------------
    check(subir("201", "pieza.png", PNG, "image/png").status_code == 200, "sube PNG")
    r = client.patch(URL.format("201"), json={"comentario": "  Pieza llegó completa, sin daño.  "}).json()
    check(r["completa"] is True and r["faltantes"] == [], r["faltantes"])
    check(r["comentario"] == "Pieza llegó completa, sin daño.", "el comentario se recorta")
    check(r["comentario_usuario"] == "gaby@test.mx" and r["comentario_fecha"], "registra quién y cuándo")
    check(r["revisado"] == 1, "guardar comentario no toca la marca de revisado")

    # JPG también cuenta como foto
    client.patch(URL.format("202"), json={"revisado": True, "comentario": "ok"})
    check(caso("202")["completa"] is False, "sin foto no es completa")
    subir("202", "pieza.jpg", JPG, "image/jpeg")
    check(caso("202")["completa"] is True, "un JPG cuenta como foto")

    # --- 4. Comentario editable; vaciarlo lo quita --------------------------------
    r = client.patch(URL.format("201"), json={"comentario": "Corregido: la pieza venía rayada"}).json()
    check(r["comentario"] == "Corregido: la pieza venía rayada" and r["completa"], "se reescribe")
    r = client.patch(URL.format("201"), json={"comentario": ""}).json()
    check(r["comentario"] is None and r["completa"] is False and r["faltantes"] == ["comentario"], "vacío = sin comentario")
    client.patch(URL.format("201"), json={"comentario": "Pieza revisada"})
    check(client.patch(URL.format("201"), json={"comentario": "x" * 2001}).status_code == 400, "máximo 2000")
    check(client.patch(URL.format("201"), json={"comentario": "ok", "completa": True}).status_code == 422,
          "'completa' no se puede escribir (se calcula)")
    check(client.patch(URL.format("201"), json={}).status_code == 400, "PATCH vacío")
    r = client.patch(URL.format("201"), json={"revisado": False}).json()
    check(r["completa"] is False and r["faltantes"] == ["revisado"], "quitar el check la deja incompleta")
    client.patch(URL.format("201"), json={"revisado": True})

    # --- 5. Anular (no borrar) una foto subida por error ---------------------------
    fotos = [e for e in caso("201")["evidencias"] if e["es_foto"]]
    fid = fotos[0]["id"]
    check(client.patch(URL.format("201") + f"/evidencias/{fid}", json={"anulada": True}).status_code == 400,
          "anular exige motivo")
    check(client.patch(URL.format("201") + f"/evidencias/{fid}", json={"anulada": True, "motivo": "  "}).status_code == 400,
          "motivo de espacios no cuenta")
    check(client.patch(URL.format("201") + f"/evidencias/{fid}", json={"anulada": True, "motivo": "x" * 301}).status_code == 400,
          "motivo máximo 300")
    d = client.patch(URL.format("201") + f"/evidencias/{fid}", json={"anulada": True, "motivo": "Foto de otro caso"}).json()
    anulada = next(e for e in d["evidencias"] if e["id"] == fid)
    check(anulada["anulada_en"] and anulada["anulada_por"] == "gaby@test.mx" and anulada["anulada_motivo"] == "Foto de otro caso",
          "la anulación registra quién, cuándo y motivo")
    check(d["completa"] is False and d["faltantes"] == ["foto"], "anular la única foto la deja incompleta")
    check(len(d["evidencias"]) == 2, "la evidencia anulada sigue en la lista (no se borra)")
    with get_db() as conn:
        servidor = conn.execute("SELECT nombre_servidor FROM ml_devolucion_archivos WHERE id=?", (fid,)).fetchone()[0]
    check((router_dev.EVIDENCE_DIR / servidor).is_file(), "el archivo sigue en el volumen")
    check(client.get(URL.format("201") + f"/evidencias/{fid}").status_code == 200, "la anulada se sigue descargando")
    d = client.patch(URL.format("201") + f"/evidencias/{fid}", json={"anulada": False}).json()
    restaurada = next(e for e in d["evidencias"] if e["id"] == fid)
    check(restaurada["anulada_en"] is None and restaurada["anulada_motivo"] is None and d["completa"], "restaurar")
    check(client.patch(URL.format("201") + "/evidencias/99999", json={"anulada": True, "motivo": "x"}).status_code == 404, "404")
    check(client.patch(URL.format("202") + f"/evidencias/{fid}", json={"anulada": True, "motivo": "x"}).status_code == 404,
          "no se puede anular la evidencia de OTRO caso")

    # --- 6. Cupo: 10 ACTIVAS; las anuladas no ocupan lugar -------------------------
    for n in range(10):
        check(subir("203", f"f{n}.png", PNG, "image/png").status_code == 200, f"foto {n}")
    check(subir("203", "f10.png", PNG, "image/png").status_code == 400, "11a activa rechazada")
    ids = [e["id"] for e in caso("203")["evidencias"]]
    client.patch(URL.format("203") + f"/evidencias/{ids[0]}", json={"anulada": True, "motivo": "borrosa"})
    check(subir("203", "f11.png", PNG, "image/png").status_code == 200, "anular libera cupo")
    r = client.patch(URL.format("203") + f"/evidencias/{ids[0]}", json={"anulada": False})
    check(r.status_code == 400 and "10" in r.json()["detail"], "restaurar con 10 activas se rechaza")
    with get_db() as conn:
        try:
            conn.execute("UPDATE ml_devolucion_archivos SET anulada_en=NULL WHERE id=?", (ids[0],))
            check(False, "el trigger debió rechazar")
        except sqlite3.IntegrityError:
            check(True, "el trigger de BD también protege el cupo al restaurar")

    # --- 7. Aplica a No entregado --------------------------------------------------
    client.patch(URL.format("envio-9"), json={"revisado": True, "comentario": "Paquete regresó cerrado"})
    subir("envio-9", "caja.png", PNG, "image/png")
    e = caso("envio-9")
    check(e["origen"] == "envio" and e["completa"] is True, "No entregado también puede quedar completo")

    # --- 8. Filtro, contador y Excel ----------------------------------------------
    todos = client.get("/api/devoluciones", params=TODOS).json()
    check(todos["completas"] == 3 and todos["total"] == 4, (todos["completas"], todos["total"]))
    si = client.get("/api/devoluciones", params={**TODOS, "completa": "si"}).json()
    check({i["claim_id"] for i in si["items"]} == {"201", "202", "envio-9"} and si["completas"] == 3, "filtro completas")
    no = client.get("/api/devoluciones", params={**TODOS, "completa": "no"}).json()
    check([i["claim_id"] for i in no["items"]] == ["203"] and no["completas"] == 0, "filtro incompletas")
    check(client.get("/api/devoluciones", params={**TODOS, "completa": "otro"}).status_code == 422, "valor inválido")
    resp = client.get("/api/devoluciones/export.xlsx", params={**TODOS, "completa": "no"})
    filas = list(load_workbook(BytesIO(resp.content)).active.iter_rows(values_only=True))
    check(list(filas[0]) == router_dev.COLUMNAS_EXCEL and "Comentario" in filas[0] and "Completa" in filas[0], "encabezados")
    fila = dict(zip(filas[0], filas[1]))
    check(len(filas) == 2 and fila["Reclamo / envío"] == "203", "el Excel respeta el filtro Completa")
    check(fila["Completa"] == "No: falta revisado, comentario" and fila["Comentario"] is None, fila["Completa"])
    resp = client.get("/api/devoluciones/export.xlsx", params={**TODOS, "completa": "si"})
    hoja = load_workbook(BytesIO(resp.content)).active
    filas = list(hoja.iter_rows(values_only=True))
    fila = dict(zip(filas[0], next(f for f in filas[1:] if f[3] == "201")))
    check(fila["Completa"] == "Sí" and fila["Comentario"] == "Pieza revisada", "fila completa en Excel")
    col_sol = router_dev.COLUMNAS_EXCEL.index("Fecha de solicitud") + 1
    check(isinstance(fila["Fecha de solicitud"], datetime)
          and hoja.cell(row=2, column=col_sol).number_format == "dd/mm/yyyy hh:mm",
          "la fecha de solicitud conserva su formato aunque se recorrieron columnas")

    # --- 9. Migración sobre BD vieja (idempotente) --------------------------------
    legacy = sqlite3.connect(":memory:")
    legacy.executescript("""
        CREATE TABLE ml_devoluciones (cuenta_ml TEXT, claim_id TEXT, revisado INTEGER);
        CREATE TABLE ml_devolucion_archivos (id INTEGER PRIMARY KEY, cuenta_ml TEXT, claim_id TEXT,
            nombre_original TEXT, nombre_servidor TEXT, tipo TEXT, tamano INTEGER, usuario TEXT, creado_en TEXT);
        CREATE TRIGGER trg_ml_devolucion_max_archivos BEFORE INSERT ON ml_devolucion_archivos
        WHEN (SELECT COUNT(*) FROM ml_devolucion_archivos WHERE cuenta_ml=NEW.cuenta_ml AND claim_id=NEW.claim_id) >= 10
        BEGIN SELECT RAISE(ABORT, 'maximo 10 archivos'); END;
        INSERT INTO ml_devoluciones VALUES ('principal', '1', 1);
    """)
    for _ in range(2):
        _migrar_comentario_y_anulacion_devoluciones(legacy.cursor())
    cols = {r[1] for r in legacy.execute("PRAGMA table_info(ml_devoluciones)")}
    check({"comentario", "comentario_usuario", "comentario_fecha"} <= cols, "columnas de comentario")
    cols = {r[1] for r in legacy.execute("PRAGMA table_info(ml_devolucion_archivos)")}
    check({"anulada_en", "anulada_por", "anulada_motivo"} <= cols, "columnas de anulación")
    check(legacy.execute("SELECT revisado FROM ml_devoluciones").fetchone() == (1,), "conserva las marcas existentes")
    for n in range(10):
        legacy.execute("INSERT INTO ml_devolucion_archivos (cuenta_ml, claim_id, nombre_servidor, anulada_en) "
                       "VALUES ('principal','1',?, ?)", (f"s{n}", "2026-12-16" if n == 0 else None))
    legacy.execute("INSERT INTO ml_devolucion_archivos (cuenta_ml, claim_id, nombre_servidor) VALUES ('principal','1','s10')")
    check(True, "el trigger recreado cuenta sólo activas (10 activas + 1 anulada)")
    try:
        legacy.execute("INSERT INTO ml_devolucion_archivos (cuenta_ml, claim_id, nombre_servidor) VALUES ('principal','1','s11')")
        check(False, "la 11a activa debió rechazarse")
    except sqlite3.IntegrityError:
        check(True, "la 11a activa se rechaza en BD vieja migrada")
finally:
    app.dependency_overrides.clear()

print(f"✅ devolución completa (revisado + foto + comentario): {verificaciones} verificaciones")
