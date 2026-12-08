"""Genera kits VAZLO automáticamente a partir del master unificado.

Uso (desde la raíz del repo):
    backend/.venv/bin/python -I kits-vazlo/generar_kits_vazlo.py \
        "kits-vazlo/MASTER VAZLO UNIFICADO.xlsx" "kits-vazlo/MASTER VAZLO CON KITS.xlsx"

Escribe además, junto a la salida, "KITS COMPONENTES VAZLO.xlsx" (una sola hoja
Paquete/Componente/Cantidad) que se puede subir tal cual al uploader de kits del Módulo 1.

La lógica completa está en LOGICA-KITS-VAZLO.md. Resumen:
  - Un kit = una RECETA (qué LINEAs y posiciones van juntas) llenada para un vehículo
    (MARCA + MODELO + CILINDRAJE + año) y una variante (AUT/STD, GASOLINA/DIESEL, 2WD/4WD).
  - Cada lugar de la receta debe resolverse con UN solo SKU. Si hay dos opciones que no
    se pueden distinguir, el caso va a KITS_REVISION: nunca se adivina.
  - El mismo juego de piezas en varios vehículos es UN solo KVZ.
"""
import os
import re
import sys
from collections import defaultdict

import openpyxl

# ----------------------------------------------------------------------------- recetas
DEL = {"DEL.", "DEL. DER.", "DEL. IZQ."}
TRAS = {"TRAS.", "TRAS. DER.", "TRAS. IZQ."}
DEL_INF = {"DEL. INF.", "DEL. INF. DER.", "DEL. INF. IZQ."}
EXT = {"EXT.", "EXT. DER.", "EXT. IZQ."}
INT = {"INT.", "INT. DER.", "INT. IZQ."}
QUINTA = {"QUINTA PUERTA", "QUINTA PUERTA - DER.", "QUINTA PUERTA - IZQ."}
CP_EXT = {"DEL. EXT.", "DEL. EXT. DER.", "DEL. EXT. IZQ."}
CP_INT = {"DEL. INT.", "DEL. INT. DER.", "DEL. INT. IZQ."}
TODAS = None  # cualquier posición


def slot(nombre, linea, posiciones, par, obligatorio=True, complementario=False):
    """par: una posición sin lado (p. ej. 'DEL.') cuenta 2 piezas (izquierda y derecha).
    complementario: piezas distintas en la misma posición se separan por tamaño (H)."""
    return dict(nombre=nombre, linea=linea, pos=posiciones, par=par,
                obligatorio=obligatorio, complementario=complementario)


AMORT_DEL = slot("Amortiguador delantero", "AMORTIGUADORES Y STRUTS", DEL, True)
AMORT_TRAS = slot("Amortiguador trasero", "AMORTIGUADORES Y STRUTS", TRAS, True)
ROTULA = slot("Rótula inferior", "RÓTULA", DEL_INF, True)
TERM_EXT = slot("Terminal exterior", "TERMINAL DIRECCIÓN", EXT, True)
TORN_DEL = slot("Tornillo estabilizador delantero", "TORNILLO ESTABILIZADOR", DEL, True)

