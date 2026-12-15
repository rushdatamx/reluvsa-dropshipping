"""Regresión del master SPR (Partech / Rodatech / Shark) de Publicaciones Masivas.

Contrato: docs/master-spr-publicaciones-masivas.md. El master trae 4 pestañas
unidas por PRODUCTO: APLICACIONES (publicaciones), PROPIEDADES (especificaciones
+ costo + stock), OEMS y CONVERSIONES (sólo descripción). Marca = EMPRESA por SKU.
"""
import os
import sys
import tempfile

import openpyxl

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

from services.generador_plantilla import (BODEGAS, COLUMNAS, MAX_DESCRIPCION, ConfiguracionProveedor,
                                          _titulo_spr, _variantes_spr, escribir_xlsx, generar_filas_con_reporte)
from services.parser_catalogo import (_anios_spr, _costo_spr, _motor_spr, cruzar_variantes,
                                      leer_catalogo_detallado, normalizar_titulo)
from services.perfiles_catalogo import perfil_de, proveedores_soportados
from services.precio_publicacion import calcular_precio

OK = FALLOS = 0


def check(nombre, cond, detalle=""):
    global OK, FALLOS
    if cond:
        OK += 1
        print("  ✓", nombre)
    else:
        FALLOS += 1
        print("  ✗", nombre, detalle)


APL_H = ["EMPRESA", "LÍNEA", "PRODUCTO", "DESTACADO", "MARCA", "MODELO", "AÑOS", "BODYSTYLE", "MOTOR",
         "MECANISMO VALVULAR", "COMBUSTIBLE", "TRACCIÓN", "TRANSMISIÓN", "ASPIRADO", "VELOCIDADES",
         "VÁLVULAS", "CÓD. MOTOR", "DESC. CORTA (SHORTTYPE)", "SIST. COMBUSTIBLE", "OPCIONES",
         "RIN FRONTAL", "RIN TRASERO", "PLATAFORMA AUTO", "POSICIÓN", "NOTAS"]


def apl(empresa, linea, sku, marca, modelo, anios, motor="-", posicion="-", notas="-",
        combustible="-", transmision="-"):
    fila = ["-"] * len(APL_H)
    fila[0:7] = [empresa, linea, sku, "Sí", marca, modelo, anios]
    fila[8], fila[10], fila[12], fila[23], fila[24] = motor, combustible, transmision, posicion, notas
    return fila


