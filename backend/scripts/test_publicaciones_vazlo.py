"""Regresión del master VAZLO de Publicaciones Masivas.

Contrato: docs/master-vazlo-publicaciones-masivas.md. Sólo se lee la PRIMERA
pestaña; SKU = PRODUCTO tal cual; títulos LINEA + POSICIÓN + vehículo con el
reparto de años de KG; Precio (K) y Existencias (L) opcionales.
"""
import os
import re
import sys
import tempfile

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from services.generador_plantilla import (COLUMNAS, MAX_DESCRIPCION, ConfiguracionProveedor,
                                          escribir_xlsx, generar_filas_con_reporte)
from services.parser_catalogo import _motor_vazlo, cruzar_variantes, leer_catalogo_detallado
from services.perfiles_catalogo import perfil_de, proveedores_soportados
from services.precio_publicacion import calcular_precio
from services.imagenes_vazlo import asignar_imagenes_vazlo, leer_imagenes_vazlo
from services.validacion_imagenes import (RESOLUCION_INSUFICIENTE, VALIDA, _es_url_permitida,
                                          filtrar_imagenes)

OK = 0


def check(nombre, cond):
    global OK
    if not cond:
        print(f"FALLA: {nombre}")
        sys.exit(1)
    OK += 1
    print(f"ok  {nombre}")


HEADERS = ["MARCA", "MODELO", "CILINDRAJE", "AÑOS", "POSICIÓN", "LINEA", "PRODUCTO",
           "DESCRIPCION", "Notas Esp", "Link imagen", "Precio", "Existencias"]


def libro(filas, headers=HEADERS, otra_hoja=True):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "SOPORTE"
    ws.append(headers)
    for f in filas:
        ws.append(f)
    if otra_hoja:
        otra = wb.create_sheet("SUSPENSION")
        otra.append(HEADERS[:8])
        otra.append(["FORD", "FIESTA", "L4 1.6", "2010-2012", "DEL.", "HORQUILLA", "NO-LEER", None])
    tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
    tmp.close()
    wb.save(tmp.name)
    return tmp.name


def leer(filas, **kw):
    ruta = libro(filas, **kw)
    try:
        return leer_catalogo_detallado(ruta, perfil_de("VAZLO"))
    finally:
        os.unlink(ruta)


check("VAZLO es proveedor soportado", "VAZLO" in proveedores_soportados())
check("marca por default VAZLO", perfil_de("VAZLO").marca_ml == "VAZLO")

# --- motor ---------------------------------------------------------------
check("motor L4 2 -> L4 2.0L", _motor_vazlo("L4 2") == "L4 2.0L")
check("motor V6 3.5 -> V6 3.5L", _motor_vazlo("V6 3.5") == "V6 3.5L")
check("motor '- -' se omite", _motor_vazlo("- -") == "")
check("motor 'V6 -' -> V6", _motor_vazlo("V6 -") == "V6")
check("motor '- 2.5' -> 2.5L", _motor_vazlo("- 2.5") == "2.5L")
check("motor eléctrico", _motor_vazlo("- ELECTRIC/HYDROGEN") == "Eléctrico")
check("motor raro pasa tal cual", _motor_vazlo("L 249CC-CID") == "L 249CC-CID")

# --- lectura básica (precio/stock vacíos, como viene hoy el master) --------
lectura = leer([
    ["ACURA", "CL", "L4 2.2", "1997-1997", "DEL. DER.", "BASE DE AMORTIGUADOR", 5050, "KIT", None, None, None, None],
    ["HONDA", "ACCORD", "L4 2.3", "1998-2002", "DER.", "SOPORTE DE TRANSMISION", "7708H-MX", "AUT.", "ESPEC-1", None, None, None],
    ["HONDA", "ACCORD", "L4 2.3", "1998-2002", "DER.", "SOPORTE DE TRANSMISION", "7708H-MX", "STD.", "ESPEC-2", None, None, None],
    ["HONDA", "ACCORD", "- -", "---", "DER.", "SOPORTE DE TRANSMISION", "7708H-MX", None, None, None, None, None],
    ["HONDA", "ACCORD", "- -", "TODOS-TODOS", "-", "SOPORTE DE MOTOR", "7708H-MX", None, None, None, None, None],
    ["HONDA", "CIVIC", "L4 1.8", "2006-2006", "-", "SOPORTE DE MOTOR", "7708H-MX", None, None, None, None, None],
])
check("formato master_vazlo", lectura.formato == "master_vazlo")
check("sólo la primera pestaña", all(p["clave"] != "NO-LEER" for p in lectura.piezas) and lectura.filas_master == 6)
claves = {p["clave"] for p in lectura.piezas}
check("SKU entero sin .0 y SKU texto intacto", claves == {"5050", "7708H-MX"})
check("años inválidos excluidos con motivo",
      sum(1 for e in lectura.errores if e["motivo"] == "Años de compatibilidad inválidos") == 2)
