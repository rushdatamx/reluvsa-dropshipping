"""Kits VAZLO dentro del portal (docs/kits-vazlo-portal.md).

Fija lo que NO se puede romper:
  R1. Mismo resultado que el script aprobado por RELUVSA (si el master real está a mano).
  R2. Códigos KVZ PERMANENTES: una firma conserva su código; quitar una pieza del master no
      renumera los demás kits; un kit nuevo recibe MAX + 1; un código no se reutiliza.
  R3. Los kits "¿Revisar?" NUNCA van a Publicaciones (van a "Kits por revisar").
  R4. Títulos ≤ 60; precio y stock vacíos (None), nunca 0.
  R5. /analizar no escribe en la BD; /generar registra códigos y kit_componentes (VAZLO).
  R6. Matcher: VAZLO cruza EXACTO (sólo tolera -MX); '1012' no cae en un kit con '1012R'.

Correr:  ./.venv/bin/python scripts/test_kits_vazlo_portal.py
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP, "t.db")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import openpyxl  # noqa: E402

from database import get_db, init_database  # noqa: E402
from services import kits_vazlo as kv  # noqa: E402
from services.generador_plantilla import COLUMNAS, ConfiguracionProveedor, escribir_xlsx  # noqa: E402
from services.matcher import _match_por_kit  # noqa: E402

fallos = []


def check(cond, msg):
    print(("  ✅ " if cond else "  ❌ ") + msg)
    if not cond:
        fallos.append(msg)


ENC = ["MARCA", "MODELO", "CILINDRAJE", "AÑOS", "POSICIÓN", "LINEA", "PRODUCTO", "DESCRIPCION",
       "Notas Esp", "Link imagen", "Precio", "Existencias"]
FILAS = [
    # Cavalier: 8476H (DER.) + 8607 (TRAS., sólo AUT.) -> kit etiquetado AUT.
    ("CHEVROLET", "CAVALIER", "L3 1.3", "2022-2024", "DER.", "SOPORTE DE MOTOR", "8476H", ""),
    ("CHEVROLET", "CAVALIER", "L3 1.3", "2022-2024", "TRAS.", "SOPORTE DE MOTOR", "8607", "AUT"),
    # Sentra: la misma rótula en los dos lados = PAR.
    ("NISSAN", "SENTRA", "- -", "2010-2012", "DEL. IZQ.", "RÓTULA", "60-086", ""),
    ("NISSAN", "SENTRA", "- -", "2010-2012", "DEL. DER.", "RÓTULA", "60-086", ""),
    # Jetta: dos rótulas distintas en la misma posición (A4/A5) -> ¿REVISAR?
    ("VOLKSWAGEN", "JETTA", "- -", "2005-2005", "DEL.", "RÓTULA", "40-057", "A4"),
    ("VOLKSWAGEN", "JETTA", "- -", "2005-2005", "DEL.", "RÓTULA", "40-382", "A5"),
    # Figo: gemelas 7872 / 7872-MX -> el kit usa la -MX (así factura VAZLO).
    ("FORD", "FIGO", "L4 1.5", "2016-2019", "DER.", "SOPORTE DE MOTOR", "7872", ""),
    ("FORD", "FIGO", "L4 1.5", "2016-2019", "DER.", "SOPORTE DE MOTOR", "7872-MX", ""),
    ("FORD", "FIGO", "L4 1.5", "2016-2019", "IZQ.", "SOPORTE DE MOTOR", "7873", ""),
    # Título largo a propósito (modelo extenso).
    ("MERCEDES-BENZ", "SPRINTER 2500 CHASIS CABINA EXTRA LARGO", "L4 2.1", "2015-2018", "DER.",
     "SOPORTE DE TRANSMISIÓN", "9901", ""),
    ("MERCEDES-BENZ", "SPRINTER 2500 CHASIS CABINA EXTRA LARGO", "L4 2.1", "2015-2018", "IZQ.",
     "SOPORTE DE TRANSMISIÓN", "9902", ""),
]


def _master(filas, nombre):
    ruta = os.path.join(_TMP, nombre)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(ENC)
    for f in filas:
        ws.append(list(f) + ["", "", None, None])
    wb.save(ruta)
    return ruta


init_database()
M = _master(FILAS, "master.xlsx")

print("\n[1] Armado (regla aprobada)")
filas, desc, a_mx = kv.leer_master(M)
kits, aplica = kv.generar(filas)
por_skus = {tuple(sorted(comps)): (k, comps, alt) for k, (comps, alt) in kits.items()}
cav = por_skus.get(("8476H", "8607"))
check(cav is not None, "Cavalier: kit 8476H + 8607")
check(any(k[1] == cav[0][1] and k[5] == "AUT." for k in aplica) if cav else False,
      "Cavalier: el kit dice AUT.")
sen = por_skus.get(("60-086",))
check(sen is not None and sen[1]["60-086"][0] == 2 and kv.nombre_kit("RÓTULA", sen[1]).startswith("PAR"),
      "Sentra: la misma rótula en ambos lados es PAR (cantidad 2)")
jet = por_skus.get(("40-057", "40-382"))
check(jet is not None and bool(jet[2]), "Jetta 2005: marcado ¿REVISAR? (A4 / A5)")
fig = por_skus.get(("7872-MX", "7873"))
check(fig is not None, "Figo: el kit usa la gemela 7872-MX, no 7872")

print("\n[2] Códigos KVZ permanentes")
with get_db() as conn:
    c1 = kv.asignar_codigos(conn, kits)
with get_db() as conn:
    c2 = kv.asignar_codigos(conn, kits)
check(c1 == c2, "correr dos veces da los mismos códigos")
check(sorted(c1.values()) == [f"KVZ-{i:05d}" for i in range(1, len(kits) + 1)],
      "tabla vacía: numeración consecutiva desde KVZ-00001")
sin_7873 = [f for f in FILAS if f[6] != "7873"] + [
    ("FORD", "FIGO", "L4 1.5", "2016-2019", "IZQ.", "SOPORTE DE MOTOR", "7874", "")]
kits_b, _ = kv.generar(kv.leer_master(_master(sin_7873, "master_b.xlsx"))[0])
with get_db() as conn:
    c3 = kv.asignar_codigos(conn, kits_b)
comunes = set(kits) & set(kits_b)
check(comunes and all(c1[k] == c3[k] for k in comunes),
      "cambiar una pieza del master NO renumera los demás kits")
nuevo = [k for k in kits_b if k not in kits]
maximo = max(int(c[4:]) for c in c1.values())
check(len(nuevo) == 1 and c3[nuevo[0]] == f"KVZ-{maximo + 1:05d}", "el kit nuevo recibe MAX + 1")
with get_db() as conn:
    c4 = kv.asignar_codigos(conn, kits)
check(c4 == c1, "el kit que desapareció conserva su código al volver (no se reutiliza)")
with get_db() as conn:
    prov = kv.codigos_provisionales(conn, kits_b)
    antes = conn.execute("SELECT COUNT(*) FROM kits_vazlo_codigos").fetchone()[0]
check(prov == c3, "codigos_provisionales coincide con lo asignado")

print("\n[3] Filas de publicación")
res = kv.filas_publicacion(kits, aplica, c1, {"8476H": ["https://x/8476H.jpg"], "8607": ["https://x/8607.jpg"]})
skus_pub = {f.sku for f in res.filas}
check(c1[jet[0]] not in skus_pub, "el kit ¿REVISAR? NO va a Publicaciones")
check(any(f.sku == c1[jet[0]] for f, _ in res.por_revisar), "el kit ¿REVISAR? va a Kits por revisar")
check(all(len(f.titulo) <= 60 for f in res.filas), "todos los títulos ≤ 60")
check(len(res.titulos_por_corregir) >= 1 and all(len(e["titulo_candidato"]) > 60
                                                  for e in res.titulos_por_corregir),
      "el título largo va a Títulos por corregir (sin recortar)")
check(all(f.precio is None and f.stock is None for f in res.filas), "precio y stock vacíos, nunca 0")
cav_fila = next(f for f in res.filas if f.sku == c1[cav[0]])
# Con marca mide 67: la cascada la quita antes de abreviar la línea (como VAZLO piezas).
check(cav_fila.titulo == "KIT SOPORTE DE MOTOR para CAVALIER L3 1.3 2022/2024 AUT.",
      f"título Cavalier (sin marca por la cascada): {cav_fila.titulo}")
check(cav_fila.imagenes == ["https://x/8476H.jpg", "https://x/8607.jpg"], "galería con las fotos de sus piezas")
check("2 × 60-086" in next(f.descripcion for f in res.filas if f.sku == c1[sen[0]]),
      "la descripción lista las piezas con cantidad")
solo = kv.filas_publicacion(kits, aplica, c1, lineas=["RÓTULA"])
check({f.linea for f in solo.filas} == {"RÓTULA"}, "filtro por línea")



def _ubicaciones(r):
    u = {}
    for hoja, skus in (("Publicaciones", (f.sku for f in r.filas)),
                       ("Títulos por corregir", (t["sku"] for t in r.titulos_por_corregir)),
                       ("Kits por revisar", (f.sku for f, _ in r.por_revisar))):
        for sku in skus:
            u.setdefault(sku, set()).add(hoja)
    return u


comp = kv.filas_componentes(kits, c1, _ubicaciones(res))
cav_c = [c for c in comp if c["kit"] == c1[cav[0]]]
check([(c["pieza"], c["cantidad"]) for c in cav_c] == [("8476H", 1), ("8607", 1)]
      and {c["posicion"] for c in cav_c} == {"DER.", "TRAS."}
      and all("Publicaciones" in c["hoja"] for c in cav_c),
      "Componentes: el Cavalier sale con 2 filas (8476H DER. + 8607 TRAS.) en Publicaciones")
sen_c = [c for c in comp if c["kit"] == c1[sen[0]]]
check(len(sen_c) == 1 and sen_c[0]["pieza"] == "60-086" and sen_c[0]["cantidad"] == 2
      and sen_c[0]["nombre"].startswith("PAR"), "Componentes: el par del Sentra es UNA fila con cantidad 2")
jet_c = [c for c in comp if c["kit"] == c1[jet[0]]]
check({c["pieza"] for c in jet_c} == {"40-057", "40-382"} and all(c["hoja"] == "Kits por revisar" for c in jet_c),
      "Componentes: el kit ¿REVISAR? trae sus piezas con hoja «Kits por revisar»")
check(len(comp) == sum(len(kits[k][0]) for k in kits if c1[k] in _ubicaciones(res)),
      "Componentes: una fila por pieza de cada kit del archivo")
solo_c = kv.filas_componentes(kits, c1, _ubicaciones(solo))
check(solo_c and {c["linea"] for c in solo_c} == {"RÓTULA"}, "Componentes: respeta el filtro por línea")
check(all(f"{c['cantidad']} × {c['pieza']}" in next(
    f.descripcion for f in res.filas + [x for x, _ in res.por_revisar] if f.sku == c["kit"])
    for c in comp if any(f.sku == c["kit"] for f in res.filas + [x for x, _ in res.por_revisar])),
      "Componentes: cada pieza coincide con «Incluye:» de la descripción")

destino = os.path.join(_TMP, "plantilla.xlsx")
escribir_xlsx(res.filas, ConfiguracionProveedor(codigo_bodega="VAZLO", marca="VAZLO"), destino,
              titulos_por_corregir=res.titulos_por_corregir, kits_por_revisar=res.por_revisar,
              componentes_kits=comp)
wb = openpyxl.load_workbook(destino)
check(wb.sheetnames == ["Publicaciones", "Títulos por corregir", "Kits por revisar", "Componentes de kits"],
      f"hojas del libro: {wb.sheetnames}")
ws = wb["Kits por revisar"]
hdr_rev = [c.value for c in ws[1]]
check(hdr_rev[-2:] == ["DETALLE A REVISAR", "COMPONENTES"]
      and "40-057" in (ws.cell(2, hdr_rev.index("DETALLE A REVISAR") + 1).value or ""),
      "Kits por revisar trae el DETALLE de las opciones")
txt = ws.cell(2, len(hdr_rev)).value or ""
check(txt == "2 × 40-057 (DEL.); 2 × 40-382 (DEL.)", f"Kits por revisar trae la columna COMPONENTES: {txt}")
wc = wb["Componentes de kits"]
check([c.value for c in wc[1]] == ["KIT (KVZ)", "NOMBRE DEL KIT", "LÍNEA", "PIEZA (SKU VAZLO)",
                                   "CANTIDAD", "POSICIÓN", "HOJA"], "Componentes de kits: encabezados")
check(wc.max_row == len(comp) + 1 and all(isinstance(r[4].value, int) for r in wc.iter_rows(min_row=2)),
      "Componentes de kits: una fila por pieza y CANTIDAD numérica")
check(bool(wc.auto_filter.ref) and wc.freeze_panes == "A2", "Componentes de kits: autofiltro y encabezado fijo")
pub_hdr = [c.value for c in wb["Publicaciones"][1]]
check("COMPONENTES" not in pub_hdr and len(pub_hdr) == len(COLUMNAS),
      "Publicaciones NO cambia (mismas columnas de la plantilla ML)")
otro = os.path.join(_TMP, "sin_componentes.xlsx")
escribir_xlsx(res.filas, ConfiguracionProveedor(codigo_bodega="VAZLO", marca="VAZLO"), otro,
              titulos_por_corregir=res.titulos_por_corregir)
check("Componentes de kits" not in openpyxl.load_workbook(otro, read_only=True).sheetnames,
      "sin componentes_kits (otros proveedores) no hay pestaña nueva")
pub = wb["Publicaciones"]
hdr = [c.value for c in pub[1]]
fila2 = [c.value for c in pub[2]]
check(fila2[hdr.index("Precio")] is None and fila2[hdr.index("Cantidad")] is None
      and fila2[hdr.index("VAZLO")] is None, "Precio, Cantidad y bodega VAZLO vacíos en la plantilla")
con_fotos = [[c.value for c in r] for r in pub.iter_rows(min_row=2) if r[hdr.index("SKU")].value == c1[cav[0]]]
check(con_fotos and con_fotos[0][hdr.index("Imagen2")] == "https://x/8607.jpg",
      "la plantilla escribe la galería del kit (Imagen2 = segunda pieza)")

print("\n[4] Router: analizar no escribe; generar registra códigos y Módulo 1")
_TMP2 = tempfile.mkdtemp()
os.environ["DATABASE_PATH"] = os.path.join(_TMP2, "r.db")
import importlib  # noqa: E402
import database  # noqa: E402
importlib.reload(database)
database.init_database()
import routers.publicaciones as rp  # noqa: E402
rp.get_db = database.get_db
from services.perfiles_catalogo import perfil_de  # noqa: E402
r = rp._analizar_kits_vazlo(perfil_de("VAZLO"), Path(M), None, None)
with database.get_db() as conn:
    n_cod = conn.execute("SELECT COUNT(*) FROM kits_vazlo_codigos").fetchone()[0]
    n_kc = conn.execute("SELECT COUNT(*) FROM kit_componentes").fetchone()[0]
check(r["formato"] == "kits_vazlo" and r["kits"]["total"] == len(kits) and r["kits"]["por_revisar"] == 1,
      f"análisis: {r['kits']['total']} kits, {r['kits']['por_revisar']} por revisar")
check(n_cod == 0 and n_kc == 0, "analizar NO escribe en la BD")
filas_g, corr, rev, _, cfg, comp_g = rp._generar_kits_vazlo(Path(M), None, None, "", "", "")
check(len(comp_g) == sum(len(c) for c, _ in kits.values()) and comp_g[0]["kit"].startswith("KVZ-"),
      "generar devuelve una fila de componentes por pieza de cada kit del archivo")
with database.get_db() as conn:
    n_cod = conn.execute("SELECT COUNT(*) FROM kits_vazlo_codigos").fetchone()[0]
    vazlo = conn.execute("SELECT id FROM proveedores WHERE codigo_bodega='VAZLO'").fetchone()[0]
    kc = conn.execute("SELECT kit_sku, componente_codigo, cantidad, proveedor_id FROM kit_componentes").fetchall()
check(n_cod == len(kits), "generar registra un código por kit")
check(len(kc) == sum(len(c) for c, _ in kits.values()) and all(x[3] == vazlo for x in kc),
      "generar carga kit_componentes con el proveedor VAZLO")
check(any(x[1] == "7872-MX" for x in kc) and not any(x[1] == "7872" for x in kc),
      "kit_componentes usa el código que factura VAZLO (7872-MX)")
try:
    rp._es_kits_vazlo(perfil_de("KG"), "kits")
    check(False, "Kits en otro proveedor -> 400")
except rp.HTTPException as exc:
    check(exc.status_code == 400, "Kits en otro proveedor -> 400")
check(rp._es_kits_vazlo(perfil_de("VAZLO"), "") is False, "tipo vacío = individuales (compatibilidad)")

print("\n[5] Matcher: cruce exacto para VAZLO")
with database.get_db() as conn:
    vz = conn.execute("SELECT id FROM proveedores WHERE codigo_bodega='VAZLO'").fetchone()[0]
    ventas = [("V1", "KVZ-90001", "KIT SOPORTE para FORD FIGO"),
              ("V2", "KVZ-90002", "KIT BUJE para X"),
              ("V3", "KVZ-90003", "KIT SOPORTE para A"),
              ("V4", "KVZ-90004", "KIT SOPORTE para B")]
    for nv, sku, tit in ventas:
        conn.execute("INSERT INTO ventas_ml (num_venta, sku, fecha_venta, titulo) VALUES (?,?,?,?)",
                     (nv, sku, "2026-11-10T10:00:00", tit))
        conn.execute("INSERT INTO envios_colecta (num_envio, num_venta, num_venta_ml, proveedor_id, fecha_venta) "
                     "VALUES (?,?,?,?,?)", ("E" + nv, nv, nv, vz, "2026-11-10T10:00:00"))
    for kit, comp in [("KVZ-90001", "7872-MX"), ("KVZ-90001", "7873"), ("KVZ-90002", "1012R"),
                      ("KVZ-90002", "6451002"), ("KVZ-90003", "5555"), ("KVZ-90004", "5555"),
                      ("KVZ-90004", "5556")]:
        conn.execute("INSERT INTO kit_componentes (kit_sku, componente_codigo, cantidad, proveedor_id) "
                     "VALUES (?,?,1,?)", (kit, comp, vz))
    m = _match_por_kit(conn, vz, "7872-MX", "SOPORTE", "2026-11-18")
    check(m is not None and m["num_venta"] == "V1", "'7872-MX' cruza con el kit que lo contiene")
    conn.execute("DELETE FROM factura_conceptos")
    m = _match_por_kit(conn, vz, "7872", "SOPORTE", "2026-11-18")
    check(m is not None and m["num_venta"] == "V1", "'7872' (sin -MX) también cruza: misma pieza")
    check(_match_por_kit(conn, vz, "1012", "BUJE", "2026-11-18") is None,
          "'1012' NO cruza con un kit que trae '1012R'")
    check(_match_por_kit(conn, vz, "1002", "BUJE", "2026-11-18") is None,
          "'1002' NO cruza con un kit que trae '6451002'")
    check(_match_por_kit(conn, vz, "5555", "", "2026-11-18") is None,
          "pieza en 2 kits distintos sin desempate -> no se adivina")
    m = _match_por_kit(conn, vz, "6451002", "BUJE", "2026-11-18")
    check(m is not None and m["num_venta"] == "V2", "el código completo '6451002' sí cruza")

print("\n[6] Mismo resultado que el script aprobado (master real, si está a mano)")
REAL = Path(__file__).resolve().parents[2] / "kits-vazlo" / "MASTER VAZLO UNIFICADO.xlsx"
SCRIPT = Path(__file__).resolve().parents[2] / "kits-vazlo" / "generar_kits_vazlo.py"
if REAL.exists() and SCRIPT.exists():
    import importlib.util  # noqa: E402
    spec = importlib.util.spec_from_file_location("script_kits", SCRIPT)
    sk = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sk)
    f_s, _, _ = sk.leer_master(str(REAL))
    kits_s, cod_s, apl_s = sk.generar(f_s)
    f_p, _, _ = kv.leer_master(REAL)
    kits_p, apl_p = kv.generar(f_p)
    import sqlite3  # noqa: E402
    mem = sqlite3.connect(":memory:")
    mem.row_factory = sqlite3.Row
    mem.execute("CREATE TABLE kits_vazlo_codigos (firma TEXT PRIMARY KEY, codigo TEXT UNIQUE, linea TEXT, creado_en TEXT)")
    cod_p = kv.asignar_codigos(mem, kits_p)
    check(len(kits_p) == 12063 and sum(1 for _, a in kits_p.values() if a) == 4166,
          f"12,063 kits / 4,166 por revisar (portal: {len(kits_p)} / {sum(1 for _, a in kits_p.values() if a)})")
    check(sum(len(kv.rangos(y)) for y in apl_p.values()) == 40051, "40,051 aplicaciones")
    check(sum(len(c) for c, _ in kits_p.values()) == 29701, "29,701 componentes")
    check(cod_p == cod_s and dict(apl_p) == dict(apl_s) and kits_p == kits_s,
          "códigos, kits y aplicaciones idénticos al script aprobado")
else:
    print("  (se omite: kits-vazlo/MASTER VAZLO UNIFICADO.xlsx no está en esta máquina)")

print()
if fallos:
    print(f"❌ {len(fallos)} FALLA(S)")
    sys.exit(1)
print("✅ TODO OK — kits VAZLO en el portal")