def libro(ruta, hojas=("PROPIEDADES", "OEMS", "CONVERSIONES", "APLICACIONES"), nombres=None,
          aplicaciones_extra=()):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    contenido = {
        "PROPIEDADES": [["EMPRESA", "LÍNEA", "PRODUCTO", "NOMBRE", "VALOR", "Precio", "Existencias"],
            ["Partech", "Bomba de Clutch", "CM-968", "Diámetro del cilindro", "18.2", 488.98, 11],
            ["Partech", "Bomba de Clutch", "CM-968", "Cantidad de puertos", "1", 488.98, 11],
            ["Rodatech", "Maza de Rueda", "RT-1", "Cantidad de birlos", "5", "$1,051.13", 4],
            ["Shark", "Bomba de Agua", "BA-1", "Material", "Aluminio", "#N/A", "#N/A"],
            ["Shark", "Bomba de Agua", "BA-1", "Contenido", "Empaque", "#N/A", "#N/A"],
            ["Partech", "Zapatas para Freno de Tambor", "PTS-1", "Anchura", "-", "#N/A", 3],
            ["Partech", "Partech", "0249-X", "Descripción", "Repuesto", 34.9, 2]],
        "OEMS": [["EMPRESA", "LÍNEA", "PRODUCTO", "ENSAMBLADORA", "CÓDIGO"],
            ["Partech", "Bomba de Clutch", "CM-968", "GM", "15049053"],
            ["Partech", "Bomba de Clutch", "CM-968", "GM", "15727261"],
            ["Partech", "Bomba de Clutch", "CM-968", "CHEVROLET", "12577230"]],
        "CONVERSIONES": [["EMPRESA", "LÍNEA", "PRODUCTO", "MARCA", "CÓDIGO"],
            ["Partech", "Bomba de Clutch", "CM-968", "LUK", "LMC349"],
            ["Partech", "Bomba de Clutch", "CM-968", "VALEO", "5493380"]],
        "APLICACIONES": [APL_H,
            apl("Partech", "Bomba de Clutch", "CM-968", "CHEVROLET", "C2500", "1999-2000", "V8 6.5L",
                notas="18.12MM", combustible="DIESEL", transmision="ESTÁNDAR"),
            # Duplicado exacto con otra nota: una publicación, notas juntas.
            apl("Partech", "Bomba de Clutch", "CM-968", "CHEVROLET", "C2500", "1999-2000", "V8 6.5L",
                notas="CILINDRO 1\""),
            # Varios tramos + motor con CC + año suelto.
            apl("Partech", "Bomba de Clutch", "CM-968", "CHEVROLET", "C1500", "2000-2003, 2007-2008",
                "L3 1.6L (1618CC)"),
            apl("Partech", "Bomba de Clutch", "CM-968", "CADILLAC", "ESCALADE", "2007"),
            apl("Rodatech", "Maza de Rueda", "RT-1", "FORD", "FUSION", "2017-2021", "L4 2.0L", posicion="DEL"),
            apl("Rodatech", "Maza de Rueda", "RT-1", "FORD", "FUSION", "2017-2021", "L4 2.5L", posicion="DÁMPER"),
            apl("Shark", "Bomba de Agua", "BA-1", "DODGE", "NEON", "2000-2005", "L4 2.0L"),
            apl("Partech", "Zapatas para Freno de Tambor", "PTS-1", "CHEVROLET",
                "SILVERADO 1500 CLASSIC", "1999-2007", "V6 4.3L / V8 4.8L", posicion="TRAS"),
            apl("Partech", "Partech", "0249-X", "MAZDA", "B2000", "1974-1986", "L4 2.0L"),
            apl("Partech", "Bomba de Clutch", "SIN-PROP", "NISSAN", "TSURU", "1992-2017", "L4 1.6L"),
            apl("Partech", "Bomba de Clutch", "CM-968", "FORD", "RANGER", "2005-20X"),
            *aplicaciones_extra],
    }
    for nombre in hojas:
        ws = wb.create_sheet((nombres or {}).get(nombre, nombre))
        for fila in contenido[nombre]:
            ws.append(fila)
    wb.save(ruta)


tmp = tempfile.mkdtemp()
ruta = os.path.join(tmp, "MASIVO SPR.xlsx")
libro(ruta)
perfil = perfil_de("SPR")

print("== Perfil y helpers")
check("SPR es proveedor soportado", "SPR" in proveedores_soportados() and perfil.marca_ml == "")
check("costo: número, texto con $ y coma, #N/A", _costo_spr(488.98) == 488.98
      and _costo_spr("$1,051.13") == 1051.13 and _costo_spr("#N/A") is None and _costo_spr("-") is None)
check("años: rango, año suelto, varios tramos con espacio",
      _anios_spr("1999-2000") == [(1999, 2000)] and _anios_spr("2007") == [(2007, 2007)]
      and _anios_spr("2000-2003, 2007-2008") == [(2000, 2003), (2007, 2008)])
check("años inválidos -> None", _anios_spr("2005-20X") is None and _anios_spr("2010-2005") is None
      and _anios_spr("") is None)
check("motor: quita CC, conserva varios, '-' vacío",
      _motor_spr("L3 1.6L (1618CC)") == "L3 1.6L" and _motor_spr("-") == ""
      and _motor_spr("L4 2.0L (1998CC) / L4 2.5L (2457CC)") == "L4 2.0L / L4 2.5L")

