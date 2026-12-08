"""Arma un Excel fácil de leer para que Gaby revise los kits VAZLO.

Uso (desde la raíz del repo):
    backend/.venv/bin/python -I kits-vazlo/preparar_revision_gaby.py \
        "kits-vazlo/MASTER VAZLO CON KITS.xlsx" "kits-vazlo/KITS VAZLO - REVISION GABY.xlsx"

Lee las pestañas KITS y KITS_REVISION que escribe generar_kits_vazlo.py y produce:
  LEEME | MUESTRA POR TIPO | TODOS LOS KITS | DUDAS (POR DECIDIR)
"""
import re
import sys
from collections import defaultdict

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

MUESTRA_POR_TIPO = 5
MODELOS_MX = ["TSURU", "SENTRA", "VERSA", "MARCH", "TIIDA", "NP300", "FRONTIER", "JETTA", "VENTO",
              "POLO", "GOL", "BORA", "AVEO", "SPARK", "CHEVY", "SONIC", "CRUZE", "SILVERADO",
              "CIVIC", "ACCORD", "CR-V", "FIT", "COROLLA", "YARIS", "HILUX", "RAV4", "TACOMA",
              "FOCUS", "FIESTA", "RANGER", "F-150", "ESCAPE", "MAZDA 3", "CX-5", "RAM 1500",
              "ATTITUDE", "JOURNEY", "ACCENT", "ELANTRA", "RIO", "FORTE", "SPORTAGE"]
MAX_VEHICULOS = 15
AMARILLO = PatternFill("solid", fgColor="FFED00")
GRIS = PatternFill("solid", fgColor="EDEDED")
NEGRITA = Font(bold=True)
AJUSTE = Alignment(wrap_text=True, vertical="top")

TIPOS = {
    "KIT SOPORTES MOTOR": "Todos los soportes de motor del auto (y el de torsión si lleva)",
    "KIT SOPORTES MOTOR Y CAJA": "Soportes de motor + soportes de transmisión",
    "PAR AMORTIGUADORES DEL": "Los 2 amortiguadores delanteros",
    "PAR AMORTIGUADORES TRAS": "Los 2 amortiguadores traseros",
    "KIT 4 AMORTIGUADORES": "2 delanteros + 2 traseros",
    "KIT AMORTIGUADOR BASE Y TOPE": "Amortiguadores delanteros + bases + topes (los topes ya traen cubrepolvo)",
    "PAR PISTONES QUINTA PUERTA": "Los 2 pistones de quinta puerta / cofre / cajuela",
    "KIT SUSPENSION DELANTERA": "Rótulas inferiores + terminales exteriores + tornillos estabilizadores",
    "KIT SUSPENSION DELANTERA COMPLETA": "Lo anterior + horquillas inferiores",
    "KIT TERMINALES DIRECCION": "Terminales exteriores + terminales interiores",
    "KIT BUJES HORQUILLA": "Todos los bujes de las horquillas inferiores (chico, grande, punta)",
    "KIT TORNILLOS Y GOMAS ESTABILIZADORA": "Tornillos estabilizadores + gomas de barra estabilizadora delanteros",
    "KIT CUBREPOLVOS FLECHA DEL": "Cubrepolvos de flecha delanteros, exterior + interior",
    "KIT HOMOCINETICA Y CUBREPOLVO": "Junta homocinética lado rueda + su cubrepolvo exterior",
}


def piezas(notas):
    """'60-086 RÓTULA DEL. INF. DER./DEL. INF. IZQ. x2; …' -> [(2, 'RÓTULA …', '60-086')]."""
    out = []
    for parte in (notas or "").split("; "):
        m = re.match(r"^(\S+) (.+) x(\d+)$", parte.strip())
        if m:
            out.append((int(m[3]), m[2], m[1]))
    return out