RECETAS = [
    ("R01", "Soportes", "KIT SOPORTES MOTOR", [
        slot("Soportes de motor", "SOPORTE DE MOTOR", TODAS, False),
        slot("Soporte de torsión", "SOPORTE DE TORSION", TODAS, False, obligatorio=False)]),
    ("R02", "Soportes", "KIT SOPORTES MOTOR Y CAJA", [
        slot("Soportes de motor", "SOPORTE DE MOTOR", TODAS, False),
        slot("Soportes de transmisión", "SOPORTE DE TRANSMISION", TODAS, False)]),
    ("R03", "Amortiguadores", "PAR AMORTIGUADORES DEL", [AMORT_DEL]),
    ("R04", "Amortiguadores", "PAR AMORTIGUADORES TRAS", [AMORT_TRAS]),
    ("R05", "Amortiguadores", "KIT 4 AMORTIGUADORES", [AMORT_DEL, AMORT_TRAS]),
    ("R06", "Amortiguadores", "KIT AMORTIGUADOR BASE Y TOPE", [
        AMORT_DEL,
        slot("Base de amortiguador delantera", "BASE DE AMORTIGUADOR", DEL, True),
        # Los topes VKS ya son "kit: 2 cubrepolvos + 2 topes" -> 1 unidad, sin CUBRE POLVO.
        slot("Topes de rebote delanteros", "TOPES DE REBOTE AMORTIGUADOR", {"DEL."}, False)]),
    ("R07", "Amortiguadores", "PAR PISTONES QUINTA PUERTA", [
        slot("Amortiguador quinta puerta", "AMORTIGUADORES QUINTA PUERTA", QUINTA, True)]),
    ("R08", "Suspensión", "KIT SUSPENSION DELANTERA", [ROTULA, TERM_EXT, TORN_DEL]),
    ("R09", "Suspensión", "KIT SUSPENSION DELANTERA COMPLETA", [
        slot("Horquilla inferior", "HORQUILLA", DEL_INF, True), ROTULA, TERM_EXT, TORN_DEL]),
    ("R10", "Suspensión", "KIT TERMINALES DIRECCION", [
        TERM_EXT, slot("Terminal interior", "TERMINAL DIRECCIÓN", INT, True)]),
    ("R11", "Suspensión", "KIT BUJES HORQUILLA", [
        slot("Bujes de horquilla inferior", "BUJE DE HORQUILLA", DEL_INF, True,
             complementario=True)]),
    ("R12", "Suspensión", "KIT TORNILLOS Y GOMAS ESTABILIZADORA", [
        TORN_DEL, slot("Gomas barra estabilizadora delantera", "GOMAS BARRA ESTABILIZADORA",
                       DEL, True)]),
    ("R13", "Cubrepolvo", "KIT CUBREPOLVOS FLECHA DEL", [
        slot("Cubrepolvo exterior", "CUBRE POLVO", CP_EXT, True),
        slot("Cubrepolvo interior", "CUBRE POLVO", CP_INT, True)]),
    ("R14", "Cubrepolvo", "KIT HOMOCINETICA Y CUBREPOLVO", [
        slot("Junta homocinética lado rueda", "JUNTAS HOMOCINETICAS", {"RUEDA"}, False),
        slot("Cubrepolvo exterior", "CUBRE POLVO", CP_EXT, False)]),
]

# --------------------------------------------------------------------- normalización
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
    # "BUJES DE HORQUILLA" NO se une a "BUJE DE HORQUILLA": es otro producto (juego).
}
MOTOR_COMODIN = {"- -", "-", ""}
ENCABEZADOS = ["MARCA", "MODELO", "CILINDRAJE", "AÑOS", "POSICIÓN", "LINEA", "PRODUCTO",
               "DESCRIPCION", "Notas Esp", "Link imagen", "Precio", "Existencias"]

# Variantes que separan kits (ejes independientes). Una pieza sin el token sirve a todas.
EJES_VARIANTE = [
    ({"AUT", "AUTOMATIC", "AUTOMATICA", "AUTOMÁTICA"}, "AUT.",
     {"STD", "MANUAL", "ESTANDAR", "ESTÁNDAR"}, "STD."),
    ({"GASOLINA", "GAS"}, "GASOLINA", {"DIESEL", "DIÉSEL", "TDI"}, "DIESEL"),
    ({"2WD", "RWD", "FWD", "4X2"}, "2WD", {"4WD", "AWD", "4X4"}, "4WD"),
]
TAMANOS = ("CHICO", "MEDIO", "GRANDE", "PUNTA")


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


def etiqueta(v):
    return " ".join(x for x in v if x)


def lado(pos):
    return "DER" if "DER" in pos else ("IZQ" if "IZQ" in pos else "")


