"""
Regresión de Publicaciones masivas → Amazon (docs/amazon-publicaciones-masivas.md).

Fija:
- la plantilla se valida y se llena por CLAVE de la fila 5 (aunque cambie el orden);
- se conservan la fila `settings=`, hojas ocultas, nombres definidos y validaciones;
- 🔴 UNA FICHA POR SKU, sin SKU repetidos;
- título ≤ 75, 🔴 marca SIEMPRE primero, "Compatible para", motor sin letras; sin
  recortar modelo/motor/años; si no cabe -> hoja "Por corregir";
- motores de años distintos no se juntan; ningún vehículo se pierde en silencio:
  viñetas + descripción + hoja "Revisar compatibilidades";
- cada modelo del título con SUS años (no se prometen años de más);
- nada en MAYÚSCULAS sostenidas, sin caracteres prohibidos;
- viñetas ≤ 250 sólo con compatibilidades, descripción ≤ 2,000, palabras clave ≤ 250 bytes sin palabras del título;
- GTIN sólo con dígito verificador válido; si no "Exento de GTIN";
- precio None -> celda vacía, comisión dividida; stock None -> vacío;
- endpoint: sin `marketplace` es ML (igual que antes), valor desconocido -> 400,
  sin plantilla -> 400, Kits VAZLO + Amazon -> 400, ambos endpoints `def`.

    /usr/bin/python3 scripts/test_publicaciones_amazon.py
"""
import inspect
import io
import os
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="pub_amz_"))
os.environ["DATABASE_PATH"] = str(_TMP / "test.db")
os.environ["UPLOADS_DIR"] = str(_TMP / "uploads")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openpyxl  # noqa: E402
from openpyxl.workbook.defined_name import DefinedName  # noqa: E402
from openpyxl.worksheet.datavalidation import DataValidation  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from database import get_db, init_database  # noqa: E402
from models import UserInfo  # noqa: E402
from routers import publicaciones as rp  # noqa: E402
from routers.auth import require_admin  # noqa: E402
from services import generador_amazon as ga  # noqa: E402
from services.parser_catalogo import ResultadoCatalogo  # noqa: E402
from services.plantilla_amazon import (FILA_DATOS, HOJA_POR_CORREGIR, HOJA_REVISAR, clave_base, escribir_amazon,  # noqa: E402
                                       leer_plantilla)
from services.precio_publicacion import ParametrosPrecio, calcular_precio  # noqa: E402

_ok = _fail = 0


def check(nombre, cond, extra=""):
    global _ok, _fail
    if cond:
        _ok += 1
        print(f"  ✓ {nombre}")
    else:
        _fail += 1
        print(f"  ✗ {nombre}  {extra}")


MK = "[marketplace_id=A1AM78C64UM0Y8]"
ES = "[language_tag=es_MX]"
CLAVES = [
    "contribution_sku#1.value", "product_type#1.value", "::record_action",
    f"item_name{MK}{ES}#1.value", f"brand{MK}{ES}#1.value",
    "amzn1.volt.ca.product_id_type", "amzn1.volt.ca.product_id_value",
    f"recommended_browse_nodes{MK}#1.value", f"model_number{MK}#1.value",
    f"manufacturer{MK}{ES}#1.value", f"main_product_image_locator{MK}#1.media_location",
    f"other_product_image_locator_1{MK}#1.media_location",
    f"product_description{MK}{ES}#1.value",
    *[f"bullet_point{MK}{ES}#{i}.value" for i in range(1, 6)],
    f"generic_keyword{MK}{ES}#1.value", f"number_of_items{MK}#1.value", f"part_number{MK}#1.value",
    *[f"oem_equivalent_part_number{MK}#{i}.value" for i in range(1, 6)],
    f"auto_part_position{MK}#1.value", f"auto_part_position{MK}#2.value",
    *[f"compatibility_options{MK}{ES}#{i}.value" for i in range(1, 4)],
    f"is_assembly_required{MK}#1.value", f"automotive_fit_type{MK}#1.value",
    f"skip_offer{MK}#1.value", f"condition_type{MK}#1.value",
    "fulfillment_availability#1.fulfillment_channel_code", "fulfillment_availability#1.quantity",
    "fulfillment_availability#1.lead_time_to_ship_max_days",
    f"purchasable_offer{MK}[audience=ALL]#1.our_price#1.schedule#1.value_with_tax",
    f"merchant_shipping_group{MK}#1.value", f"country_of_origin{MK}#1.value",
    f"warranty_description{MK}{ES}#1.value", f"supplier_declared_dg_hz_regulation{MK}#1.value",
    f"contains_liquid_contents{MK}#1.value",
]
NODO = "Automotriz y Motocicletas > Partes y Refacciones > Bombas de Agua (14328000011)"


