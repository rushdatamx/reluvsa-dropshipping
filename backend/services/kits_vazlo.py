"""Kits VAZLO dentro del portal (Publicaciones masivas + Módulo 1).

Contrato completo: docs/kits-vazlo-portal.md. Regla de los kits (APROBADA por RELUVSA el
2026-12-11, NO se rediseña): kits-vazlo/LOGICA-KITS-VAZLO.md.

    Kit = MARCA + MODELO + AÑO + CILINDRAJE + LÍNEA -> todas las piezas que salen
    (igual que el buscador de vazloautoparts.com), separado por versión AUT/STD,
    GASOLINA/DIESEL, 2WD/4WD; la misma pieza en los dos lados es un par.

La lógica de armado es una copia fiel de ``kits-vazlo/generar_kits_vazlo.py`` (el script
queda como referencia). ``test_kits_vazlo_portal.py`` exige que ambos den las mismas
cifras con el master real. Lo nuevo de este módulo:

- 🔴 **Códigos KVZ permanentes** (tabla ``kits_vazlo_codigos``): el código va ligado a la
  FIRMA del kit (línea + piezas × cantidad). El script numeraba por orden en cada corrida
  y quitar un SKU del master renumeraba del 28% al 94% de los kits: en ML y en
  ``kit_componentes`` eso cambiaría las piezas de un kit ya publicado sin que nadie lo
  note. Un código nunca se reutiliza.
- Filas de publicación (una por kit × auto × rango de años) y la hoja "Kits por revisar".
- Carga de ``kit_componentes`` con el proveedor VAZLO para el Módulo 1.
"""
import re
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import openpyxl

from services.generador_plantilla import (ALIAS_PRODUCTO_VAZLO, MAX_DESCRIPCION, MAX_TITULO,
                                          FilaPublicacion, _sin_acentos)
from services.parser_catalogo import _normalizar, _numero_positivo, _stock_entero, _texto
from services.precio_publicacion import ParametrosPrecio, calcular_precio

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
# Líneas que van una por rueda: una posición sin lado = izquierda + derecha = 2 piezas.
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
TAMANOS = ("CHICO", "MEDIO", "GRANDE", "PUNTA")
MAX_FOTOS = 10
COLUMNAS_MASTER = {"marca": "MARCA", "modelo": "MODELO", "cilindraje": "CILINDRAJE",
                   "anos": "AÑOS", "posicion": "POSICIÓN", "linea": "LINEA",
                   "producto": "PRODUCTO", "descripcion": "DESCRIPCION"}
MARCA_KITS = "VAZLO"
# Costo y stock por pieza (2026-12-22, pedido de Gaby): opcionales en el encabezado, pero un
# kit sólo se crea si TODAS sus piezas traen costo y stock utilizables.
COLUMNAS_DATOS = {"precio": ("precio",), "stock": ("existencias", "stock")}
SIN_COSTO, SIN_STOCK = "Sin costo (Precio)", "Sin stock (Existencias)"


# --- Lectura y armado (copia fiel del script aprobado) ------------------------

def _sku_txt(v) -> str:
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return _texto(v).strip()


def variante_de(h):
    tokens = set(re.split(r"[^A-ZÁÉÍÓÚÑ0-9]+", h.upper()))
    out = []
    for a, la, b, lb in EJES_VARIANTE:
        ta, tb = bool(tokens & a), bool(tokens & b)
        out.append(la if ta and not tb else (lb if tb and not ta else None))
    return tuple(out)


def _compatible(v, w):
    return all(a is None or b is None or a == b for a, b in zip(v, w))


def _tiene_lado(pos):
    return "DER" in pos or "IZQ" in pos