check("duplicado que sólo cambia H se colapsa", lectura.duplicados_descartados == 1)
honda = next(p for p in lectura.piezas if p["clave"] == "7708H-MX")
check("notas H acumuladas en la compatibilidad", honda["compatibilidades"][0]["notas"] == ["AUT.", "STD."])
check("especificaciones I únicas", honda["especificaciones"] == ["ESPEC-1", "ESPEC-2"])
check("SKU con 2 LINEA conserva ambas", honda["lineas"] == ["SOPORTE DE TRANSMISION", "SOPORTE DE MOTOR"])
check("precio ausente -> costo None, sin error de precio",
      all(p["costo"] is None for p in lectura.piezas) and not lectura.precio_presente
      and not any("Precio" in e["motivo"] for e in lectura.errores))
check("stock ausente -> None", all(p["stock"] is None for p in lectura.piezas))

config = ConfiguracionProveedor(codigo_bodega="VAZLO", marca="VAZLO", descripcion_base="GARANTIA FIJA")
filas, reporte = generar_filas_con_reporte(lectura.piezas, config)
acura = [f for f in filas if f.sku == "5050"]
check("un solo año -> una publicación", len(acura) == 1)
civic = [f for f in filas if "CIVIC" in f.titulo]
check("posición '-' se omite y la línea sale de la compatibilidad",
      len(civic) == 1 and civic[0].titulo == "SOPORTE DE MOTOR para HONDA CIVIC L4 1.8L 2006"
      and civic[0].linea == "SOPORTE DE MOTOR")
check("título completo con posición y marca",
      acura[0].titulo == "BASE DE AMORTIGUADOR DEL. DER. para ACURA CL L4 2.2L 1997")
hon = [f for f in filas if f.sku == "7708H-MX"]
titulos = [f.titulo for f in hon]
# Decisión de Mario 2026-12-07: VAZLO publica SÓLO el rango, sin bloques de años.
check("rango -> una sola publicación inicio/fin (sin bloques)",
      len(hon) == 2 and titulos[0].endswith("1998/2002") and titulos[1].endswith("2006"))
check("ningún título VAZLO trae años sueltos en bloque",
      not any(re.search(r"(?:19|20)\d{2}( (?:19|20)\d{2})+$", f.titulo) for f in filas))
check("todos los títulos <= 60", all(len(f.titulo) <= 60 for f in filas))
desc = hon[0].descripcion
check("descripción: líneas, número de parte, especificaciones, compatibilidad con H y base",
      desc.startswith("SOPORTE DE TRANSMISION / SOPORTE DE MOTOR") and "Número de parte: 7708H-MX" in desc
      and "Especificaciones:\nESPEC-1\nESPEC-2" in desc
      and "HONDA ACCORD L4 2.3L 1998-2002 DER. — AUT. / STD." in desc and desc.endswith("GARANTIA FIJA"))
check("precio vacío y stock vacío en las filas", all(f.precio is None and f.stock is None for f in filas))
check("cruce exacto SKU+título (sin metadato de compatibilidad)",
      all(not f.compatibilidad for f in filas)
      and len(cruzar_variantes(filas, {("7708H-MX", titulos[0].lower())})["existentes"]) == 1)