def crear_plantilla(ruta, invertir=False):
    """Plantilla mínima con la estructura real (filas 1–8, hojas, nombres, validaciones)."""
    claves = list(reversed(CLAVES)) if invertir else CLAVES
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Plantilla"
    ws.cell(1, 1, "settings=feedType=256&contributorId=TEST")
    ws.cell(3, 1, "Identidad de listing")
    for i, clave in enumerate(claves, 1):
        ws.cell(4, i, clave.split("[")[0].split("#")[0])
        ws.cell(5, i, clave)
        ws.cell(6, i, "EJEMPLO")
        ws.cell(8, i, "PRECARGADO")
    ws.cell(7, 1, "✅ Completamos previamente… No elimines esta fila.")
    for fila in (1, 2, 3, 5):
        ws.row_dimensions[fila].hidden = True
    dv = DataValidation(type="list", formula1='"Sí,No"')
    ws.add_data_validation(dv)
    dv.add("A8:A100")
    vv = wb.create_sheet("Valores válidos")
    vv.append(["Tipo de producto - [  ]", "AUTO_PART"])
    vv.append(["Marca - [ AUTO_PART ]", "ACDelco", "RELUVSA"])
    vv.append(["Nodos recomendados de búsqueda - [ AUTO_PART ]", NODO])
    vv.append(["Posición de la pieza del vehículo - [ AUTO_PART ]", "Parte delantera",
               "Parte delantera izquierda", "Parte delantera derecha", "Parte trasera", "Izquierda",
               "Derecha", "Superior"])
    oculta = wb.create_sheet("Dropdown Lists")
    oculta.sheet_state = "hidden"
    oculta["A1"] = "Sí"
    wb.defined_names["product_type1.value"] = DefinedName("product_type1.value", attr_text="'Dropdown Lists'!$A$1")
    wb.save(ruta)


def compat(armadora, modelo, motor, inicio, fin, **extra):
    return {"armadora": armadora, "modelo": modelo, "motor": motor, "inicio": inicio, "fin": fin, **extra}


PIEZAS = [
    {"clave": "KGP-1449", "formato": "master_kg", "producto": "Bomba de Agua", "linea": "Bomba de Agua",
     "costo": 346.84, "stock": 12, "oems": ["12345", "67890"], "especificaciones": ["Material: aluminio"],
     "caracteristicas": [], "imagenes": ["https://kgmedia.mx/a.jpg", "", "", "", ""],
     "compatibilidades": [compat("Chevrolet", "Avalanche", "V8 5.3L", 2007, 2012),
                          compat("Chevrolet", "Silverado", "V8 5.3L", 2007, 2010),
                          compat("GMC", "Sierra", "V8 5.3L", 2008, 2012)]},
    # Repetida a propósito: debe salir UNA sola ficha.
    {"clave": "kgp-1449", "formato": "master_kg", "producto": "Bomba de Agua", "linea": "Bomba de Agua",
     "costo": 346.84, "stock": 12, "compatibilidades": [compat("Ford", "Focus", "2.0L", 2005, 2007)]},
    {"clave": "VZ-100", "formato": "master_vazlo", "producto": "BUJE DE PUENTE",
     "linea": "BUJE DE PUENTE", "costo": None, "stock": None,
     "especificaciones": ["CON BALERO INCLUIDO"],
     "compatibilidades": [compat("HONDA", "ACCORD", "2.4L", 2003, 2007, posicion="DEL. IZQ"),
                          compat("HONDA", "CIVIC", "1.8L", 2012, 2015, posicion="DEL. IZQ")]},
    {"clave": "KIM-1", "formato": "master_kims", "producto": "Manguera de Radiador", "linea": "Manguera",
     "marca": "KOREASTAR", "costo_usd": 10.0, "stock": 5, "codigo_barras": "7503059684342",
     "oems": ["96455319"], "compatibilidades": [compat("Chevrolet", "Matiz", "1.0L", 2004, 2009)]},
    {"clave": "KIM-2", "formato": "master_kims", "producto": "Filtro", "linea": "Filtro",
     "marca": "Z-Pro", "costo_usd": 5.0, "stock": 1, "codigo_barras": "7503059684343",
     "compatibilidades": [compat("Nissan", "Tsuru", "1.6L", 1992, 2017)]},
    {"clave": "LARGO-1", "formato": "master_kg",
     "producto": "Manguera de Salida de Calefaccion Cuerpo de Aceleracion Superior",
     "linea": "Manguera", "costo": 100, "stock": 1,
     "compatibilidades": [compat("Chevrolet", "Tornado Van Pickup Edicion Especial", "1.5L", 2020, 2023)]},
    {"clave": "UNI-1", "formato": "master_cauplas", "producto": "Manguera Universal", "linea": "Manguera",
     "costo": 50, "stock": 3, "compatibilidades": [compat("", "", "", None, None, universal=True)]},
]
for i in range(60):   # una pieza con MUCHAS compatibilidades: descripción y viñeta se cortan
    PIEZAS[0]["compatibilidades"].append(compat("Chevrolet", f"Modelo{i}", "4.8L", 1999, 2006))