print("== Lectura de las 4 pestañas")
r = leer_catalogo_detallado(ruta, perfil)
por_sku = {p["clave"]: p for p in r.piezas}
motivos = [e["motivo"] for e in r.errores]
check("formato master_spr", r.formato == "master_spr")
check("SKU utilizables: CM-968, RT-1, PTS-1", sorted(por_sku) == ["CM-968", "PTS-1", "RT-1"], sorted(por_sku))
check("stock #N/A excluye el SKU y se reporta UNA vez",
      "BA-1" not in por_sku and motivos.count("Existencias #N/A en PROPIEDADES") == 1, motivos)
check("LÍNEA = EMPRESA se excluye", "0249-X" not in por_sku and any("LÍNEA inválida" in m for m in motivos))
check("SKU sin PROPIEDADES se excluye", "SIN-PROP" not in por_sku and any("sin fila en PROPIEDADES" in m for m in motivos))
check("años inválidos se reportan", "Años de compatibilidad inválidos" in motivos)
cm = por_sku.get("CM-968", {})
check("costo y stock por SKU", cm.get("costo") == 488.98 and cm.get("stock") == 11
      and por_sku["RT-1"]["costo"] == 1051.13 and por_sku["RT-1"]["stock"] == 4)
check("precio #N/A con stock válido -> sin precio, sigue publicando",
      por_sku["PTS-1"]["costo"] is None and r.sku_sin_precio == 1)
check("marca = EMPRESA", cm.get("marca") == "Partech" and por_sku["RT-1"]["marca"] == "Rodatech")
check("especificaciones Nombre: Valor (sin '-')", cm.get("especificaciones") ==
      ["Diámetro del cilindro: 18.2", "Cantidad de puertos: 1"] and por_sku["PTS-1"]["especificaciones"] == [])
check("OEM agrupados por ensambladora", cm.get("oems") == {"GM": ["15049053", "15727261"], "CHEVROLET": ["12577230"]})
check("conversiones agrupadas por marca", cm.get("conversiones") == {"LUK": ["LMC349"], "VALEO": ["5493380"]})
check("varios tramos -> varias compatibilidades; duplicado fusionado",
      len(cm.get("compatibilidades", [])) == 4 and r.duplicados_descartados == 1, len(cm.get("compatibilidades", [])))
c2500 = next(c for c in cm["compatibilidades"] if c["modelo"] == "C2500")
check("notas del duplicado se juntan", c2500["notas"] == ["DIESEL, ESTÁNDAR, 18.12MM", "CILINDRO 1\""], c2500["notas"])

print("== Títulos y filas")
cfg = ConfiguracionProveedor("SPR", descripcion_base="DESCRIPCION BASE GABY")
filas, rep = generar_filas_con_reporte(r.piezas, cfg)
titulos = {f.titulo for f in filas}
check("título completo con marca", "Bomba de Clutch para CHEVROLET C2500 V8 6.5L 1999/2000" in titulos, titulos)
check("desglose por año + rango completo (como KIMS)",
      {"Bomba de Clutch para CHEVROLET C2500 V8 6.5L 1999",
       "Bomba de Clutch para CHEVROLET C2500 V8 6.5L 2000",
       "Bomba de Clutch para CHEVROLET C2500 V8 6.5L 1999/2000"} <= titulos, titulos)
c1500 = {t for t in titulos if "C1500" in t}
check("tramos separados: 4+1 y 2+1, sin cruzar el hueco entre tramos",
      c1500 == {f"Bomba de Clutch para CHEVROLET C1500 L3 1.6L {a}" for a in
                ("2000", "2001", "2002", "2003", "2000/2003", "2007", "2008", "2007/2008")}, c1500)
