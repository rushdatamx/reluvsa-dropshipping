"""Kits VAZLO con la misma regla que el buscador de vazloautoparts.com.

El buscador de VAZLO filtra sólo por MARCA + MODELO + AÑO + CILINDRAJE + LÍNEA y muestra
todas las piezas que cumplen (verificado 2026-12-07: busqueda.php?ceMarca&ceModelo&ceAnio
&ceCilind&ceLinea). Aquí cada resultado de esa búsqueda es un kit, con dos ajustes
(decisión de Mario, opción A):
  - Si hay piezas sólo para AUT/STD, GASOLINA/DIESEL o 2WD/4WD, salen kits separados por
    versión, para que nadie reciba una pieza que no le queda.
  - La misma pieza en los dos lados cuenta 2 (par).

Uso (desde la raíz del repo):
    backend/.venv/bin/python -I kits-vazlo/generar_kits_vazlo.py \
        "kits-vazlo/MASTER VAZLO UNIFICADO.xlsx" "kits-vazlo/KITS VAZLO.xlsx" \
        ["kits-vazlo/imagenes-vazlo.xlsx"]

El 3er argumento (opcional) es el export de fotos de AutoAzur: agrega las fotos de cada
pieza al kit. Sin él, el Excel sale exactamente igual que el aprobado por RELUVSA.

Lógica completa: LOGICA-KITS-VAZLO.md (misma carpeta).
"""
import re
import sys
from collections import defaultdict
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

MOTOR_COMODIN = {"- -", "-", ""}
LINEA_CANONICA = {
    "GOMA BARRA ESTABILIZADORA": "GOMAS BARRA ESTABILIZADORA",
    "SOPORTE DIFERENCIAL": "SOPORTE DE DIFERENCIAL",
    "BARRA DE TORSIÓN": "BARRAS DE TORSIÓN",
    "BUJES CAJA DE DIRECCIÓN": "BUJE CAJA DE DIRECCIÓN",
    "BUJES DE MANGO": "BUJE DE MANGO",
    "BUJES DE TIRANTE": "BUJE DE TIRANTE",
    "BUJES DE AMORTIGUADOR": "BUJE DE AMORTIGUADOR",
    "BUJES DE BARRA TENSORA": "BUJE DE BARRA TENSORA",
    "BUJES DE BRAZO COMPENSADOR": "BUJE DE BRAZO COMPENSADOR",
    "BUJES DE BRAZO DE CONTROL": "BUJE DE BRAZO DE CONTROL",
}
# Líneas que van una por rueda: una posición sin lado ('DEL.', 'TRAS.', 'INT.', 'RUEDA')
# significa izquierda + derecha = 2 piezas. En el resto (soportes, pitman, cople, topes que
# ya vienen en juego…) una posición = 1 pieza.
LINEAS_POR_RUEDA = {
    "AMORTIGUADORES Y STRUTS", "AMORTIGUADORES QUINTA PUERTA", "BASE DE AMORTIGUADOR",
    "CUBRE POLVO", "TERMINAL DIRECCIÓN", "RÓTULA", "HORQUILLA", "TORNILLO ESTABILIZADOR",
    "GOMAS BARRA ESTABILIZADORA", "JUNTAS HOMOCINETICAS", "BUJE DE HORQUILLA",
}
EJES_VARIANTE = [
    ({"AUT", "AUTOMATIC", "AUTOMATICA", "AUTOMÁTICA"}, "AUT.",
     {"STD", "MANUAL", "ESTANDAR", "ESTÁNDAR"}, "STD."),
    ({"GASOLINA", "GAS"}, "GASOLINA", {"DIESEL", "DIÉSEL", "TDI"}, "DIESEL"),
    ({"2WD", "RWD", "FWD", "4X2"}, "2WD", {"4WD", "AWD", "4X4"}, "4WD"),
]
# En bujes, CHICO/GRANDE/PUNTA en la misma posición se complementan (no son opciones).
TAMANOS = ("CHICO", "MEDIO", "GRANDE", "PUNTA")
MAX_FOTOS = 10  # máximo de Imagen1..Imagen10 en la plantilla de ML