print("\n== Texto y GTIN ==")
check("tipo título respeta códigos y conectores",
      ga.tipo_titulo("BOMBA DE AGUA PARA CHEVROLET 5.3L V8") == "Bomba de Agua para Chevrolet 5.3L V8",
      ga.tipo_titulo("BOMBA DE AGUA PARA CHEVROLET 5.3L V8"))
check("vehículo conserva siglas cortas (CR-V)", ga.tipo_titulo("HONDA CR-V", vehiculo=True) == "Honda CR-V")
check("MixedCase se respeta", ga.tipo_titulo("KeepOnGreen") == "KeepOnGreen")
check("caracteres prohibidos se quitan", ga._limpiar("Bomba! $de? {agua}_") == "Bomba de agua")
check("EAN válido", ga.gtin("7503059684342") == ("EAN", "7503059684342"))
check("EAN desde float de Excel", ga.gtin(7503059684342.0) == ("EAN", "7503059684342"))
check("UPC válido", ga.gtin("744926014498") == ("UPC", "744926014498"))
check("dígito verificador malo -> exento", ga.gtin("7503059684343")[0] == ga.EXENTO_GTIN)
check("vacío -> exento", ga.gtin(None) == (ga.EXENTO_GTIN, ""))

print("\n== Fichas ==")
cfg = ga.ConfiguracionAmazon("KG", marca="KeepOnGreen", nodo=NODO, descripcion_base="Factura disponible.",
                             posiciones_validas=("Parte delantera", "Parte delantera izquierda", "Superior"))
pub, pc, exc = ga.generar_fichas_amazon(PIEZAS, cfg)
skus = [f.sku.upper() for f in pub + pc]
check("una ficha por SKU (la repetida no duplica)", len(skus) == len(set(skus)) and skus.count("KGP-1449") == 1)
por_sku = {f.sku: f for f in pub + pc}
kg = por_sku["KGP-1449"]
check("título ≤ 75", all(len(f.titulo) <= 75 for f in pub), [f.titulo for f in pub if len(f.titulo) > 75])
check("título largo va a Por corregir", "LARGO-1" in {f.sku for f in pc} and len(por_sku["LARGO-1"].titulo) > 75)
check("el candidato por corregir conserva el modelo completo",
      "Tornado Van Pickup Edicion Especial" in por_sku["LARGO-1"].titulo, por_sku["LARGO-1"].titulo)
check("título KG con armadora principal", kg.titulo.startswith("KeepOnGreen Bomba de Agua Compatible para Chevrolet "),
      kg.titulo)
vz = por_sku["VZ-100"]
check("marca siempre es la primera palabra", all(f.titulo.startswith(f.marca + " ") for f in pub + pc),
      [f.titulo for f in pub + pc])
check("motor sin letras en el título", kg.titulo.endswith("Avalanche 5.3 2007-2012"), kg.titulo)


