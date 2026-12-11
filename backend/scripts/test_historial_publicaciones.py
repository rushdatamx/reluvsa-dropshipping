"""
Regresión del historial de reportes de Publicaciones masivas (Módulo 2).

Fija:
- el .xlsx generado se MUEVE al volumen (UPLOADS_DIR/publicaciones) y queda fila;
- retención de 30 días: lo vencido se borra con su archivo, lo vigente se queda,
  los huérfanos viejos se limpian;
- la re-descarga suma el contador; 404 si no existe, 410 si falta el archivo;
- 🔴 si guardar el historial FALLA, /generar igual entrega la plantilla;
- el nombre en disco lo genera el servidor (un valor manipulado en BD no se sirve).

    /usr/bin/python3 scripts/test_historial_publicaciones.py
"""
import io
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

_TMP = Path(tempfile.mkdtemp(prefix="hist_pub_"))
os.environ["DATABASE_PATH"] = str(_TMP / "test.db")
os.environ["UPLOADS_DIR"] = str(_TMP / "uploads")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpyxl  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from database import get_db, init_database  # noqa: E402
from models import UserInfo  # noqa: E402
from routers import publicaciones as rp  # noqa: E402
from routers.auth import require_admin  # noqa: E402
from services import historial_publicaciones as hp  # noqa: E402
from services.generador_plantilla import FilaPublicacion  # noqa: E402

_ok = _fail = 0