check("sin bloques de años con espacios", not any("2000 2001" in t or "1999 2000" in t for t in titulos))
escalade = [f.titulo for f in filas if "ESCALADE" in f.titulo]
check("año suelto: una sola publicación, sin barra",
      escalade == ["Bomba de Clutch para CADILLAC ESCALADE 2007"], escalade)
check("columna de años lleva la etiqueta de la variante",
      {f.aplicacion for f in filas if "C2500" in f.titulo} == {"1999", "2000", "1999/2000"},
      {f.aplicacion for f in filas if "C2500" in f.titulo})
cabe_anio = {"armadora": "CHEVROLET", "modelo": "SILVERADO 2500 HD", "motor": "V8 6.0L / V8 8.1L",
             "posicion": "", "inicio": 2001, "fin": 2003}
ok_v, fuera_v = _variantes_spr("Bomba de Agua", cabe_anio)
check("rango que no cabe: los años sueltos sí se publican y el rango va a por corregir",
      [e for e, _ in ok_v] == ["2001", "2002", "2003"] and [e for e, _ in fuera_v] == ["2001/2003"],
      (ok_v, fuera_v))
check("posición con alias", "Maza de Rueda Del. para FORD FUSION L4 2.0L 2017/2021" in titulos)
check("posición desconocida no va al título", "Maza de Rueda para FORD FUSION L4 2.5L 2017/2021" in titulos)
check("ningún título excede 60", all(len(t) <= 60 for t in titulos))
check("cascada: sin marca y con alias de línea",
      _titulo_spr("Zapatas para Freno de Tambor", {"armadora": "CHEVROLET", "modelo": "SUBURBAN",
                  "motor": "V8 5.7L", "posicion": "TRAS"}, "1999/2007")
      == "Zapatas Freno Tambor Tras. para SUBURBAN V8 5.7L 1999/2007")
pendientes = [e for e in rep["exclusiones"] if e["motivo"] == "Título excede 60 caracteres"]
check("título imposible va a Títulos por corregir con fila completa (cada año + rango)",
      len(pendientes) == 10 and {e["sku"] for e in pendientes} == {"PTS-1"}
      and all(e["fila_publicacion"].marca == "Partech" and e["fila_publicacion"].stock == 3 for e in pendientes),
      [e["titulo_candidato"] for e in pendientes])
check("marca por fila", {f.marca for f in filas if f.sku == "CM-968"} == {"Partech"}
      and {f.marca for f in filas if f.sku == "RT-1"} == {"Rodatech"})
check("precio con la fórmula común", next(f.precio for f in filas if f.sku == "CM-968")
      == calcular_precio(488.98, "Bomba de Clutch", cfg.params_precio))
check("sin imágenes", all(f.imagenes == [] for f in filas))

desc = next(f.descripcion for f in filas if f.sku == "CM-968")
check("descripción: marca, número de parte, specs, OEM, equivalencias, compat, base",
      all(x in desc for x in ("Marca: Partech", "Número de parte: CM-968", "Diámetro del cilindro: 18.2",
                              "GM: 15049053, 15727261", "LUK: LMC349", "CHEVROLET C1500 L3 1.6L 2000-2003",
                              "— DIESEL, ESTÁNDAR, 18.12MM / CILINDRO 1\"", "DESCRIPCION BASE GABY")), desc)
check("posición desconocida sí queda en la descripción", "DÁMPER" in next(f.descripcion for f in filas if f.sku == "RT-1"))

print("== Tope de descripción (32,000)")
extra = [apl("Partech", "Bomba de Clutch", "CM-968", "MARCA%04d" % i, "MODELO LARGO %04d" % i, "1990-2000",
             "V8 5.7L", notas="NOTA LARGA " * 12) for i in range(400)]
ruta_grande = os.path.join(tmp, "grande.xlsx")
libro(ruta_grande, aplicaciones_extra=extra)
fg, _ = generar_filas_con_reporte(leer_catalogo_detallado(ruta_grande, perfil).piezas, cfg)
dg = next(f.descripcion for f in fg if f.sku == "CM-968")
check("recorta por compatibilidades completas", len(dg) <= MAX_DESCRIPCION and "compatibilidades más" in dg
      and dg.endswith("DESCRIPCION BASE GABY"), len(dg))