def main():
    entrada, salida = sys.argv[1], sys.argv[2]
    wb = openpyxl.load_workbook(entrada, read_only=True)
    kits = {}
    vehiculos = defaultdict(list)
    for r in wb["KITS"].iter_rows(min_row=2, values_only=True):
        marca, modelo, motor, anios, _pos, tipo, kvz, variante, notas = r[:9]
        kits[kvz] = (tipo, piezas(notas))
        txt = f"{marca} {modelo}" + ("" if motor in ("- -", "-", None) else f" {motor}") + f" {anios}"
        if variante:
            txt += f" ({variante})"
        vehiculos[kvz].append(txt)
    dudas = list(wb["KITS_REVISION"].iter_rows(min_row=2, values_only=True))
    wb.close()

    def fila_kit(kvz):
        tipo, ps = kits[kvz]
        incluye = "\n".join(f"{n} × {desc}   [SKU {sku}]" for n, desc, sku in ps)
        vs = sorted(set(vehiculos[kvz]))
        lista = "\n".join(vs[:MAX_VEHICULOS])
        if len(vs) > MAX_VEHICULOS:
            lista += f"\n…y {len(vs) - MAX_VEHICULOS} más"
        return [kvz, tipo, incluye, sum(n for n, _, _ in ps), len(vs), lista, None, None]

    por_tipo = defaultdict(list)
    for kvz, (tipo, _) in kits.items():
        por_tipo[tipo].append(kvz)
    orden_tipos = list(TIPOS) + sorted(set(por_tipo) - set(TIPOS))

    out = openpyxl.Workbook()
    ws = out.active
    ws.title = "LEEME"
    leeme = [
        "KITS VAZLO — PARA REVISIÓN",
        "",
        "Armamos kits de forma automática juntando piezas del master de VAZLO que se cambian juntas.",
        "Cada kit tiene un código propio (KVZ-#####). El mismo juego de piezas que le queda a varios",
        "autos es UN solo kit.",
        "",
        "Qué revisar, en este orden:",
        "1. MUESTRA POR TIPO: 5 ejemplos de cada tipo de kit. Lo más importante: ¿la receta tiene",
        "   sentido? (¿esas piezas van juntas? ¿las cantidades son correctas?). Si un tipo de kit",
        "   está bien en estos ejemplos, está bien en todos los de su tipo.",
        "2. TODOS LOS KITS: el listado completo, por si quiere revisar uno en particular.",
        "3. DUDAS (POR DECIDIR): autos donde VAZLO tiene 2 o más piezas posibles para la misma",
        "   posición y el archivo no dice cuál va. Ahí NO se armó kit; hace falta que ella diga cuál.",
        "",
        "Cómo leer 'QUÉ INCLUYE': cantidad × pieza y posición [SKU de VAZLO].",
        "   Ej.  2 × RÓTULA DEL. INF. DER./DEL. INF. IZQ.   [SKU 60-086]",
        "   = la misma rótula 60-086 va de los dos lados, por eso son 2.",
        "",
        "Columnas para llenar: ¿CORRECTO? (Sí / No) y COMENTARIOS.",
        "",
        "Notas:",
        "- Cuando un SKU existe también con terminación -MX (misma pieza), en el kit se usó la -MX.",
        "- Los topes de VAZLO ya incluyen 2 cubrepolvos, por eso el kit de amortiguador no lleva cubrepolvo aparte.",
        "- Precio y stock del kit todavía no están calculados.",
        "",
        "TIPOS DE KIT",
    ]
    for linea in leeme:
        ws.append([linea])
    ws["A1"].font = Font(bold=True, size=14)
    for tipo in orden_tipos:
        ws.append([f"• {tipo}: {TIPOS.get(tipo, '')} — {len(por_tipo[tipo])} kits"])
    ws.column_dimensions["A"].width = 110

    enc = ["CÓDIGO KIT", "TIPO DE KIT", "QUÉ INCLUYE", "PIEZAS", "N.º AUTOS", "LE QUEDA A",
           "¿CORRECTO?", "COMENTARIOS"]
    anchos = [12, 30, 70, 8, 9, 48, 12, 35]

    def hoja(nombre, filas_por_tipo):
        w = out.create_sheet(nombre)
        w.append(enc)
        for c in w[1]:
            c.font, c.fill = NEGRITA, AMARILLO
        for i, a in enumerate(anchos):
            w.column_dimensions[chr(65 + i)].width = a
        for tipo in orden_tipos:
            kvzs = filas_por_tipo(tipo)
            if not kvzs:
                continue
            w.append([None, f"{tipo} — {TIPOS.get(tipo, '')}"])
            for c in w[w.max_row]:
                c.fill, c.font = GRIS, NEGRITA
            for kvz in kvzs:
                w.append(fila_kit(kvz))
                for c in w[w.max_row]:
                    c.alignment = AJUSTE
        w.freeze_panes = "A2"

    def populares(tipo):
        return sorted(por_tipo[tipo], key=lambda k: (-len(set(vehiculos[k])), k))

    def conocidos(kvz):
        """Cuántos autos populares en México (2005 en adelante) cubre el kit."""
        n = 0
        for v in set(vehiculos[kvz]):
            m = re.search(r"(\d{4})-(\d{4})", v)
            if m and int(m[2]) >= 2005 and any(f" {x} " in f" {v} " for x in MODELOS_MX):
                n += 1
        return n

    def muestra(tipo):
        # Una muestra que Gaby reconozca: autos comunes en México y recientes; sin repetir modelo.
        elegidos, vistos = [], set()
        for k in sorted(por_tipo[tipo], key=lambda k: (-conocidos(k), -len(set(vehiculos[k])), k)):
            modelos = {x for v in vehiculos[k] for x in MODELOS_MX if f" {x} " in f" {v} "}
            if modelos and modelos <= vistos:
                continue
            elegidos.append(k)
            vistos |= modelos
            if len(elegidos) == MUESTRA_POR_TIPO:
                break
        return elegidos

    hoja("MUESTRA POR TIPO", muestra)
    hoja("TODOS LOS KITS", populares)

    w = out.create_sheet("DUDAS (POR DECIDIR)")
    w.append(["TIPO DE KIT", "MARCA", "MODELO", "MOTOR", "AÑOS", "VERSIÓN", "PIEZA EN DUDA",
              "POSICIÓN", "OPCIONES (SKU y nota)", "MOTIVO", "¿CUÁL VA?"])
    for c in w[1]:
        c.font, c.fill = NEGRITA, AMARILLO
    for r in dudas:
        _rid, tipo, marca, modelo, motor, anios, var, pieza, pos, opciones, motivo = r
        w.append([tipo, marca, modelo, "Todos" if motor == "- -" else motor, anios, var, pieza,
                  pos, opciones, motivo, None])
    for col, a in zip("ABCDEFGHIJK", [30, 14, 20, 10, 11, 12, 28, 18, 70, 30, 14]):
        w.column_dimensions[col].width = a
    w.freeze_panes = "A2"
    w.auto_filter.ref = w.dimensions

    out.save(salida)
    print(f"Kits: {len(kits)} | tipos: {len(por_tipo)} | dudas: {len(dudas)} -> {salida}")


if __name__ == "__main__":
    main()