# --- cascada del título: sin marca, luego alias; imposible -> por corregir --
from services.generador_plantilla import _titulo_vazlo
silverado = {"armadora": "CHEVROLET", "modelo": "SILVERADO 1500", "motor": "V8 5.3L", "posicion": "DER."}
check("sin marca cuando no cabe",
      _titulo_vazlo("SOPORTE DE TRANSMISION", silverado, "2010") ==
      "SOPORTE DE TRANSMISION DER. para SILVERADO 1500 V8 5.3L 2010")
check("alias de línea como último recurso",
      _titulo_vazlo("SOPORTE DE FLECHA CARDAN", dict(silverado, posicion="CENTRAL"), "2010/2013") ==
      "Soporte Cardan CENTRAL para SILVERADO 1500 V8 5.3L 2010/2013")
largo = leer([
    ["MERCEDES BENZ", "CLASE ML320 CDI 4MATIC BLUETEC EDITION", "V6 3.0", "2007-2009", "FRONT. INF. DER.",
     "SOPORTE DE FLECHA CARDAN", "X2", None, None, None, None, None],
], otra_hoja=False)
f_largo, rep_largo = generar_filas_con_reporte(largo.piezas, config)
pendientes = [e for e in rep_largo["exclusiones"] if e["motivo"] == "Título excede 60 caracteres"]
check("título imposible va a 'Títulos por corregir'", pendientes and not f_largo
      and all(e["fila_publicacion"] for e in pendientes))
check("rango que no cabe -> UNA exclusión con el rango, sin partirlo en bloques",
      len(pendientes) == 1 and pendientes[0]["titulo_candidato"].endswith("2007/2009"))
check("modelo y años nunca se recortan en el candidato",
      all("CLASE ML320 CDI 4MATIC BLUETEC EDITION" in e["titulo_candidato"] for e in pendientes))

# --- descripción enorme se recorta por compatibilidades completas ----------
enormes = [["CHEVROLET", f"MOD {i:04d}", "V8 5.3", "2000-2001", "DEL.",
            "SOPORTE DE MOTOR", "BIG", "NOTA " * 20, None, None, None, None] for i in range(600)]
big = leer(enormes, otra_hoja=False)
f_big, _ = generar_filas_con_reporte(big.piezas, config)
d = f_big[0].descripcion
check("descripción <= límite", len(d) <= MAX_DESCRIPCION)
check("descripción avisa cuántas faltan", "compatibilidades más" in d and d.endswith("GARANTIA FIJA"))
check("descripción corta por líneas completas",
      all(l.startswith("CHEVROLET MOD ") for l in d.split("Compatibilidades:\n")[1].split("\n…")[0].split("\n")))

# --- precio y stock presentes ---------------------------------------------
con_datos = leer([
    ["FORD", "FOCUS", "L4 2", "2010-2010", "DEL.", "SOPORTE DE MOTOR", "P100", None, None, None, 100, 5],
    ["FORD", "FIESTA", "L4 1.6", "2011-2011", "DEL.", "SOPORTE DE MOTOR", "P100", None, None, None, 100, 5],
    ["FORD", "FOCUS", "L4 2", "2010-2010", "DEL.", "SOPORTE DE MOTOR", "PINC", None, None, None, 100, 3],
    ["FORD", "FIESTA", "L4 1.6", "2011-2011", "DEL.", "SOPORTE DE MOTOR", "PINC", None, None, None, 150, 3],
    ["FORD", "FOCUS", "L4 2", "2010-2010", "DEL.", "SOPORTE DE MOTOR", "SABC", None, None, None, 100, "abc"],
    ["FORD", "FOCUS", "L4 2", "2010-2010", "DEL.", "SOPORTE DE MOTOR", "PVAC", None, None, None, None, 2],
], otra_hoja=False)
por = {p["clave"]: p for p in con_datos.piezas}
check("precio K = costo sin IVA", por["P100"]["costo"] == 100)
check("precio inconsistente -> None y reportado", por["PINC"]["costo"] is None
      and any(e["clave"] == "PINC" and "inconsistente" in e["motivo"] for e in con_datos.errores))
check("precio vacío en un SKU -> se publica sin precio", por["PVAC"]["costo"] is None
      and any(e["clave"] == "PVAC" and "vacío" in e["motivo"] for e in con_datos.errores))