def titulo(producto, compats, marca="VAZLO"):
    return ga.titulo_amazon(producto, marca, [ga._compat({}, c) for c in compats])[0]


t = titulo("Buje", [compat("HONDA", "ACCORD", "2.4L", 2003, 2007), compat("HONDA", "CIVIC", "1.8L", 2012, 2015)])
check("varios modelos: cada uno con SU motor y SUS años",
      t == "VAZLO Buje Compatible para Honda Accord 2.4 2003-2007 Civic 1.8 2012-2015", t)
t = titulo("Buje", [compat("HONDA", "ACCORD", "2.2L", 1990, 1997), compat("HONDA", "ACCORD", "2.3L", 1998, 2002)])
check("motores de años distintos no se juntan",
      t == "VAZLO Buje Compatible para Honda Accord 2.2 1990-1997 2.3 1998-2002", t)
t = titulo("Buje", [compat("HONDA", "ACCORD", "2.3L", 1998, 2002), compat("HONDA", "ACCORD", "3.0L", 1998, 2002)])
check("motores con los mismos años sí se juntan", t == "VAZLO Buje Compatible para Honda Accord 2.3 3.0 1998-2002", t)
t = titulo("Soporte", [compat("Kenworth", "T800", "12.7L", 1995, 2005)])
check("cilindrada de dos dígitos completa", t == "VAZLO Soporte Compatible para Kenworth T800 12.7 1995-2005", t)
t = titulo("Soporte", [compat("Ford", "F-100", "V8", 1960, 1967)])
check("motor sin cilindrada se omite en el título", t == "VAZLO Soporte Compatible para Ford F-100 1960-1967", t)
t = titulo("Manguera de Salida de Radiador Superior", [compat("Chevrolet", "Silverado 1500", "5.3L", 2007, 2012)])
check("si no cabe se quita la armadora, nunca la marca", t is None or t.startswith("VAZLO "), t)
check("sin MAYÚSCULAS sostenidas (VAZLO)", "BUJE" not in vz.titulo and "PUENTE" not in vz.descripcion,
      vz.titulo)
check("especificación en mayúsculas se corrige", "Con Balero Incluido" in vz.descripcion,
      vz.descripcion)
check("posición mapeada a valor válido", vz.posiciones == ["Parte delantera izquierda"], vz.posiciones)
check("1 a 5 viñetas ≤ 250", all(1 <= len(f.vinetas) <= 5 and all(0 < len(v) <= 250 for v in f.vinetas) for f in pub))
check("viñetas sólo con compatibilidades, una por vehículo si son ≤ 5",
      vz.vinetas == ["Compatible para Honda Accord 2.4L 2003-2007", "Compatible para Honda Civic 1.8L 2012-2015"],
      vz.vinetas)
check("todo lo demás va en la descripción", all(x in kg.descripcion for x in (
    "Número de parte: KGP-1449", "Números OEM: 12345, 67890", "Material: aluminio", "Garantía de 2 meses",
    "Verifica año, modelo y motor")), kg.descripcion)
check("sin sobrantes no hay revisión", vz.revision == [] and "También compatible" not in vz.descripcion)
donde = {}
for vehiculo, lugar in kg.revision:
    donde.setdefault(lugar, []).append(vehiculo)
check("ningún vehículo se pierde: todos en viñetas, descripción o «No cupo»",
      len(kg.revision) == 63 and all(any(v in x for x in kg.vinetas) for v in donde["Viñetas"])
      and all(v in kg.descripcion for v in donde.get("Descripción", [])), {k: len(v) for k, v in donde.items()})
check("descripción ≤ 2,000 con descripción base", all(len(f.descripcion) <= 2000 for f in pub)
      and kg.descripcion.endswith("Factura disponible."))
check("descripción corta compatibilidades con '… y N más'", ("No cupo" in donde) == ("… y " in kg.descripcion))
enorme = ga.ficha_amazon({**PIEZAS[0], "compatibilidades": [
    compat("Chevrolet", f"Modelo{i}", "4.8L", 1999, 2006) for i in range(200)]}, cfg)
check("con demasiados vehículos: descripción ≤ 2,000, «… y N más» y el resto en «No cupo»",
      len(enorme.descripcion) <= 2000 and len(enorme.revision) == 200
      and f"… y {sum(d == 'No cupo' for _v, d in enorme.revision)} más" in enorme.descripcion)