# ------------------------------------------------------------------------ lectura
def leer_master(ruta):
    wb = openpyxl.load_workbook(ruta, read_only=True, data_only=True)
    ws = wb.worksheets[0]
    it = ws.iter_rows(values_only=True)
    enc = [txt(x) for x in next(it)]
    ix = {k: enc.index(k) for k in ENCABEZADOS[:9] if k in enc}
    faltan = [k for k in ENCABEZADOS[:8] if k not in ix]
    if faltan:
        sys.exit(f"Faltan encabezados en la primera hoja: {faltan}")
    filas, descartadas = [], 0
    for r in it:
        g = lambda k: r[ix[k]] if k in ix and ix[k] < len(r) else None
        m = re.fullmatch(r"(\d{4})-(\d{4})", txt(g("AÑOS")))
        sku = sku_txt(g("PRODUCTO"))
        if not m or not sku or int(m[2]) < int(m[1]):
            descartadas += 1
            continue
        linea = txt(g("LINEA"))
        h = txt(g("DESCRIPCION"))
        filas.append(dict(marca=txt(g("MARCA")), modelo=txt(g("MODELO")),
                          motor=txt(g("CILINDRAJE")), ini=int(m[1]), fin=int(m[2]),
                          pos=txt(g("POSICIÓN")), linea=LINEA_CANONICA.get(linea, linea),
                          sku=sku, h=h, var=variante_de(h)))
    wb.close()
    # Gemelos -MX: misma pieza en dos versiones -> se usa la -MX (decisión de Mario).
    skus = {f["sku"] for f in filas}
    a_mx = {}
    for s in skus:
        base = re.sub(r"-?MX$", "", s)
        if base != s and base in skus:
            a_mx[base] = s
    for f in filas:
        f["sku"] = a_mx.get(f["sku"], f["sku"])
    return filas, descartadas, len(a_mx)


# ------------------------------------------------------------------------ motor
def llenar_slot(sl, sel, v):
    """Devuelve (componentes {sku: (cantidad, linea, [posiciones])}, problema|None)."""
    cand = [f for f in sel if f["linea"] == sl["linea"]
            and (sl["pos"] is None or f["pos"] in sl["pos"]) and compatible(f["var"], v)]
    if not cand:
        return None, None
    por_lugar = defaultdict(lambda: defaultdict(set))
    for f in cand:
        clave = f["pos"]
        if sl["complementario"]:
            tam = next((t for t in TAMANOS if t in f["h"].upper()), "")
            clave = f"{f['pos']}|{tam}"
        por_lugar[clave][f["sku"]].add(f["h"])
    ambiguos = {k: v for k, v in por_lugar.items() if len(v) > 1}
    if ambiguos:
        k, opc = sorted(ambiguos.items())[0]
        return None, (sl["nombre"], k.split("|")[0],
                      " | ".join(f"{s} ({'; '.join(sorted(h for h in hs if h)) or 's/nota'})"
                                 for s, hs in sorted(opc.items())),
                      "Varias piezas posibles para la misma posición")
    if sl["par"]:
        con_lado = {k for k in por_lugar if lado(k)}
        sin_lado = {k for k in por_lugar if not lado(k)}
        if con_lado and sin_lado:
            return None, (sl["nombre"], ", ".join(sorted(por_lugar)),
                          " | ".join(f"{k}: {next(iter(v))}" for k, v in sorted(por_lugar.items())),
                          "Posiciones mezcladas (con y sin lado)")
    comps = {}
    for k, skus in por_lugar.items():
        s = next(iter(skus))
        pos = k.split("|")[0]
        n = 2 if sl["par"] and not lado(pos) else 1
        cant, lin, posiciones = comps.get(s, (0, sl["linea"], []))
        comps[s] = (cant + n, lin, posiciones + [pos])
    return comps, None