check("stock inválido excluye el SKU", "SABC" not in por
      and any(e["clave"] == "SABC" and "Stock" in e["motivo"] for e in con_datos.errores))
check("stock válido se conserva", por["P100"]["stock"] == 5)
f_datos, _ = generar_filas_con_reporte(con_datos.piezas, config)
p100 = next(f for f in f_datos if f.sku == "P100")
check("precio = calcular_precio(100)", p100.precio == calcular_precio(100, "SOPORTE DE MOTOR"))

# --- XLSX -----------------------------------------------------------------
check("38 columnas intactas", len(COLUMNAS) == 38 and COLUMNAS[35] == "VAZLO")
out = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False); out.close()
pvac = next(f for f in f_datos if f.sku == "PVAC")
sin_stock = acura[0]
escribir_xlsx([p100, pvac, sin_stock], config, out.name,
              titulos_por_corregir=pendientes)
wb = openpyxl.load_workbook(out.name, data_only=True); os.unlink(out.name)
ws = wb["Publicaciones"]
idx = {n: i + 1 for i, n in enumerate(COLUMNAS)}
check("SKU tal cual en la plantilla", ws.cell(4, idx["SKU"]).value == "5050")
check("Marca VAZLO", ws.cell(2, idx["Marca"]).value == "VAZLO")
check("precio < 299 -> Envío Gratis No", ws.cell(2, idx["Envio Gratis(si,no)"]).value == ("No" if p100.precio < 299 else "Si"))
check("stock en Cantidad y bodega VAZLO", ws.cell(2, idx["Cantidad"]).value == 5 and ws.cell(2, idx["VAZLO"]).value == 5)
check("precio vacío -> Precio y Envío Gratis vacíos",
      ws.cell(3, idx["Precio"]).value is None and ws.cell(3, idx["Envio Gratis(si,no)"]).value is None)
check("stock vacío -> Cantidad y VAZLO vacías, otras bodegas en 0",
      ws.cell(4, idx["Cantidad"]).value is None and ws.cell(4, idx["VAZLO"]).value is None
      and all(ws.cell(4, idx[b]).value == 0 for b in ("AG", "CAUPLAS", "KG", "KIM", "MATRIZ", "GONHER", "DIFIRSA")))
check("imágenes vacías", all(ws.cell(r, idx[f"Imagen{i}"]).value is None for r in (2, 3, 4) for i in range(1, 11)))
check("hoja 'Títulos por corregir' con las filas largas",
      "Títulos por corregir" in wb.sheetnames and wb["Títulos por corregir"].max_row == 1 + len(pendientes))

# --- encabezados faltantes ------------------------------------------------
try:
    leer([["X"] * 7], headers=["MARCA", "MODELO", "AÑOS", "LINEA", "PRODUCTO", "A", "B"], otra_hoja=False)
    check("encabezados faltantes -> ValueError", False)
except ValueError as exc:
    check("encabezados faltantes -> ValueError", "CILINDRAJE" in str(exc) and "POSICIÓN" in str(exc))

# --- candado: master VAZLO subido como otro proveedor ---------------------
ruta = libro([["FORD", "FOCUS", "L4 2", "2010-2010", "DEL.", "SOPORTE DE MOTOR", "P1"] + [None] * 5])
try:
    leer_catalogo_detallado(ruta, perfil_de("KG"))
    check("master VAZLO con proveedor KG -> mensaje claro", False)
except ValueError as exc:
    check("master VAZLO con proveedor KG -> mensaje claro", "VAZLO" in str(exc))
finally:
    os.unlink(ruta)

# --- fotos VAZLO (export de AutoAzur, 2026-12-11) -------------------------
BASE = "https://stoautoazurprod.blob.core.windows.net/mystorage/2594dd3a/"


def libro_fotos(filas, headers=("NOMBRE", "URL", "ULTIMA MODIFICACION", "CALIDAD")):
    wb_f = openpyxl.Workbook(); h = wb_f.active; h.append(list(headers))
    for f in filas:
        h.append(list(f))
    t = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False); t.close(); wb_f.save(t.name)
    return t.name