check("el aviso no se repite si la descripción base ya lo trae", ga.ficha_amazon(
    PIEZAS[2], ga.ConfiguracionAmazon("KG", marca="X", descripcion_base="Verifica año y motor.")
    ).descripcion.casefold().count("verifica año") == 1)
check("keywords ≤ 250 bytes", all(len(f.keywords.encode("utf-8")) <= 250 for f in pub))
check("keywords sin palabras del título",
      not ({w.casefold() for w in kg.keywords.split()} & {w.casefold() for w in kg.titulo.split()}), kg.keywords)
check("OEM en su campo", kg.oems == ["12345", "67890"])
check("opciones de compatibilidad: 3 sin motor", len(kg.compat_opciones) == 3
      and kg.compat_opciones[0] == "Chevrolet Avalanche 2007-2012", kg.compat_opciones)
check("universal -> ajuste universal", por_sku["UNI-1"].universal and "Universal" in por_sku["UNI-1"].titulo,
      por_sku["UNI-1"].titulo)
kim = por_sku["KIM-1"]
check("KIMS: marca por SKU y EAN", kim.marca == "Koreastar" and kim.gtin_tipo == "EAN", (kim.marca, kim.gtin_tipo))
check("KIMS: GTIN inválido -> exento", por_sku["KIM-2"].gtin_tipo == ga.EXENTO_GTIN)
esperado = calcular_precio(10.0 * 18.50, "Manguera", ParametrosPrecio(comision_ml=0.15))
check("KIMS: USD × tipo de cambio y comisión 15 % dividida", kim.precio == esperado, (kim.precio, esperado))
check("comisión se divide (no se suma)", kg.precio == round(346.84 * 1.16 * 1.5 / 0.85, 2), kg.precio)
check("sin costo -> precio None", vz.precio is None and vz.stock is None)

print("\n== Plantilla ==")
ruta_pl = _TMP / "plantilla.xlsx"
crear_plantilla(ruta_pl)
check("plantilla válida", leer_plantilla(ruta_pl).nodos == [NODO])
malo = _TMP / "malo.xlsx"
openpyxl.Workbook().save(malo)
try:
    leer_plantilla(malo)
    check("archivo ajeno se rechaza", False)
except ValueError:
    check("archivo ajeno se rechaza", True)
check("clave base quita marketplace e idioma",
      clave_base(f"item_name{MK}{ES}#1.value") == "item_name#1.value")