def leer_master(ruta, con_datos=False):
    """Primera pestaña del master VAZLO -> (filas, descartadas, {base: sku-MX}).

    Encabezados por nombre normalizado (como el lector del portal), no por posición.
    Con ``con_datos=True`` agrega un 4º valor: ``{sku original: {"costo", "stock",
    "motivos"}}`` leído de Precio (K, costo sin IVA) y Existencias (L). El armado de los
    kits NO usa estos datos (la regla aprobada no cambia).
    """
    try:
        wb = openpyxl.load_workbook(ruta, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError("No pude leer el master VAZLO como Excel.") from exc
    try:
        it = wb.worksheets[0].iter_rows(values_only=True)
        enc = [_normalizar(x) for x in (next(it, None) or ())]
        faltan = [nombre for clave, nombre in COLUMNAS_MASTER.items() if clave not in enc]
        if faltan:
            raise ValueError("Para armar los kits, el master VAZLO debe traer en la primera "
                             "pestaña los encabezados: " + ", ".join(faltan) + ".")
        ix = {k: enc.index(k) for k in COLUMNAS_MASTER}
        ix_datos = {k: next((enc.index(a) for a in alias if a in enc), None)
                    for k, alias in COLUMNAS_DATOS.items()}
        crudos = defaultdict(lambda: {"costos": [], "stocks": []})
        filas, descartadas = [], 0
        for r in it:
            def g(k):
                return r[ix[k]] if ix[k] < len(r) else None
            if not any(v is not None and _texto(v).strip() for v in r):
                continue
            if con_datos:
                sku_d = _sku_txt(g("producto"))
                if sku_d:
                    for k, lista in (("precio", "costos"), ("stock", "stocks")):
                        i = ix_datos[k]
                        crudos[sku_d][lista].append(r[i] if i is not None and i < len(r) else None)
            m = re.fullmatch(r"(\d{4})-(\d{4})", _texto(g("anos")).strip())
            sku = _sku_txt(g("producto"))
            if not m or not sku or int(m[2]) < int(m[1]):
                descartadas += 1
                continue
            linea, h = _texto(g("linea")).strip(), _texto(g("descripcion")).strip()
            filas.append(dict(marca=_texto(g("marca")).strip(), modelo=_texto(g("modelo")).strip(),
                              motor=_texto(g("cilindraje")).strip(), ini=int(m[1]), fin=int(m[2]),
                              pos=_texto(g("posicion")).strip(),
                              linea=LINEA_CANONICA.get(linea, linea),
                              sku=sku, h=h, var=variante_de(h)))
    finally:
        wb.close()
    # Gemelos -MX (misma pieza, mismas compatibilidades): se usa el -MX, que es el que
    # factura VAZLO (factura FMX0092818: '7872-MX').
    skus = {f["sku"] for f in filas}
    a_mx = {}
    for s in skus:
        base = re.sub(r"-?MX$", "", s)
        if base != s and base in skus:
            a_mx[base] = s
    for f in filas:
        f["sku"] = a_mx.get(f["sku"], f["sku"])
    if con_datos:
        return filas, descartadas, a_mx, {s: _dato_pieza(c) for s, c in crudos.items()}
    return filas, descartadas, a_mx


def _dato_pieza(crudo) -> dict:
    """Costo y stock de un SKU a partir de todas sus filas del master.

    Mismo criterio que las piezas sueltas VAZLO (parser_catalogo._leer_master_vazlo):
    vacío, inválido o distinto entre filas = sin dato, con su motivo.
    """
    motivos = []
    costos = [None if _texto(v).strip() == "" else (_numero_positivo(v) or "invalido")
              for v in crudo["costos"]]
    distintos = set(costos)
    costo = None
    if distintos <= {None}:
        motivos.append(SIN_COSTO)
    elif len(distintos) == 1 and "invalido" not in distintos:
        costo = next(iter(distintos))
    else:
        motivos.append("Precio vacío, inválido o distinto entre filas del SKU")

    stocks = [_stock_entero(v) for v in crudo["stocks"]]
    con_motivo = [m for _, m in stocks if m]
    stock = None
    if len(con_motivo) == len(stocks) and set(con_motivo) <= {"Stock vacío"}:
        motivos.append(SIN_STOCK)
    elif con_motivo:
        motivos.append(next((m for m in con_motivo if m != "Stock vacío"),
                            "Existencias vacías en algunas filas del SKU"))
    elif len({v for v, _ in stocks}) > 1:
        motivos.append("Stock diferente dentro del SKU")
    else:
        stock = stocks[0][0]
    return {"costo": costo, "stock": stock, "motivos": motivos}


def _completo(d) -> bool:
    return bool(d) and d["costo"] is not None and d["stock"] is not None


def datos_de_pieza(sku, datos_piezas, a_mx, inverso=None) -> Optional[dict]:
    """Costo y stock de una pieza del kit; si los suyos están incompletos, los de su gemela
    (``X`` <-> ``X-MX``: misma pieza, decisión de Mario 2026-12-22). Sin dato completo
    devuelve lo que haya (para reportar el motivo) o ``None``."""
    if inverso is None:
        inverso = {mx: b for b, mx in a_mx.items()}
    propio = datos_piezas.get(sku)
    if _completo(propio):
        return propio
    gemela = datos_piezas.get(inverso.get(sku) or a_mx.get(sku, ""))
    return gemela if _completo(gemela) else (propio or gemela)


def filtrar_kits_con_datos(kits, datos_piezas, a_mx):
    """-> (kits_ok, valores {key: (costo_kit, stock_kit)}, excluidos [(key, sku, motivo)]).

    🔴 Si a UNA pieza le falta costo o stock, el kit NO se crea (decisión de Mario
    2026-12-22): un precio sin una pieza saldría barato. costo_kit = Σ costo × cantidad;
    stock_kit = min(stock // cantidad) = kits armables (un 0 sí es dato real).
    """
    inverso = {mx: b for b, mx in a_mx.items()}
    kits_ok, valores, excluidos = {}, {}, []
    for key, (comps, alt) in kits.items():
        costo, stock, falta = 0.0, None, None
        for sku, (cant, _) in comps.items():
            d = datos_de_pieza(sku, datos_piezas, a_mx, inverso)
            if not _completo(d):
                motivos = (d or {}).get("motivos") or [SIN_COSTO, SIN_STOCK]
                falta = (sku, "; ".join(motivos))
                break
            costo += d["costo"] * cant
            armables = d["stock"] // cant
            stock = armables if stock is None else min(stock, armables)
        if falta:
            excluidos.append((key,) + falta)
            continue
        kits_ok[key] = (comps, alt)
        valores[key] = (round(costo, 2), stock)
    return kits_ok, valores, excluidos


def _armar(sel, linea):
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
        n = 2 if linea in LINEAS_POR_RUEDA and not _tiene_lado(pos) else 1
        if len(skus) > 1:
            alternativas.append(f"{pos}: " + " / ".join(
                f"{s}" + (f" ({'; '.join(sorted(h for h in hs if h))})" if any(hs) else "")
                for s, hs in sorted(skus.items())))
        for s in skus:
            c, ps = comps.get(s, (0, []))
            comps[s] = (c + n, ps + [pos])
    return comps, alternativas


def generar(filas):
    """-> (kits {(linea, clave): (comps, alternativas)}, aplica {(linea, clave, marca,
    modelo, motor, version): {años}}). Misma lógica que el script aprobado."""
    idx = defaultdict(list)
    for f in filas:
        for y in range(f["ini"], f["fin"] + 1):
            idx[(f["marca"], f["modelo"], y, f["linea"])].append(f)

    kits = {}
    aplica = defaultdict(set)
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
                parte = [f for f in sel if _compatible(f["var"], v)]
                comps, alt = _armar(parte, linea)
                if sum(c for c, _ in comps.values()) < 2:
                    continue  # una sola pieza no es kit
                clave = tuple(sorted((s, c) for s, (c, _) in comps.items()))
                kits[(linea, clave)] = (comps, alt)
                resultados[clave].add(" ".join(x for x in v if x))
            sin_etiqueta = versiones == [(None, None, None)] or (
                len(resultados) == 1 and len(versiones) > 1
                and len(next(iter(resultados.values()))) == len(versiones))
            for clave, vs in resultados.items():
                version = "" if sin_etiqueta else " / ".join(sorted(vs))
                aplica[(linea, clave, marca, modelo, motor_out, version)].add(y)
    for k in list(aplica):
        if k[4] != "- -":
            gen = k[:4] + ("- -",) + k[5:]
            if gen in aplica:
                aplica[k] -= aplica[gen]
                if not aplica[k]:
                    del aplica[k]
    return kits, aplica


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


def fotos_por_pieza(galerias, skus, a_mx):
    """{sku: [urls]} desde ``leer_imagenes_vazlo``; si la pieza no tiene foto con su
    nombre se usa la de su gemelo (con o sin -MX): es la misma pieza."""
    gemelo = {mx: base for base, mx in a_mx.items()}
    gemelo.update(a_mx)
    fotos = {}
    for s in skus:
        urls = galerias.get(s.upper()) or galerias.get(gemelo.get(s, "").upper()) or []
        urls = [u for u in urls if u]
        if urls:
            fotos[s] = urls
    return fotos


# --- Códigos KVZ permanentes ---------------------------------------------------

def firma(kit_key) -> str:
    """La identidad del kit: línea + piezas × cantidad, ordenadas."""
    linea, clave = kit_key
    return linea + "|" + ",".join(f"{s}x{c}" for s, c in clave)


def _numero(codigo: str) -> int:
    m = re.fullmatch(r"KVZ-(\d+)", codigo or "")
    return int(m.group(1)) if m else 0


def codigos_existentes(conn) -> Dict[str, str]:
    return {r["firma"]: r["codigo"] for r in conn.execute(
        "SELECT firma, codigo FROM kits_vazlo_codigos")}


def asignar_codigos(conn, kits) -> Dict[tuple, str]:
    """{kit_key: 'KVZ-#####'}; persiste los nuevos. 🔴 Una firma conocida conserva su
    código y un código nunca se reutiliza.

    Tabla vacía -> se numera en el orden del script aprobado (línea, piezas), así el
    primer alta reproduce los códigos del Excel que vio RELUVSA si el master es el mismo.
    Después, cada firma nueva recibe MAX + 1 en ese mismo orden.
    El llamador maneja la transacción (``get_db`` hace commit/rollback).
    """
    if not conn.in_transaction:
        # Toma el candado de escritura ANTES de leer el MAX: dos generaciones a la vez
        # no pueden repartir el mismo número.
        conn.execute("BEGIN IMMEDIATE")
    existentes = codigos_existentes(conn)
    siguiente = max((_numero(c) for c in existentes.values()), default=0) + 1
    ahora = datetime.now().isoformat(timespec="seconds")
    resultado = {}
    for key in sorted(kits, key=lambda k: (k[0], k[1])):
        f = firma(key)
        codigo = existentes.get(f)
        if codigo is None:
            codigo = f"KVZ-{siguiente:05d}"
            siguiente += 1
            conn.execute("INSERT INTO kits_vazlo_codigos (firma, codigo, linea, creado_en) "
                         "VALUES (?, ?, ?, ?)", (f, codigo, key[0], ahora))
            existentes[f] = codigo
        resultado[key] = codigo
    return resultado


def codigos_provisionales(conn, kits) -> Dict[tuple, str]:
    """Igual que ``asignar_codigos`` pero SIN escribir (para /analizar)."""
    existentes = codigos_existentes(conn)
    siguiente = max((_numero(c) for c in existentes.values()), default=0) + 1
    resultado = {}
    for key in sorted(kits, key=lambda k: (k[0], k[1])):
        codigo = existentes.get(firma(key))
        if codigo is None:
            codigo = f"KVZ-{siguiente:05d}"
            siguiente += 1
        resultado[key] = codigo
    return resultado


# --- Módulo 1 -----------------------------------------------------------------

def cargar_componentes(conn, kits, codigos, proveedor_id) -> int:
    """Upsert de kit -> piezas en ``kit_componentes`` con el proveedor VAZLO.

    Código de pieza tal cual del master (las gemelas, con -MX: así factura VAZLO).
    Un código KVZ nunca cambia de piezas (va ligado a la firma), así que el upsert
    sólo agrega o confirma; no hay relaciones viejas que limpiar.
    """
    n = 0
    for key, (comps, _alt) in kits.items():
        kit_sku = codigos[key].upper()
        for sku, (cantidad, _pos) in comps.items():
            conn.execute(
                """INSERT INTO kit_componentes (kit_sku, componente_codigo, cantidad, proveedor_id)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT DO UPDATE SET cantidad = excluded.cantidad""",
                (kit_sku, sku, cantidad, proveedor_id))
            n += 1
    return n


# --- Publicaciones ---------------------------------------------------------------

def _vehiculo(marca, modelo, motor, anios, version, con_marca=True):
    partes = ([marca] if con_marca else []) + [modelo]
    if motor not in MOTOR_COMODIN:
        partes.append(motor)
    partes.append(anios)
    if version:
        partes.append(version)
    return " ".join(p for p in partes if p)


def titulo_kit(linea, comps, marca, modelo, motor, anios, version, permitir_exceso=False):
    """`KIT|PAR|JUEGO <LÍNEA> para <MARCA MODELO MOTOR AÑOS> <VERSIÓN>` -> sin marca ->
    alias de línea. ≤ 60, nunca se recorta modelo, motor, años ni versión."""
    nombre = nombre_kit(linea, comps)
    tipo = nombre.split()[0].title()
    alias = ALIAS_PRODUCTO_VAZLO.get(_sin_acentos(linea), linea)
    intentos = [f"{nombre} para {_vehiculo(marca, modelo, motor, anios, version)}",
                f"{nombre} para {_vehiculo(marca, modelo, motor, anios, version, False)}",
                f"{tipo} {alias} para {_vehiculo(marca, modelo, motor, anios, version, False)}"]
    ultimo = ""
    for t in intentos:
        t = re.sub(r"\s+", " ", t).strip()
        ultimo = t
        if len(t) <= MAX_TITULO:
            return t
    return ultimo if permitir_exceso else None


def piezas_en_orden(comps):
    """[(sku, cantidad, 'DEL. IZQ. / DEL. DER.')] en el orden del kit (por posición).

    Fuente única de «Incluye:» en la descripción, de la pestaña «Componentes de kits» y de
    la columna COMPONENTES de «Kits por revisar»: las tres deben decir lo mismo.
    """
    return [(s, c, " / ".join(dict.fromkeys(p for p in ps if p)))
            for s, (c, ps) in sorted(comps.items(), key=lambda kv: kv[1][1])]


def texto_pieza(sku, cantidad, posicion) -> str:
    return f"{cantidad} × {sku} ({posicion})" if posicion else f"{cantidad} × {sku}"


HOJAS_KITS = ("Publicaciones", "Títulos por corregir", "Kits por revisar")


def filas_componentes(kits, codigos, ubicaciones) -> List[dict]:
    """Una fila por pieza de cada kit que quedó en el archivo (pestaña «Componentes de
    kits», pedido de Gaby 2026-12-17).

    ``ubicaciones`` = {codigo KVZ: {hojas}}; un kit que no quedó en ninguna hoja (filtro por
    línea o «solo faltantes») no aparece. Ordenadas por KVZ y por el orden de las piezas.
    """
    por_codigo = {codigos[k]: k for k in kits if k in codigos}
    out = []
    for codigo in sorted(ubicaciones):
        key = por_codigo.get(codigo)
        if key is None:
            continue
        linea = key[0]
        comps = kits[key][0]
        hoja = " / ".join(h for h in HOJAS_KITS if h in ubicaciones[codigo])
        for sku, cantidad, posicion in piezas_en_orden(comps):
            out.append({"kit": codigo, "nombre": nombre_kit(linea, comps), "linea": linea,
                        "pieza": sku, "cantidad": int(cantidad), "posicion": posicion,
                        "hoja": hoja})
    return out


def describir_kit(linea, comps, autos, descripcion_base=""):
    cabeza = [nombre_kit(linea, comps), "", f"Marca: {MARCA_KITS}", "", "Incluye:"]
    for s, c, posicion in piezas_en_orden(comps):
        cabeza.append(texto_pieza(s, c, posicion))
    pie = ["", descripcion_base.strip()] if descripcion_base else []

    def armar(lista, faltan):
        partes = list(cabeza)
        if lista:
            partes += ["", "Compatibilidades:"] + lista
        if faltan:
            partes.append(f"…y {faltan} compatibilidades más")
        return "\n".join(str(x).strip() for x in partes + pie)

    texto = armar(autos, 0)
    if len(texto) <= MAX_DESCRIPCION:
        return texto
    usados = []
    for a in autos:
        if len(armar(usados + [a], len(autos) - len(usados) - 1)) > MAX_DESCRIPCION:
            break
        usados.append(a)
    return armar(usados, len(autos) - len(usados))


class ResultadoKits:
    def __init__(self):
        self.filas: List[FilaPublicacion] = []
        self.titulos_por_corregir: List[dict] = []
        self.por_revisar: List[Tuple[FilaPublicacion, str]] = []
        self.deduplicadas = 0
        self.por_linea: Dict[str, dict] = {}


def filas_publicacion(kits, aplica, codigos, fotos=None, lineas=None,
                      descripcion_base="", valores=None, params_precio=None) -> ResultadoKits:
    """Una fila por kit × auto × rango de años.

    - Kits con ``¿REVISAR?`` (alternativas en una posición) van a ``por_revisar`` con su
      detalle: NUNCA a Publicaciones (el kit trae las dos opciones; el cliente recibiría
      piezas de más).
    - Título > 60 -> ``titulos_por_corregir`` (mismo contrato que los otros masters).
    - Precio = ``calcular_precio(costo_kit, línea, params_precio)`` (la fórmula de todos los
      proveedores) y stock = kits armables, desde ``valores`` (``filtrar_kits_con_datos``).
      Sin ``valores`` (llamadas antiguas) quedan ``None``: celdas vacías, nunca 0.
    """
    fotos = fotos or {}
    valores = valores or {}
    params_precio = params_precio or ParametrosPrecio()
    elegidas = {l.strip().upper() for l in lineas} if lineas else None
    autos_por_kit = defaultdict(list)
    for (linea, clave, marca, modelo, motor, version), anios in aplica.items():
        if (linea, clave) not in kits:
            continue  # kit no creado (le falta costo o stock a alguna pieza)
        for ini, fin in rangos(anios):
            autos_por_kit[(linea, clave)].append((marca, modelo, motor, ini, fin, version))
    res = ResultadoKits()
    vistos = set()
    for key in sorted(autos_por_kit, key=lambda k: codigos[k]):
        linea = key[0]
        if elegidas is not None and linea.upper() not in elegidas:
            continue
        comps, alt = kits[key]
        sku = codigos[key]
        autos = sorted(autos_por_kit[key])
        textos = [_vehiculo(m, mo, mt, str(i) if i == f else f"{i}-{f}", v) for m, mo, mt, i, f, v in autos]
        descripcion = describir_kit(linea, comps, textos, descripcion_base)
        orden = [s for s, _ in sorted(comps.items(), key=lambda kv: kv[1][1])]
        galeria = galeria_kit(orden, fotos)
        costo_kit, stock_kit = valores.get(key, (None, None))
        precio_kit = calcular_precio(costo_kit, linea, params_precio) if costo_kit is not None else None
        stats = res.por_linea.setdefault(linea, {"linea": linea, "kits": 0, "kits_por_revisar": 0,
                                                 "publicaciones": 0, "titulos_por_corregir": 0})
        stats["kits"] += 1
        if alt:
            stats["kits_por_revisar"] += 1
        for marca, modelo, motor, ini, fin, version in autos:
            anios = str(ini) if ini == fin else f"{ini}/{fin}"
            titulo = titulo_kit(linea, comps, marca, modelo, motor, anios, version)
            candidato = titulo or titulo_kit(linea, comps, marca, modelo, motor, anios, version, True)
            fila = FilaPublicacion(candidato, sku, linea, precio_kit, descripcion, f"{ini}-{fin}", False,
                                   list(galeria), None, stock=stock_kit, marca=MARCA_KITS)
            if alt:
                detalle = "\n".join(alt) + ("" if titulo else "\nTítulo excede 60 caracteres")
                res.por_revisar.append((fila, detalle))
                continue
            if titulo is None:
                stats["titulos_por_corregir"] += 1
                res.titulos_por_corregir.append({
                    "titulo_candidato": candidato, "caracteres": len(candidato),
                    "limite": MAX_TITULO, "sku": sku, "proveedor": "VAZLO", "fila_origen": None,
                    "compatibilidad": _vehiculo(marca, modelo, motor, "", version).strip(),
                    "anio": anios, "clave": sku, "armadora": marca, "modelo": modelo,
                    "inicio": ini, "fin": fin, "motivo": "Título excede 60 caracteres",
                    "fila_publicacion": fila})
                continue
            par = (sku.upper(), " ".join(_sin_acentos(titulo).split()))
            if par in vistos:
                res.deduplicadas += 1
                continue
            vistos.add(par)
            stats["publicaciones"] += 1
            res.filas.append(fila)
    return res


def resumen_fotos(kits, fotos) -> dict:
    todas = algunas = ninguna = 0
    for comps, _ in kits.values():
        con = sum(1 for s in comps if s in fotos)
        if con == len(comps):
            todas += 1
        elif con:
            algunas += 1
        else:
            ninguna += 1
    piezas = {s for comps, _ in kits.values() for s in comps}
    return {"kits_con_todas": todas, "kits_con_algunas": algunas, "kits_sin_foto": ninguna,
            "piezas": len(piezas), "piezas_con_foto": len(piezas & set(fotos))}


def proveedor_id_vazlo(conn) -> Optional[int]:
    r = conn.execute("SELECT id FROM proveedores WHERE UPPER(codigo_bodega) = 'VAZLO'").fetchone()
    return r["id"] if r else None