ruta_f = libro_fotos([
    ("20-039.jpg", BASE + "VAZLO/20-039.jpg", "", None),
    ("20-039 (1).jpg", BASE + "VAZLO/20-039 (1).jpg", "", None),
    ("20-039.jpg", BASE + "VAZLO/20-039-otra.jpg", "", None),       # misma posición: gana la 1a
    ("1157.png", BASE + "ESAEVERCATÁLOGO/1157.png", "", None),        # otra carpeta
    ("5050.png", BASE + "MICHELLE/5050.png", "", None),              # otra carpeta, SKU real
    ("5050.jpg", "https://evil.example.com/x/VAZLO/5050.jpg", "", None),  # otro host
    ("99-999.jpg", BASE + "VAZLO/99-999.jpg", "", None),             # sin SKU en master
    (".ignore(this).txt", BASE + "VAZLO/.ignore(this).txt", "", None),
    ("5050.jpg", BASE + "VAZLO/5050.jpg", "", None),
])
try:
    gal, res = leer_imagenes_vazlo(ruta_f, ["20-039", "20", 5050, "7708H-MX"])
finally:
    os.unlink(ruta_f)
check("fotos: SKU con guion no se parte ('20-039' no es SKU 20 foto 39)",
      gal["20-039"][:2] == [BASE + "VAZLO/20-039.jpg", BASE + "VAZLO/20-039 (1).jpg"] and "20" not in gal)
check("fotos: sólo carpeta VAZLO y host exacto (ESAEVER/MICHELLE/otro host fuera)",
      res["urls_otra_carpeta"] == 4 and "1157" not in gal)
check("fotos: SKU numérico del master (int 5050) cruza con 5050.jpg de VAZLO",
      gal["5050"][0] == BASE + "VAZLO/5050.jpg")
check("fotos: primera fila gana la posición y SKU inexistente se omite",
      res["urls_sin_match"] == 1 and res["urls_validas"] == 3 and res["urls_omitidas"] == 6
      and res["skus_con_fotos"] == 2 and res["sku_master_sin_foto"] == 2)

ruta_f = libro_fotos([("a.jpg", "x")], headers=("ARCHIVO", "LIGA"))
try:
    leer_imagenes_vazlo(ruta_f, ["5050"])
    check("fotos: sin NOMBRE/URL -> ValueError", False)
except ValueError as exc:
    check("fotos: sin NOMBRE/URL -> ValueError", "NOMBRE" in str(exc))
finally:
    os.unlink(ruta_f)

perfil_v = perfil_de("VAZLO")
check("perfil VAZLO autoriza sólo el host exacto de AutoAzur",
      _es_url_permitida(BASE + "VAZLO/5050.jpg", perfil_v.dominios_imagenes)
      and not _es_url_permitida("https://otro.blob.core.windows.net/VAZLO/5050.jpg", perfil_v.dominios_imagenes))

con_foto = [f for f in f_datos if f.sku == "P100"]
asignar_imagenes_vazlo(con_foto, {"P100": [BASE + "VAZLO/P100.jpg"] + [""] * 9})
check("todas las publicaciones del SKU reciben la misma galería",
      con_foto and all(f.imagenes[0] == BASE + "VAZLO/P100.jpg" for f in con_foto))
out = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False); out.close()
escribir_xlsx(con_foto[:1], config, out.name)
ws_f = openpyxl.load_workbook(out.name)["Publicaciones"]; os.unlink(out.name)
check("Imagen1 escrita en la plantilla", ws_f.cell(2, idx["Imagen1"]).value == BASE + "VAZLO/P100.jpg")


class _F:
    def __init__(self, u): self.imagenes = [u]


f800 = [_F(BASE + "VAZLO/a.jpg")]
conteo = filtrar_imagenes(f800, perfil_v.dominios_imagenes,
                          comprobar_url=lambda u: RESOLUCION_INSUFICIENTE)
check("mínimo configurable: 800x800 se elimina con el mínimo vigente", conteo["resolucion_insuficiente"] == 1
      and f800[0].imagenes == [""])

print(f"\n{OK}/{OK} OK")