for invertir in (False, True):
    ruta = _TMP / f"pl_{invertir}.xlsx"
    crear_plantilla(ruta, invertir=invertir)
    destino = _TMP / f"out_{invertir}.xlsx"
    escribir_amazon([ga.fila_plantilla(f, cfg) for f in pub], ruta, destino,
                    [ga.fila_plantilla(f, cfg) for f in pc],
                    [(f.sku, f.titulo, v, d) for f in pub + pc for v, d in f.revision])
    wb = openpyxl.load_workbook(destino)
    ws = wb["Plantilla"]
    col = {clave_base(ws.cell(5, c).value): c for c in range(1, ws.max_column + 1)}
    etiqueta = "columnas invertidas" if invertir else "orden original"
    check(f"[{etiqueta}] settings y filas 1–7 intactas",
          ws["A1"].value.startswith("settings=") and ws.cell(6, 1).value == "EJEMPLO"
          and ws.row_dimensions[5].hidden)
    filas = list(range(FILA_DATOS, FILA_DATOS + len(pub)))
    escritos = [ws.cell(r, col["contribution_sku#1.value"]).value for r in filas]
    check(f"[{etiqueta}] SKU por clave desde la fila 8", escritos == [f.sku for f in pub], escritos)
    check(f"[{etiqueta}] sin restos de la fila precargada",
          all(ws.cell(r, c).value != "PRECARGADO" for r in filas for c in col.values()))
    r_kg = FILA_DATOS + [f.sku for f in pub].index("KGP-1449")
    r_vz = FILA_DATOS + [f.sku for f in pub].index("VZ-100")
    check(f"[{etiqueta}] título y marca", ws.cell(r_kg, col["item_name#1.value"]).value == kg.titulo
          and ws.cell(r_kg, col["brand#1.value"]).value == "KeepOnGreen")
    check(f"[{etiqueta}] precio con comisión", ws.cell(
        r_kg, col["purchasable_offer[audience=ALL]#1.our_price#1.schedule#1.value_with_tax"]).value == kg.precio)
    check(f"[{etiqueta}] precio None y stock None -> celdas vacías",
          ws.cell(r_vz, col["purchasable_offer[audience=ALL]#1.our_price#1.schedule#1.value_with_tax"]).value is None
          and ws.cell(r_vz, col["fulfillment_availability#1.quantity"]).value is None)
    check(f"[{etiqueta}] constantes", ws.cell(r_kg, col["country_of_origin#1.value"]).value == "México"
          and ws.cell(r_kg, col["product_type#1.value"]).value == "AUTO_PART"
          and ws.cell(r_kg, col["fulfillment_availability#1.lead_time_to_ship_max_days"]).value == 3)
    check(f"[{etiqueta}] GTIN exento", ws.cell(r_kg, col["amzn1.volt.ca.product_id_type"]).value == ga.EXENTO_GTIN)
    check(f"[{etiqueta}] imagen principal y nodo",
          ws.cell(r_kg, col["main_product_image_locator#1.media_location"]).value == "https://kgmedia.mx/a.jpg"
          and ws.cell(r_kg, col["recommended_browse_nodes#1.value"]).value == NODO)
    check(f"[{etiqueta}] hoja Por corregir con la ficha larga",
          HOJA_POR_CORREGIR in wb.sheetnames and any(
              c.value == "LARGO-1" for fila in wb[HOJA_POR_CORREGIR].iter_rows() for c in fila))
    check(f"[{etiqueta}] hoja oculta, nombre definido y validación conservados",
          wb["Dropdown Lists"].sheet_state == "hidden" and "product_type1.value" in wb.defined_names
          and len(ws.data_validations.dataValidation) == 1)
    hr = wb[HOJA_REVISAR]
    check(f"[{etiqueta}] hoja Revisar compatibilidades con un renglón por vehículo",
          hr.max_row == 2 + 63 and hr["A3"].value == "KGP-1449" and hr.auto_filter.ref == "A2:D65", hr.max_row)
    check(f"[{etiqueta}] viñetas que no se usan quedan vacías",
          ws.cell(r_vz, col["bullet_point#1.value"]).value == vz.vinetas[0]
          and all(ws.cell(r_vz, c).value is None for k, c in col.items()
                  if k.startswith("bullet_point#") and k[13] in "345"))
    check(f"[{etiqueta}] la hoja activa es Plantilla", wb.active.title == "Plantilla")

real = Path(__file__).resolve().parents[2] / "archivos/publicaciones-masivas/plantilla-amazon.xlsx"
if real.exists():
    destino = _TMP / "real.xlsx"
    escribir_amazon([ga.fila_plantilla(f, cfg) for f in pub], real, destino, [])
    a, b = openpyxl.load_workbook(real), openpyxl.load_workbook(destino)
    check("[plantilla real] nombres definidos y validaciones conservados",
          len(a.defined_names) == len(b.defined_names) and
          len(a["Plantilla"].data_validations.dataValidation) == len(b["Plantilla"].data_validations.dataValidation))
    check("[plantilla real] fila settings idéntica", a["Plantilla"]["A1"].value == b["Plantilla"]["A1"].value)
else:
    print("  (plantilla real no disponible: se omite)")

print("\n== Endpoint ==")
init_database()
USER = UserInfo(user_id=1, email="gaby@reluvsa.com", rol="admin")
app = FastAPI()
app.include_router(rp.router)
app.dependency_overrides[require_admin] = lambda: USER
client = TestClient(app)
original = rp.leer_catalogo_detallado
rp.leer_catalogo_detallado = lambda ruta, perfil: ResultadoCatalogo(
    [p for p in PIEZAS if p["formato"] == "master_kg"], "master_kg", 10, 5)
catalogo = ("cat.xlsx", b"x", "application/octet-stream")
plantilla = lambda: ("plantilla.xlsx", ruta_pl.read_bytes(), "application/octet-stream")  # noqa: E731