print("== Plantilla XLSX")
out = os.path.join(tmp, "salida.xlsx")
escribir_xlsx(filas, cfg, out, titulos_por_corregir=pendientes)
wb = openpyxl.load_workbook(out, data_only=True)
ws = wb["Publicaciones"]
enc = [c.value for c in ws[1]]
idx = {h: i + 1 for i, h in enumerate(enc)}
check("SPR es la última columna sin mover las anteriores",
      enc == COLUMNAS and len(enc) == 39 and enc[-2:] == ["DIFIRSA", "SPR"] and BODEGAS[-1] == "SPR")
fila_cm = next(n for n in range(2, ws.max_row + 1) if ws.cell(n, idx["SKU"]).value == "CM-968")
check("stock en Cantidad y SPR; demás bodegas en 0",
      ws.cell(fila_cm, idx["Cantidad"]).value == 11 and ws.cell(fila_cm, idx["SPR"]).value == 11
      and all(ws.cell(fila_cm, idx[b]).value == 0 for b in BODEGAS if b != "SPR"))
check("Marca = EMPRESA en la plantilla", ws.cell(fila_cm, idx["Marca"]).value == "Partech")
check("hoja Títulos por corregir con la fila pendiente", "Títulos por corregir" in wb.sheetnames
      and wb["Títulos por corregir"].cell(2, idx["SKU"]).value == "PTS-1"
      and wb["Títulos por corregir"].cell(2, idx["Precio"]).value is None)

print("== Cruce y candados")
publicados = {("CM-968", normalizar_titulo("Bomba de Clutch para CADILLAC ESCALADE 2007"))}
cruce = cruzar_variantes(filas, publicados)
check("cruce SKU + título omite sólo la variante publicada",
      len(cruce["existentes"]) == 1 and len(cruce["pendientes"]) == len(filas) - 1)
for otro in ("KG", "CAUPLAS", "KIM", "AG", "GONHER"):
    try:
        leer_catalogo_detallado(ruta, perfil_de(otro))
        check(f"master SPR con {otro} -> error", False)
    except ValueError as exc:
        check(f"master SPR con {otro} -> error", "SPR" in str(exc), str(exc))
ruta_renombrada = os.path.join(tmp, "renombrado.xlsx")
libro(ruta_renombrada, nombres={"APLICACIONES": "Hoja4", "CONVERSIONES": "Hoja3", "PROPIEDADES": "x", "OEMS": "y"})
rr = leer_catalogo_detallado(ruta_renombrada, perfil)
check("pestañas renombradas se reconocen por encabezados",
      sorted(p["clave"] for p in rr.piezas) == ["CM-968", "PTS-1", "RT-1"]
      and rr.piezas[0]["conversiones"] and rr.piezas[0]["oems"])
ruta_min = os.path.join(tmp, "minimo.xlsx")
libro(ruta_min, hojas=("PROPIEDADES", "APLICACIONES"))
rm = leer_catalogo_detallado(ruta_min, perfil)
check("OEMS y CONVERSIONES son opcionales", len(rm.piezas) == 3 and all(not p["oems"] for p in rm.piezas))
ruta_sin = os.path.join(tmp, "sin_prop.xlsx")
libro(ruta_sin, hojas=("OEMS", "APLICACIONES"))
try:
    leer_catalogo_detallado(ruta_sin, perfil)
    check("sin PROPIEDADES -> error claro", False)
except ValueError as exc:
    check("sin PROPIEDADES -> error claro", "PROPIEDADES" in str(exc), str(exc))

print(f"\nSPR: {OK} pasaron · {FALLOS} fallaron")
sys.exit(1 if FALLOS else 0)