def generar(filas):
    idx = defaultdict(list)
    for f in filas:
        for y in range(f["ini"], f["fin"] + 1):
            idx[(f["marca"], f["modelo"], y)].append(f)

    kits_def = {}                       # (receta, comps_tuple) -> comps detalle
    apariciones = defaultdict(set)      # (receta, comps_tuple, marca, modelo, motor, var) -> años
    revision = defaultdict(set)         # (receta, marca, modelo, motor, var, problema) -> años
    resumen = {r[0]: defaultdict(int) for r in RECETAS}

    for (marca, modelo, y), xs in sorted(idx.items()):
        motores = sorted({f["motor"] for f in xs if f["motor"] not in MOTOR_COMODIN}) or ["- -"]
        for motor in motores:
            sel = [f for f in xs if f["motor"] == motor or f["motor"] in MOTOR_COMODIN]
            for rid, _fam, _nombre, slots in RECETAS:
                oblig = [s for s in slots if s["obligatorio"]]
                if not all(any(f["linea"] == s["linea"] and (s["pos"] is None or f["pos"] in s["pos"])
                               for f in sel) for s in oblig):
                    continue
                resumen[rid]["cubiertos"] += 1
                lineas = {s["linea"] for s in slots}
                vars_ = sorted({f["var"] for f in sel if f["linea"] in lineas and any(f["var"])},
                               key=lambda t: tuple(x or "" for x in t)) or [(None, None, None)]
                resultados = defaultdict(list)   # comps_tuple -> [variantes]
                problemas = []
                for v in vars_:
                    comps, prob = {}, None
                    for s in slots:
                        c, p = llenar_slot(s, sel, v)
                        if p:
                            prob = p
                            break
                        if c is None:
                            if s["obligatorio"]:
                                prob = "NO_APLICA"
                                break
                            continue
                        for sku, (n, lin, pos) in c.items():
                            n0, _, pos0 = comps.get(sku, (0, lin, []))
                            comps[sku] = (n0 + n, lin, pos0 + pos)
                    if prob == "NO_APLICA":
                        continue
                    if prob:
                        problemas.append((v, prob))
                        continue
                    if sum(n for n, _, _ in comps.values()) < 2:
                        continue  # una sola pieza no es kit
                    clave = tuple(sorted((s, n) for s, (n, _, _) in comps.items()))
                    kits_def[(rid, clave)] = comps
                    resultados[clave].append(v)
                # Si ninguna pieza de la receta exige motor (casi toda SUSPENSION trae
                # '- -'), el kit sirve a todos los motores: se publica con CILINDRAJE '- -'
                # en vez de colgarlo de un motor concreto.
                exige_motor = any(f["motor"] not in MOTOR_COMODIN for f in sel
                                  if f["linea"] in lineas)
                motor_out = motor if exige_motor else "- -"
                if resultados:
                    resumen[rid]["armados"] += 1
                    unico = len(resultados) == 1
                    for clave, vs in resultados.items():
                        lab = "" if unico else " / ".join(sorted({etiqueta(v) for v in vs}))
                        apariciones[(rid, clave, marca, modelo, motor_out, lab)].add(y)
                elif problemas:
                    resumen[rid]["revision"] += 1
                for v, p in problemas:
                    revision[(rid, marca, modelo, motor_out, etiqueta(v)) + p].add(y)

    # Lo que ya cubre la fila "- -" (todos los motores) no se repite con motor concreto.
    for dic, pos_motor in ((apariciones, 4), (revision, 3)):
        for k in list(dic):
            if k[pos_motor] == "- -":
                continue
            general = k[:pos_motor] + ("- -",) + k[pos_motor + 1:]
            if general in dic:
                dic[k] -= dic[general]
                if not dic[k]:
                    del dic[k]

    # Numeración determinista KVZ-00001…
    orden = sorted(kits_def, key=lambda k: (k[0], k[1]))
    codigo = {k: f"KVZ-{i:05d}" for i, k in enumerate(orden, 1)}
    return kits_def, codigo, apariciones, revision, resumen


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


def describir(comps):
    partes = []
    for s, (n, lin, pos) in sorted(comps.items(), key=lambda kv: (kv[1][1], kv[0])):
        p = "/".join(dict.fromkeys(pos))
        partes.append(f"{s} {lin} {p} x{n}")
    return "; ".join(partes)