def check(nombre, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print(f"  ✓ {nombre}")
    else:
        _fail += 1
        print(f"  ✗ {nombre}  {extra}")


init_database()
USER = UserInfo(user_id=1, email="gaby@reluvsa.com", rol="admin")
app = FastAPI()
app.include_router(rp.router)
app.dependency_overrides[require_admin] = lambda: USER
client = TestClient(app)

check("la carpeta del historial vive bajo UPLOADS_DIR (volumen)",
      hp.REPORTES_DIR == Path(os.environ["UPLOADS_DIR"]) / "publicaciones")

# --- /generar con lectura y filas simuladas (el motor ya tiene sus propias suites) ---
rp._leer_o_400 = lambda ruta, perfil: SimpleNamespace(
    formato="legado", piezas=[{"clave": "KGP-1", "linea": "BOMBA DE AGUA"}], errores=[])
rp.generar_filas = lambda piezas, config, **kw: [
    FilaPublicacion("Bomba de agua para Nissan Tsuru 1.6 1992/2017", "KGP-1", "BOMBA DE AGUA",
                    450.0, "desc", "1992-2017", stock=3)]


def generar():
    return client.post("/api/publicaciones/generar",
                       data={"codigo_bodega": "KG", "lineas": '["BOMBA DE AGUA"]'},
                       files={"catalogo": ("master KG.xlsx", io.BytesIO(b"x"), "application/octet-stream")})


antes_tmp = {p.name for p in rp.TMP_DIR.iterdir()}
r = generar()
check("/generar responde 200", r.status_code == 200, r.text[:200])
wb = openpyxl.load_workbook(io.BytesIO(r.content))
check("la descarga es la plantilla (hoja Publicaciones con la fila)",
      wb["Publicaciones"].cell(2, 1).value.startswith("Bomba de agua"))
reporte_id = int(r.headers.get("x-reporte-id") or 0)
check("/generar devuelve X-Reporte-Id", reporte_id > 0)

with get_db() as conn:
    fila = conn.execute("SELECT * FROM reportes_publicaciones WHERE id=?", (reporte_id,)).fetchone()
check("se creó la fila del historial", fila is not None)
check("guarda proveedor, conteos, catálogo y usuario",
      fila and fila["codigo_bodega"] == "KG" and fila["publicaciones"] == 1
      and fila["titulos_por_corregir"] == 0 and fila["catalogo_nombre"] == "master KG.xlsx"
      and fila["usuario_email"] == "gaby@reluvsa.com", dict(fila) if fila else None)
check("el archivo quedó en el volumen", (hp.REPORTES_DIR / fila["archivo"]).is_file())
check("no quedó copia en el temporal de publicaciones",
      {p.name for p in rp.TMP_DIR.iterdir()} <= antes_tmp)

# --- listado ---
lista = client.get("/api/publicaciones/reportes").json()
check("el listado trae retención 30", lista["retencion_dias"] == 30)
check("el listado incluye el reporte disponible y sin exponer la ruta en disco",
      lista["reportes"][0]["id"] == reporte_id and lista["reportes"][0]["disponible"]
      and "archivo" not in lista["reportes"][0])
check("el listado decodifica filtros", lista["reportes"][0]["filtros"]["lineas"] == ["BOMBA DE AGUA"])

# --- re-descarga ---
r2 = client.get(f"/api/publicaciones/reportes/{reporte_id}/descargar")
check("re-descarga 200 con el mismo contenido", r2.status_code == 200 and r2.content == r.content)
with get_db() as conn:
    f2 = conn.execute("SELECT descargas, ultima_descarga_en FROM reportes_publicaciones WHERE id=?",
                      (reporte_id,)).fetchone()
check("la re-descarga suma el contador y la fecha", f2["descargas"] == 1 and f2["ultima_descarga_en"])
check("id inexistente -> 404", client.get("/api/publicaciones/reportes/99999/descargar").status_code == 404)

# --- nombre en disco manipulado: no se sirve nada fuera de la carpeta ---
secreto = _TMP / "secreto.xlsx"
secreto.write_bytes(b"no")
with get_db() as conn:
    conn.execute("UPDATE reportes_publicaciones SET archivo='../secreto.xlsx' WHERE id=?", (reporte_id,))
check("un nombre con ../ no se sirve (410)",
      client.get(f"/api/publicaciones/reportes/{reporte_id}/descargar").status_code == 410)

# --- archivo borrado a mano -> 410 ---
r3 = generar()
id3 = int(r3.headers["x-reporte-id"])
with get_db() as conn:
    arch3 = conn.execute("SELECT archivo FROM reportes_publicaciones WHERE id=?", (id3,)).fetchone()[0]
(hp.REPORTES_DIR / arch3).unlink()
check("fila sin archivo -> 410", client.get(f"/api/publicaciones/reportes/{id3}/descargar").status_code == 410)
check("fila sin archivo se lista como no disponible",
      [x for x in client.get("/api/publicaciones/reportes").json()["reportes"] if x["id"] == id3][0]["disponible"] is False)

# --- retención 30 días ---
viejo = generar(); id_viejo = int(viejo.headers["x-reporte-id"])
casi = generar(); id_casi = int(casi.headers["x-reporte-id"])
with get_db() as conn:
    conn.execute("UPDATE reportes_publicaciones SET creado_en=? WHERE id=?",
                 ((datetime.now() - timedelta(days=31)).isoformat(timespec="seconds"), id_viejo))
    conn.execute("UPDATE reportes_publicaciones SET creado_en=? WHERE id=?",
                 ((datetime.now() - timedelta(days=29)).isoformat(timespec="seconds"), id_casi))
    arch_viejo = conn.execute("SELECT archivo FROM reportes_publicaciones WHERE id=?", (id_viejo,)).fetchone()[0]
huerfano_viejo = hp.REPORTES_DIR / ("a" * 32 + ".xlsx")
huerfano_nuevo = hp.REPORTES_DIR / ("b" * 32 + ".xlsx")
huerfano_viejo.write_bytes(b"x"); huerfano_nuevo.write_bytes(b"x")
hace_31 = time.time() - 31 * 86400
os.utime(huerfano_viejo, (hace_31, hace_31))

ids = {x["id"] for x in client.get("/api/publicaciones/reportes").json()["reportes"]}
check("reporte de 31 días se purga del listado", id_viejo not in ids)
check("reporte de 29 días se conserva", id_casi in ids)
check("el archivo del vencido se borró", not (hp.REPORTES_DIR / arch_viejo).exists())
check("huérfano viejo se borró", not huerfano_viejo.exists())
check("huérfano reciente se conserva", huerfano_nuevo.exists())
check("vencido -> 404 al descargar",
      client.get(f"/api/publicaciones/reportes/{id_viejo}/descargar").status_code == 404)
with get_db() as conn:
    check("purga idempotente", hp.purgar_vencidos(conn) == 0)

# --- 🔴 un fallo del historial NO rompe la descarga ---
original = rp.registrar_reporte


def _explota(*a, **k):
    raise RuntimeError("disco lleno")


rp.registrar_reporte = _explota
r4 = generar()
rp.registrar_reporte = original
check("si registrar falla, /generar sigue en 200", r4.status_code == 200)
check("...y entrega una plantilla válida",
      openpyxl.load_workbook(io.BytesIO(r4.content))["Publicaciones"].cell(2, 12).value == "KGP-1")
check("...sin X-Reporte-Id", not r4.headers.get("x-reporte-id"))
check("...y el temporal servido se borra después de enviarlo",
      {p.name for p in rp.TMP_DIR.iterdir()} <= antes_tmp)


# Falla del INSERT después de mover: el archivo regresa y se sirve igual.
class _ConnRota:
    def execute(self, *a, **k):
        raise RuntimeError("insert falla")


tmp_xlsx = _TMP / "suelto.xlsx"
tmp_xlsx.write_bytes(b"plantilla")
try:
    hp.registrar(_ConnRota(), tmp_xlsx, USER, {"codigo_bodega": "KG"})
    lanzo = False
except RuntimeError:
    lanzo = True
check("si el INSERT falla, registrar propaga el error", lanzo)
check("...y regresa el archivo a su lugar (no queda huérfano)", tmp_xlsx.read_bytes() == b"plantilla")

print(f"\n{'='*54}")
print(f"  {_ok} pasaron · {_fail} fallaron")
print(f"{'='*54}\n")
sys.exit(1 if _fail else 0)