def txt(v):
    return "" if v is None else str(v).strip()


def sku_txt(v):
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return txt(v)


def variante_de(h):
    tokens = set(re.split(r"[^A-ZÁÉÍÓÚÑ0-9]+", h.upper()))
    out = []
    for a, la, b, lb in EJES_VARIANTE:
        ta, tb = bool(tokens & a), bool(tokens & b)
        out.append(la if ta and not tb else (lb if tb and not ta else None))
    return tuple(out)


def compatible(v, w):
    return all(a is None or b is None or a == b for a, b in zip(v, w))


def tiene_lado(pos):
    return "DER" in pos or "IZQ" in pos


def leer_master(ruta):
    wb = openpyxl.load_workbook(ruta, read_only=True, data_only=True)
    it = wb.worksheets[0].iter_rows(values_only=True)
    enc = [txt(x) for x in next(it)]
    req = ["MARCA", "MODELO", "CILINDRAJE", "AÑOS", "POSICIÓN", "LINEA", "PRODUCTO", "DESCRIPCION"]
    faltan = [k for k in req if k not in enc]
    if faltan:
        sys.exit(f"Faltan encabezados en la primera hoja: {faltan}")
    ix = {k: enc.index(k) for k in req}
    filas, descartadas = [], 0
    for r in it:
        g = lambda k: r[ix[k]] if ix[k] < len(r) else None
        m = re.fullmatch(r"(\d{4})-(\d{4})", txt(g("AÑOS")))
        sku = sku_txt(g("PRODUCTO"))
        if not m or not sku or int(m[2]) < int(m[1]):
            descartadas += 1
            continue
        linea, h = txt(g("LINEA")), txt(g("DESCRIPCION"))
        filas.append(dict(marca=txt(g("MARCA")), modelo=txt(g("MODELO")),
                          motor=txt(g("CILINDRAJE")), ini=int(m[1]), fin=int(m[2]),
                          pos=txt(g("POSICIÓN")), linea=LINEA_CANONICA.get(linea, linea),
                          sku=sku, h=h, var=variante_de(h)))
    wb.close()
    # Gemelos -MX (misma pieza, mismas compatibilidades): se usa el -MX.
    skus = {f["sku"] for f in filas}
    a_mx = {}
    for s in skus:
        base = re.sub(r"-?MX$", "", s)
        if base != s and base in skus:
            a_mx[base] = s
    for f in filas:
        f["sku"] = a_mx.get(f["sku"], f["sku"])
    return filas, descartadas, a_mx