r = client.post("/api/publicaciones/analizar", data={"codigo_bodega": "KG", "marketplace": "amazon"},
                files={"catalogo": catalogo, "plantilla_amazon": plantilla()})
datos = r.json() if r.status_code == 200 else {}
check("analizar Amazon responde fichas y nodos", r.status_code == 200 and datos.get("fichas_estimadas") == 1
      and datos.get("por_corregir") == 1 and datos.get("nodos") == [NODO], (r.status_code, r.text[:200]))
check("analizar avisa marcas no registradas", datos.get("marcas_no_registradas") == ["KeepOnGreen"])
r = client.post("/api/publicaciones/analizar", data={"codigo_bodega": "KG", "marketplace": "amazon"},
                files={"catalogo": catalogo})
check("Amazon sin plantilla -> 400", r.status_code == 400 and "plantilla" in r.json()["detail"].lower())
r = client.post("/api/publicaciones/analizar", data={"codigo_bodega": "KG", "marketplace": "walmart"},
                files={"catalogo": catalogo})
check("destino desconocido -> 400", r.status_code == 400)
r = client.post("/api/publicaciones/analizar", data={"codigo_bodega": "VAZLO", "marketplace": "amazon",
                                                     "tipo_vazlo": "kits"},
                files={"catalogo": catalogo, "plantilla_amazon": plantilla()})
check("Kits VAZLO + Amazon -> 400", r.status_code == 400 and "Kits VAZLO" in r.json()["detail"])
r = client.post("/api/publicaciones/analizar", data={"codigo_bodega": "KG"}, files={"catalogo": catalogo})
check("sin marketplace sigue siendo Mercado Libre", r.status_code == 200 and "fichas_estimadas" not in r.json()
      and "variantes_estimadas" in r.json(), r.text[:200])
r = client.post("/api/publicaciones/generar", data={
    "codigo_bodega": "KG", "marketplace": "amazon", "nodo_amazon": NODO, "tiempo_tramitacion": "4",
    "comision_ml": "0.15", "descripcion_base": "Factura disponible."},
    files={"catalogo": catalogo, "plantilla_amazon": plantilla()})
check("generar Amazon entrega xlsx", r.status_code == 200 and r.headers.get("x-amazon-fichas") == "1"
      and "amazon_kg_1.xlsx" in r.headers.get("content-disposition", ""), (r.status_code, r.text[:200]))
if r.status_code == 200:
    ws = openpyxl.load_workbook(io.BytesIO(r.content))["Plantilla"]
    col = {clave_base(ws.cell(5, c).value): c for c in range(1, ws.max_column + 1)}
    check("generar: tiempo de tramitación de la pantalla",
          ws.cell(FILA_DATOS, col["fulfillment_availability#1.lead_time_to_ship_max_days"]).value == 4)
r = client.post("/api/publicaciones/generar", data={
    "codigo_bodega": "KG", "marketplace": "amazon", "nodo_amazon": "Nodo inventado"},
    files={"catalogo": catalogo, "plantilla_amazon": plantilla()})
check("nodo fuera de la plantilla -> 400", r.status_code == 400)
r = client.post("/api/publicaciones/generar", data={
    "codigo_bodega": "KG", "marketplace": "amazon", "descripcion_base": "x" * 2100},
    files={"catalogo": catalogo, "plantilla_amazon": plantilla()})
check("descripción base > 2,000 -> 400 claro", r.status_code == 400 and "2000" in r.json()["detail"])
reportes = client.get("/api/publicaciones/reportes").json()
lista = reportes.get("reportes", reportes) if isinstance(reportes, dict) else reportes
check("historial marca el reporte como Amazon", any(x.get("marketplace") == "amazon" for x in lista), lista)
with get_db() as conn:
    cols = {c["name"] for c in conn.execute("PRAGMA table_info(reportes_publicaciones)")}
check("columna marketplace existe", "marketplace" in cols)
check("analizar y generar siguen siendo def (no async)",
      not inspect.iscoroutinefunction(rp.analizar) and not inspect.iscoroutinefunction(rp.generar))
rp.leer_catalogo_detallado = original

print(f"\n{'='*54}")
print(f"  {_ok} pasaron · {_fail} fallaron")
print(f"{'='*54}\n")
sys.exit(1 if _fail else 0)