# ------------------------------------------------------------------------ escritura
def escribir(entrada, salida, filas, kits_def, codigo, apariciones, revision, resumen):
    nombre_receta = {r[0]: r[2] for r in RECETAS}
    familia = {r[0]: r[1] for r in RECETAS}

    filas_kits = []
    for (rid, clave, marca, modelo, motor, lab), anios in apariciones.items():
        k = codigo[(rid, clave)]
        desc = describir(kits_def[(rid, clave)])
        for ini, fin in rangos(anios):
            filas_kits.append([marca, modelo, motor, f"{ini}-{fin}", "-", nombre_receta[rid], k,
                               lab or None, desc, None, None, None])
    filas_kits.sort(key=lambda r: (r[0], r[1], r[2], r[3], r[6]))

    # Validación: cada componente existe en el master para ese vehículo, motor y año.
    existe = set()
    for f in filas:
        for y in range(f["ini"], f["fin"] + 1):
            existe.add((f["sku"], f["marca"], f["modelo"], f["motor"], y))
    errores = 0
    comps_de = {codigo[k]: v for k, v in kits_def.items()}
    for r in filas_kits:
        ini, fin = map(int, r[3].split("-"))
        for s in comps_de[r[6]]:
            for y in range(ini, fin + 1):
                if not any((s, r[0], r[1], m, y) in existe for m in (r[2], "- -", "-", "")):
                    errores += 1
    if errores:
        sys.exit(f"VALIDACIÓN FALLÓ: {errores} componentes sin compatibilidad en el master")

    comp_rows = []
    for k in sorted(kits_def, key=lambda k: codigo[k]):
        for s, (n, _l, _p) in sorted(kits_def[k].items()):
            comp_rows.append([codigo[k], s, n])

    rev_rows = []
    for (rid, marca, modelo, motor, var, pieza, pos, opciones, motivo), anios in revision.items():
        for ini, fin in rangos(anios):
            rev_rows.append([rid, nombre_receta[rid], marca, modelo, motor, f"{ini}-{fin}",
                             var or None, pieza, pos, opciones, motivo])
    rev_rows.sort(key=lambda r: (r[0], r[2], r[3], r[4], r[5]))

    kits_por_receta = defaultdict(int)
    filas_por_receta = defaultdict(int)
    for rid, _ in kits_def:
        kits_por_receta[rid] += 1
    for r in filas_kits:
        filas_por_receta[next(k for k, v in nombre_receta.items() if v == r[5])] += 1

    wb = openpyxl.load_workbook(entrada)
    for n in ("KITS", "KITS_COMPONENTES", "KITS_REVISION", "KITS_RESUMEN"):
        if n in wb.sheetnames:
            del wb[n]
    ws = wb.create_sheet("KITS")
    ws.append(ENCABEZADOS)
    for r in filas_kits:
        ws.append(r)
    ws = wb.create_sheet("KITS_COMPONENTES")
    ws.append(["Paquete -> Tag", "Componente -> Tag", "Cantidad"])
    for r in comp_rows:
        ws.append(r)
    ws = wb.create_sheet("KITS_REVISION")
    ws.append(["RECETA", "KIT", "MARCA", "MODELO", "CILINDRAJE", "AÑOS", "VARIANTE", "PIEZA",
               "POSICIÓN", "OPCIONES (SKU y nota H)", "MOTIVO"])
    for r in rev_rows:
        ws.append(r)
    ws = wb.create_sheet("KITS_RESUMEN")
    ws.append(["RECETA", "FAMILIA", "KIT", "VEHÍCULO-AÑO CON LAS PIEZAS", "ARMADOS",
               "A REVISIÓN", "% ARMADO", "KITS DISTINTOS (KVZ)", "FILAS EN KITS"])
    tot = defaultdict(int)
    for rid, fam, nom, _ in RECETAS:
        r = resumen[rid]
        pct = round(r["armados"] * 100 / r["cubiertos"]) if r["cubiertos"] else 0
        ws.append([rid, fam, nom, r["cubiertos"], r["armados"], r["revision"], pct,
                   kits_por_receta[rid], filas_por_receta[rid]])
        for k in ("cubiertos", "armados", "revision"):
            tot[k] += r[k]
    ws.append(["TOTAL", "", "", tot["cubiertos"], tot["armados"], tot["revision"], "",
               len(kits_def), len(filas_kits)])
    wb.save(salida)

    # Archivo aparte para el uploader de kits del Módulo 1 (lee sólo la 1a hoja).
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "KITS VAZLO"
    ws2.append(["Paquete -> Tag", "Componente -> Tag", "Cantidad"])
    for r in comp_rows:
        ws2.append(r)
    wb2.save(os.path.join(os.path.dirname(os.path.abspath(salida)), "KITS COMPONENTES VAZLO.xlsx"))

    return len(filas_kits), len(comp_rows), len(rev_rows), tot


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    entrada, salida = sys.argv[1], sys.argv[2]
    filas, descartadas, gemelos = leer_master(entrada)
    print(f"Filas leídas: {len(filas)} (descartadas por años/SKU inválidos: {descartadas}); "
          f"gemelos -MX unificados: {gemelos}")
    kits_def, codigo, apariciones, revision, resumen = generar(filas)
    n_kits, n_comp, n_rev, tot = escribir(entrada, salida, filas, kits_def, codigo,
                                          apariciones, revision, resumen)
    print(f"Kits distintos: {len(kits_def)} | filas KITS: {n_kits} | filas componentes: {n_comp} "
          f"| filas revisión: {n_rev}")
    for rid, fam, nom, _ in RECETAS:
        r = resumen[rid]
        print(f"  {rid} {nom:40} cubiertos {r['cubiertos']:6} armados {r['armados']:6} "
              f"revisión {r['revision']:6}")
    print("Validación de compatibilidades: OK")


if __name__ == "__main__":
    main()