def cargar_fotos(ruta, filas, a_mx):
    """{SKU del kit: [urls]} con la misma regla del portal (services/imagenes_vazlo.py:
    sólo carpeta /VAZLO/, nombre = SKU = foto 1, 'SKU (n)' = foto n+1). Si la pieza no
    tiene foto con su nombre, se usa la de su gemelo (con o sin -MX): es la misma pieza."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
    from services.imagenes_vazlo import leer_imagenes_vazlo
    skus = {f["sku"] for f in filas}
    galerias, resumen = leer_imagenes_vazlo(ruta, skus | set(a_mx))
    gemelo = {mx: base for base, mx in a_mx.items()}
    gemelo.update(a_mx)
    fotos = {}
    for s in skus:
        urls = galerias.get(s.upper()) or galerias.get(gemelo.get(s, "").upper()) or []
        urls = [u for u in urls if u]
        if urls:
            fotos[s] = urls
    return fotos, resumen


def galeria_kit(skus_en_orden, fotos):
    """Primero la foto principal de cada pieza (en el orden del kit), luego las
    adicionales por ronda; sin repetir y con tope de MAX_FOTOS."""
    out, ronda = [], 0
    while len(out) < MAX_FOTOS:
        hubo = False
        for s in skus_en_orden:
            urls = fotos.get(s, [])
            if ronda < len(urls):
                hubo = True
                if urls[ronda] not in out and len(out) < MAX_FOTOS:
                    out.append(urls[ronda])
        if not hubo:
            break
        ronda += 1
    return out


def armar(sel, linea):
    """Piezas del kit para una búsqueda ya filtrada. Devuelve (comps, alternativas):
    comps = {sku: (cantidad, [posiciones])}; alternativas = texto si una posición quedó con
    2+ piezas que no se distinguen por versión."""
    lugar = defaultdict(lambda: defaultdict(set))
    for f in sel:
        clave = f["pos"]
        tam = next((t for t in TAMANOS if t in f["h"].upper()), "")
        if tam:
            clave += "|" + tam
        lugar[clave][f["sku"]].add(f["h"])
    comps, alternativas = {}, []
    for clave, skus in sorted(lugar.items()):
        pos = clave.split("|")[0]
        n = 2 if linea in LINEAS_POR_RUEDA and not tiene_lado(pos) else 1
        if len(skus) > 1:
            alternativas.append(f"{pos}: " + " / ".join(
                f"{s}" + (f" ({'; '.join(sorted(h for h in hs if h))})" if any(hs) else "")
                for s, hs in sorted(skus.items())))
        for s in skus:
            c, ps = comps.get(s, (0, []))
            comps[s] = (c + n, ps + [pos])
    return comps, alternativas


def generar(filas):
    idx = defaultdict(list)
    for f in filas:
        for y in range(f["ini"], f["fin"] + 1):
            idx[(f["marca"], f["modelo"], y, f["linea"])].append(f)

    kits = {}                        # (linea, clave) -> (comps, alternativas)
    aplica = defaultdict(set)        # (linea, clave, marca, modelo, motor, version) -> años
    for (marca, modelo, y, linea), xs in idx.items():
        motores = sorted({f["motor"] for f in xs if f["motor"] not in MOTOR_COMODIN}) or ["- -"]
        for motor in motores:
            sel = [f for f in xs if f["motor"] == motor or f["motor"] in MOTOR_COMODIN]
            exige_motor = any(f["motor"] not in MOTOR_COMODIN for f in sel)
            motor_out = motor if exige_motor else "- -"
            versiones = sorted({f["var"] for f in sel if any(f["var"])},
                               key=lambda t: tuple(x or "" for x in t)) or [(None, None, None)]
            resultados = defaultdict(set)
            for v in versiones:
                parte = [f for f in sel if compatible(f["var"], v)]
                comps, alt = armar(parte, linea)
                if sum(c for c, _ in comps.values()) < 2:
                    continue  # una sola pieza no es kit
                clave = tuple(sorted((s, c) for s, (c, _) in comps.items()))
                kits[(linea, clave)] = (comps, alt)
                resultados[clave].add(" ".join(x for x in v if x))
            # Sin etiqueta sólo si no hay versiones o si todas dieron el mismo kit. Si el
            # archivo trae una sola versión (p. ej. el 8607 del Cavalier es sólo AUT.), el
            # kit dice para cuál es.
            sin_etiqueta = versiones == [(None, None, None)] or (
                len(resultados) == 1 and len(versiones) > 1
                and len(next(iter(resultados.values()))) == len(versiones))
            for clave, vs in resultados.items():
                version = "" if sin_etiqueta else " / ".join(sorted(vs))
                aplica[(linea, clave, marca, modelo, motor_out, version)].add(y)
    # Lo que ya cubre la fila "todos los motores" no se repite con motor concreto.
    for k in list(aplica):
        if k[4] != "- -":
            gen = k[:4] + ("- -",) + k[5:]
            if gen in aplica:
                aplica[k] -= aplica[gen]
                if not aplica[k]:
                    del aplica[k]
    orden = sorted(kits, key=lambda k: (k[0], k[1]))
    codigo = {k: f"KVZ-{i:05d}" for i, k in enumerate(orden, 1)}
    return kits, codigo, aplica


def rangos(anios):
    a = sorted(anios)
    out, ini, prev = [], a[0], a[0]
    for y in a[1:]:
        if y != prev + 1:
            out.append((ini, prev))
            ini = y
        prev = y
    out.append((ini, prev))
    return out


def nombre_kit(linea, comps):
    if len(comps) == 1:
        return f"PAR {linea}" if next(iter(comps.values()))[0] == 2 else f"JUEGO {linea}"
    return f"KIT {linea}"


def vehiculo_txt(marca, modelo, motor, ini, fin, version):
    t = f"{marca} {modelo}" + ("" if motor == "- -" else f" {motor}")
    t += f" {ini}" if ini == fin else f" {ini}-{fin}"
    return t + (f" ({version})" if version else "")


def escribir(salida, filas, kits, codigo, aplica, fotos=None):
    # Validación: cada pieza existe en el master para ese vehículo y año.
    existe = set()
    for f in filas:
        for y in range(f["ini"], f["fin"] + 1):
            existe.add((f["sku"], f["marca"], f["modelo"], f["motor"], y))
    for (linea, clave, marca, modelo, motor, _v), anios in aplica.items():
        for s, _ in clave:
            for y in anios:
                if not any((s, marca, modelo, m, y) in existe for m in (motor, "- -", "-", "")):
                    sys.exit(f"VALIDACIÓN FALLÓ: {s} no aplica a {marca} {modelo} {motor} {y}")

    apl_por_kit = defaultdict(list)
    for (linea, clave, marca, modelo, motor, version), anios in aplica.items():
        for ini, fin in rangos(anios):
            apl_por_kit[codigo[(linea, clave)]].append((marca, modelo, motor, ini, fin, version))

    negrita, amarillo = Font(bold=True), PatternFill("solid", fgColor="FFED00")
    ajuste = Alignment(wrap_text=True, vertical="top")
    wb = openpyxl.Workbook()

    def encabezado(ws, cols, anchos):
        ws.append(cols)
        for c, a in zip(ws[1], anchos):
            c.font, c.fill = negrita, amarillo
            ws.column_dimensions[c.column_letter].width = a
        ws.freeze_panes = "A2"

    ws = wb.active
    ws.title = "KITS"
    imagenes = [f"Imagen{i}" for i in range(1, MAX_FOTOS + 1)]
    encabezado(ws, ["KIT", "PRODUCTOS QUE COMPONEN EL KIT", "NOMBRE DEL KIT", "LÍNEA",
                    "PIEZAS TOTALES", "N.º DE AUTOS", "AUTOS A LOS QUE LE QUEDA",
                    "¿REVISAR?", "DETALLE A REVISAR"]
               + (["FOTOS"] + imagenes if fotos is not None else []),
               [12, 46, 40, 30, 9, 9, 60, 10, 60]
               + ([10] + [30] * MAX_FOTOS if fotos is not None else []))
    resumen = defaultdict(lambda: [0, 0, 0, 0])  # kits, a revisar, con todas, sin foto
    for k in sorted(kits, key=lambda k: codigo[k]):
        linea, clave = k
        comps, alt = kits[k]
        kvz = codigo[k]
        apl = sorted(apl_por_kit[kvz])
        orden_piezas = sorted(comps.items(), key=lambda kv: kv[1][1])
        productos = "\n".join(f"{c} × {s}  ({' / '.join(dict.fromkeys(ps))})"
                              for s, (c, ps) in orden_piezas)
        autos = [vehiculo_txt(*a) for a in apl]
        lista = "\n".join(autos[:20]) + (f"\n…y {len(autos) - 20} más" if len(autos) > 20 else "")
        fila = [kvz, productos, nombre_kit(linea, comps), linea,
                sum(c for c, _ in comps.values()), len(autos), lista,
                "Sí" if alt else "No", "\n".join(alt) or None]
        if fotos is not None:
            con_foto = sum(1 for s in comps if s in fotos)
            estado = "Todas" if con_foto == len(comps) else ("Algunas" if con_foto else "Ninguna")
            gal = galeria_kit([s for s, _ in orden_piezas], fotos)
            fila += [estado] + gal + [None] * (MAX_FOTOS - len(gal))
            resumen[linea][2] += estado == "Todas"
            resumen[linea][3] += estado == "Ninguna"
        ws.append(fila)
        for c in ws[ws.max_row]:
            c.alignment = ajuste
        resumen[linea][0] += 1
        resumen[linea][1] += bool(alt)
    ws.auto_filter.ref = ws.dimensions

    ws = wb.create_sheet("APLICACIONES")
    encabezado(ws, ["KIT", "MARCA", "MODELO", "CILINDRAJE", "AÑOS", "VERSIÓN", "LÍNEA",
                    "NOMBRE DEL KIT"], [12, 16, 24, 12, 11, 22, 30, 40])
    for k in sorted(kits, key=lambda k: codigo[k]):
        kvz = codigo[k]
        nom = nombre_kit(k[0], kits[k][0])
        for marca, modelo, motor, ini, fin, version in sorted(apl_por_kit[kvz]):
            ws.append([kvz, marca, modelo, "Todos" if motor == "- -" else motor,
                       f"{ini}-{fin}", version or None, k[0], nom])
    ws.auto_filter.ref = ws.dimensions

    ws = wb.create_sheet("COMPONENTES (MÓDULO 1)")
    encabezado(ws, ["Paquete -> Tag", "Componente -> Tag", "Cantidad"], [14, 18, 10])
    n_comp = 0
    for k in sorted(kits, key=lambda k: codigo[k]):
        for s, (c, _) in sorted(kits[k][0].items()):
            ws.append([codigo[k], s, c])
            n_comp += 1

    if fotos is not None:
        ws = wb.create_sheet("FOTOS POR PIEZA")
        encabezado(ws, ["SKU", "¿TIENE FOTO?", "N.º DE FOTOS"] + imagenes,
                   [14, 12, 12] + [30] * MAX_FOTOS)
        for s in sorted({s for comps, _ in kits.values() for s in comps}):
            urls = fotos.get(s, [])[:MAX_FOTOS]
            ws.append([s, "Sí" if urls else "No", len(urls)] + urls
                      + [None] * (MAX_FOTOS - len(urls)))
        ws.auto_filter.ref = ws.dimensions

    ws = wb.create_sheet("RESUMEN")
    extra = ["KITS CON TODAS LAS FOTOS", "KITS SIN FOTO"] if fotos is not None else []
    encabezado(ws, ["LÍNEA", "KITS", "KITS A REVISAR"] + extra, [34, 10, 16, 26, 16])
    for linea, (n, r, t, z) in sorted(resumen.items(), key=lambda kv: -kv[1][0]):
        ws.append([linea, n, r] + ([t, z] if fotos is not None else []))
    tot = lambda i: sum(v[i] for v in resumen.values())
    ws.append(["TOTAL", len(kits), tot(1)] + ([tot(2), tot(3)] if fotos is not None else []))
    for c in ws[ws.max_row]:
        c.font = negrita

    wb.save(salida)
    return sum(len(v) for v in apl_por_kit.values()), n_comp, resumen


def main():
    if len(sys.argv) not in (3, 4):
        sys.exit(__doc__)
    filas, descartadas, a_mx = leer_master(sys.argv[1])
    print(f"Filas: {len(filas)} (descartadas {descartadas}); gemelos -MX: {len(a_mx)}")
    kits, codigo, aplica = generar(filas)
    fotos = None
    if len(sys.argv) == 4:
        fotos, res = cargar_fotos(sys.argv[3], filas, a_mx)
        piezas = {s for comps, _ in kits.values() for s in comps}
        print(f"Fotos: {res['skus_con_fotos']} SKU con foto en el archivo | piezas de kits "
              f"con foto: {len(piezas & set(fotos))} de {len(piezas)}")
    n_apl, n_comp, resumen = escribir(sys.argv[2], filas, kits, codigo, aplica, fotos)
    revisar = sum(v[1] for v in resumen.values())
    print(f"Kits: {len(kits)} | a revisar: {revisar} | aplicaciones: {n_apl} | componentes: {n_comp}")
    if fotos is not None:
        todas = sum(v[2] for v in resumen.values())
        ninguna = sum(v[3] for v in resumen.values())
        print(f"Kits con todas las fotos: {todas} | con algunas: {len(kits) - todas - ninguna} "
              f"| sin foto: {ninguna}")
    print("Validación: OK")


if __name__ == "__main__":
    main()
