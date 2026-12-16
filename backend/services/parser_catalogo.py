"""Lectura de catálogos de Publicaciones Masivas y cruce con ML.

Los masters CAUPLAS y KG tienen lectores independientes. CAUPLAS se detecta
primero por encabezados para que su estructura nunca caiga en el parser KG.
"""
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Set, Tuple

import openpyxl

from services.perfiles_catalogo import PerfilCatalogo

COL_ATT_SELLER_SKU, COL_TITULO = 16, 1
MASTER_HOJA = "BD_Catalogo"
MASTER_HEADERS = ("Armadora", "Modelo", "Motor", "Producto", "Año", "Inicio", "Fin",
                  "Clave", "Especificaciones", "Características", "Guía de Compradores",
                  "OEM", "Imagen 1", "Imagen 2", "Imagen 3", "Imagen 4", "Imagen 5")
MASTER_ANCLAS = ("Armadora", "Modelo", "Producto", "Clave", "Inicio", "Fin")
MASTER_HEADERS_COSTO = ("Gran Mayoreo", "Precio")
STOCK_HEADER = "stock"

CAUPLAS_HEADERS = (
    "armadora", "modelo", "cilindrada", "uso", "especificaciones", "fecha",
    "inicio", "fin", "cauplas", "alto", "largo", "diametro1", "diametro2",
    "continental", "dayco", "gates", "keepongreen", "meisterzats", "tepeyac",
    "oe", "Precio",
)
CAUPLAS_ANCLAS = ("armadora", "modelo", "uso", "fecha", "cauplas", "oe", "Precio")
CAUPLAS_EQUIVALENCIAS = (
    ("Continental", "continental"), ("Dayco", "dayco"), ("Gates", "gates"),
    ("KeepOnGreen", "keepongreen"), ("Meisterzats", "meisterzats"),
    ("Tepeyac", "tepeyac"),
)

KIMS_HEADERS = (
    "original", "alterna_1", "alterna_2", "alterna_3", "alterna_4",
    "armadora", "modelo", "version", "Año Inicio", "Año final", "motor",
    "combustible", "comentarios", "posicion_1", "posicion_2", "posicion_3",
    "posicion_4", "descripcion", "cantidad", "marca", "sistema", "PRECIO",
    "FOTO 1", "FOTO 2", "FOTO 3", "FOTO 4",
)
KIMS_ANCLAS = ("original", "armadora", "modelo", "descripcion", "cantidad", "marca", "sistema", "PRECIO")

GONHER_HEADERS = (
    "Producto", "Línea", "Código Actual", "Filtro", "Marca", "Modelo", "Motor", "Año",
    "Tipo", "Rosca", "Altura cm", "Ø Ext. cm", "Ø Int. cm", "Largo. cm", "Ancho. cm",
    "OEM 1", "OEM 2", "Parte FRAM", "Parte Interfill", "Precio",
)
GONHER_ANCLAS = ("Producto", "Línea", "Código Actual", "Filtro", "Marca", "Modelo", "Año", "Precio")
GONHER_PLACEHOLDERS = {"", "^^", "- na -", "n/a", "na", "nd", "-"}
AG_HEADERS = ("Producto", "Código", "SYD", "GROB", "KYB", "BOGE", "VAZLO", "Marca",
              "Aplicación", "Desde", "Hasta", "Posición", "Distribuidor", "stock")
AG_ANCLAS = ("Producto", "Código", "Aplicación", "Desde", "Hasta", "Distribuidor", "stock")
AG_EQUIVALENCIAS = ("SYD", "GROB", "KYB", "BOGE", "VAZLO")
AG_COMBO_ALIASES = {
    "codigo": ("codigo", "código", "codigo combo", "código combo", "sku"),
    "producto": ("producto",), "aplicacion": ("aplicacion", "aplicación"),
    "posicion": ("posicion", "posición"),
    "desde": ("ano desde", "año desde", "desde", "ano inicio", "año inicio", "inicio"),
    "hasta": ("ano hasta", "año hasta", "hasta", "ano fin", "año fin", "ano final", "año final", "fin"),
    "stock": ("stock",), "precio": ("precio",),
}


def _texto(val) -> str:
    if val is None: return ""
    if isinstance(val, float) and val.is_integer(): return str(int(val))
    return re.sub(r"\s+", " ", str(val).strip())


def _normalizar(val) -> str:
    txt = unicodedata.normalize("NFD", _texto(val).casefold())
    return " ".join("".join(c for c in txt if unicodedata.category(c) != "Mn").split())


def normalizar_titulo(val) -> str:
    # Los títulos históricos usan ``P/``; tratarlo igual que el conector nuevo
    # ``para`` evita reproponer una publicación sólo por el cambio de formato.
    texto = re.sub(r"\bp\s*/\s*", "para ", _texto(val), flags=re.IGNORECASE)
    return _normalizar(texto)


_PALABRAS_TITULO_IGNORABLES = {"de", "del", "la", "el", "para", "por", "p",
                               "con", "sintetico", "sintetica", "gonher"}


def _tokens_semanticos(valor):
    texto = _normalizar(valor)
    return [t for t in re.split(r"[^a-z0-9]+", texto) if t]


def _contiene_frase(titulo, valor, ignorables=()):
    esperados = [t for t in _tokens_semanticos(valor) if t not in ignorables]
    presentes = set(_tokens_semanticos(titulo))
    return bool(esperados) and all(t in presentes for t in esperados)


def _anios_en_titulo(titulo):
    """Devuelve años explícitos, expandiendo rangos como 2018-2020."""
    texto = _normalizar(titulo)
    encontrados = []
    for inicio, fin in re.findall(r"(?<!\d)((?:19|20)\d{2})\s*(?:-|a|al|/|–)\s*((?:19|20)\d{2})(?!\d)", texto):
        a, b = int(inicio), int(fin)
        if a <= b:
            encontrados.extend(range(a, b + 1))
    ocupados = set(encontrados)
    for anio in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", texto):
        ocupados.add(int(anio))
    return ocupados


def _motor_en_titulo(titulo):
    texto = _normalizar(titulo)
    cilindradas = {m.replace(",", ".") for m in re.findall(r"\b\d+(?:[.,]\d+)?\s*l\b", texto)}
    arquitecturas = {m.replace(" ", "") for m in re.findall(r"\b(?:l|v|h|i|b|w)\s*\d{1,2}\b", texto)}
    return cilindradas, arquitecturas


def _titulo_cubre_gonher(titulo, compat) -> bool:
    """Cruce semántico conservador para una compatibilidad anual GONHER.

    No intenta adivinar campos ausentes: exige producto, marca, modelo, motor
    identificable y año. La única tolerancia histórica es omitir ``P/``,
    palabras de enlace, ``GONHER`` y la arquitectura L4/V6 cuando sí aparece
    la cilindrada.
    """
    titulo_normalizado = _normalizar(titulo)
    anio = compat.get("inicio")
    if not isinstance(anio, int) or anio not in _anios_en_titulo(titulo):
        return False
    if not _contiene_frase(titulo_normalizado, compat.get("producto", ""), _PALABRAS_TITULO_IGNORABLES):
        return False
    for campo in ("armadora", "modelo"):
        valor = compat.get(campo, "")
        if not valor or not _contiene_frase(titulo_normalizado, valor):
            return False

    cilindradas, arquitecturas = _motor_en_titulo(titulo)
    motor = _normalizar(compat.get("motor", ""))
    esperadas_cil = {m.replace(",", ".") for m in re.findall(r"\b\d+(?:[.,]\d+)?\s*l\b", motor)}
    esperadas_arq = {m.replace(" ", "") for m in re.findall(r"\b(?:l|v|h|i|b|w)\s*\d{1,2}\b", motor)}
    if esperadas_cil and not esperadas_cil.issubset(cilindradas):
        return False
    if not esperadas_cil and esperadas_arq and not esperadas_arq.issubset(arquitecturas):
        return False
    # Si el histórico sí escribió una arquitectura, no permitimos que contradiga
    # la del catálogo; pero su ausencia es válida en títulos antiguos.
    if esperadas_arq and arquitecturas and not esperadas_arq.intersection(arquitecturas):
        return False
    return True


# AG sólo usa estas abreviaturas controladas al construir títulos. Expandirlas
# antes del cruce permite reconocer un histórico generado por el portal sin
# relajar los campos que identifican la compatibilidad.
_ABREVIATURAS_AG = {
    "amort": "amortiguador", "del": "delantero", "tras": "trasero",
    "izq": "izquierdo", "der": "derecho",
}


def _normalizar_titulo_ag(valor) -> str:
    texto = _normalizar(valor)
    for corto, completo in _ABREVIATURAS_AG.items():
        texto = re.sub(rf"\b{corto}\b", completo, texto)
    return texto


def _aplicacion_ag_en_titulo(titulo, aplicacion) -> bool:
    """Acepta sólo la omisión conocida de notas parentéticas del título AG."""
    aplicacion = re.sub(
        r"\s+(?:19|20)\d{2}(?:\s*[-–/a]\s*(?:(?:19|20)\d{2}|\d{2}))?\s*$",
        "", str(aplicacion or ""), flags=re.IGNORECASE,
    ).strip()
    esperado = _normalizar(aplicacion)
    if _contiene_frase(titulo, esperado):
        return True
    sin_parentesis = re.sub(r"\s*\([^)]*\)", "", str(aplicacion or "")).strip()
    return bool(sin_parentesis and sin_parentesis != str(aplicacion or "").strip()
                and _contiene_frase(titulo, _normalizar(sin_parentesis)))


def _titulo_cubre_ag(titulo, compat) -> bool:
    """Cruce semántico estricto para una compatibilidad anual de ARGENPARTS.

    Un rango histórico cubre sus años únicamente si SKU (filtrado por el
    llamador), producto, posición, marca, aplicación y año siguen siendo
    identificables. Un campo vacío o ambiguo deja la variante pendiente.
    """
    anios = compat.get("anios_cubiertos") or [compat.get("inicio")]
    anios_titulo = _anios_en_titulo(titulo)
    if not anios or any(not isinstance(anio, int) for anio in anios) or not set(anios).issubset(anios_titulo):
        return False
    titulo_normalizado = _normalizar_titulo_ag(titulo)
    producto = compat.get("producto", "")
    if compat.get("tipo_ag") == "combos":
        return bool(producto and compat.get("aplicacion") and
                    _contiene_frase(titulo_normalizado, _normalizar_titulo_ag(producto)) and
                    _aplicacion_ag_en_titulo(titulo_normalizado, compat.get("aplicacion", "")))
    posicion = compat.get("posicion", "")
    marca = compat.get("marca", "")
    aplicacion = compat.get("aplicacion", "")
    if not all((producto, posicion, marca, aplicacion)):
        return False
    if not _contiene_frase(titulo_normalizado, _normalizar_titulo_ag(producto)):
        return False
    if not _contiene_frase(titulo_normalizado, _normalizar_titulo_ag(posicion)):
        return False
    posicion_titulo = set(_tokens_semanticos(titulo_normalizado))
    posicion_esperada = set(_tokens_semanticos(_normalizar_titulo_ag(posicion)))
    if (("izquierdo" in posicion_titulo and "izquierdo" not in posicion_esperada) or
        ("derecho" in posicion_titulo and "derecho" not in posicion_esperada) or
        ("delantero" in posicion_titulo and "delantero" not in posicion_esperada) or
        ("trasero" in posicion_titulo and "trasero" not in posicion_esperada)):
        return False
    if not _contiene_frase(titulo_normalizado, marca):
        return False
    return _aplicacion_ag_en_titulo(titulo_normalizado, aplicacion)


def _firma_compatibilidad_ag(compat):
    campos = ("producto", "aplicacion") if compat.get("tipo_ag") == "combos" else ("producto", "posicion", "marca", "aplicacion")
    return tuple(_normalizar_titulo_ag(compat.get(campo, "")) for campo in campos)


@dataclass
class ResultadoCatalogo:
    piezas: List[Dict]
    formato: str
    filas_master: int
    compatibilidades_validas: int
    compatibilidades_invalidas: int = 0
    duplicados_descartados: int = 0
    precio_presente: bool = True
    sku_sin_precio: int = 0
    sku_precio_inconsistente: int = 0
    errores: List[Dict] = field(default_factory=list)
    sku_unicos_master: int = 0
    universales: int = 0


def _error(fila, valores, motivo):
    return {"fila": fila, "clave": _texto(valores.get("clave")),
            "armadora": _texto(valores.get("armadora")), "modelo": _texto(valores.get("modelo")),
            "anio": _texto(valores.get("anio")), "inicio": _texto(valores.get("inicio")),
            "fin": _texto(valores.get("fin")), "motivo": motivo}


def _stock_entero(valor):
    """Valida el inventario que llega desde Excel sin convertir decimales.

    openpyxl entrega 10.0 como ``float``; ése sí representa el entero 10.
    En cambio 10.5, texto y celdas vacías no pueden convertirse en inventario.
    """
    if valor is None or (isinstance(valor, str) and not valor.strip()):
        return None, "Stock vacío"
    if isinstance(valor, bool):
        return None, "Stock debe ser un entero mayor o igual a cero"
    if isinstance(valor, int):
        numero = valor
    elif isinstance(valor, float):
        if not valor.is_integer():
            return None, "Stock debe ser un entero mayor o igual a cero"
        numero = int(valor)
    else:
        texto = _texto(valor)
        if not re.fullmatch(r"[+-]?\d+", texto):
            return None, "Stock debe ser un entero mayor o igual a cero"
        numero = int(texto)
    if numero < 0:
        return None, "Stock debe ser un entero mayor o igual a cero"
    return numero, None


def _stocks_por_sku(registros, crear_error):
    """Devuelve ``SKU -> stock`` y deja fuera cualquier SKU inconsistente."""
    stocks, excluidos = {}, set()
    for sku, filas in registros.items():
        invalidas = [r for r in filas if r["motivo"]]
        if invalidas:
            excluidos.add(sku)
            for registro in invalidas:
                crear_error(registro, registro["motivo"])
            continue
        stock = filas[0]["stock"]
        distinta = next((r for r in filas[1:] if r["stock"] != stock), None)
        if distinta:
            excluidos.add(sku)
            crear_error(distinta, "Stock diferente dentro del SKU")
            continue
        stocks[sku] = stock
    return stocks, excluidos


def _anio_entero(valor):
    if isinstance(valor, bool): return None
    if isinstance(valor, int): return valor
    if isinstance(valor, float) and valor.is_integer(): return int(valor)
    txt = _texto(valor)
    return int(txt) if re.fullmatch(r"\d{4}", txt) else None


def _producto_canonico(valor) -> str:
    conectores = {"de", "del", "con", "c/bomba"}
    return " ".join(p.lower() if p.lower() in conectores else p.capitalize()
                    for p in _texto(valor).split())


def _headers_master(ws):
    valores = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    mapa = {_normalizar(v): i for i, v in enumerate(valores) if _texto(v)}
    encabezado_costo = next((h for h in MASTER_HEADERS_COSTO if _normalizar(h) in mapa), None)
    return all(_normalizar(h) in mapa for h in MASTER_HEADERS), mapa, encabezado_costo


def _parece_master(ws) -> bool:
    """Distingue un master incompleto de un catálogo legado.

    Cuatro de las seis columnas de identidad son suficientes para no interpretar
    accidentalmente Modelo como la línea de producto del formato anterior.
    """
    _, columnas, _ = _headers_master(ws)
    return sum(_normalizar(h) in columnas for h in MASTER_ANCLAS) >= 4


def _hoja_master(wb):
    # El nombre canónico sigue ganando cuando existe. La estructura permite que
    # el proveedor renombre la hoja sin cambiar el formato del archivo.
    canonica = wb[MASTER_HOJA] if MASTER_HOJA in wb.sheetnames else None
    if canonica is not None and _headers_master(canonica)[0]:
        return canonica
    completas = [ws for ws in wb.worksheets if _headers_master(ws)[0]]
    if completas:
        return completas[0]
    if canonica is not None:
        return canonica
    incompletas = [ws for ws in wb.worksheets if _parece_master(ws)]
    return incompletas[0] if incompletas else None


def _headers_cauplas(ws):
    valores = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    mapa = {_normalizar(v): i for i, v in enumerate(valores) if _texto(v)}
    return all(_normalizar(h) in mapa for h in CAUPLAS_HEADERS), mapa


def _parece_cauplas(ws) -> bool:
    _, columnas = _headers_cauplas(ws)
    return sum(_normalizar(h) in columnas for h in CAUPLAS_ANCLAS) >= 5


def _hoja_cauplas(wb):
    completas = [ws for ws in wb.worksheets if _headers_cauplas(ws)[0]]
    if completas:
        return completas[0]
    incompletas = [ws for ws in wb.worksheets if _parece_cauplas(ws)]
    return incompletas[0] if incompletas else None


def _headers_kims(ws):
    valores = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    mapa = {_normalizar(v): i for i, v in enumerate(valores) if _texto(v)}
    return all(_normalizar(h) in mapa for h in KIMS_HEADERS), mapa


def _headers_gonher(ws):
    valores = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    ocurrencias = {}
    for i, valor in enumerate(valores):
        if _texto(valor):
            ocurrencias.setdefault(_normalizar(valor), []).append(i)
    completo = all(_normalizar(h) in ocurrencias for h in GONHER_HEADERS)
    completo = completo and len(ocurrencias.get(_normalizar("Ø Int. cm"), [])) >= 2
    return completo, ocurrencias


def _parece_gonher(ws):
    _, columnas = _headers_gonher(ws)
    return sum(_normalizar(h) in columnas for h in GONHER_ANCLAS) >= 5


def _hoja_gonher(wb):
    canonica = wb["Gonher"] if "Gonher" in wb.sheetnames else None
    if canonica is not None and _headers_gonher(canonica)[0]:
        return canonica
    completas = [ws for ws in wb.worksheets if ws.title not in {"Hoja1", "GC"} and _headers_gonher(ws)[0]]
    if completas:
        return completas[0]
    if canonica is not None and _parece_gonher(canonica):
        return canonica
    incompletas = [ws for ws in wb.worksheets if ws.title not in {"Hoja1", "GC"} and _parece_gonher(ws)]
    return incompletas[0] if incompletas else None


def _parece_kims(ws):
    _, columnas = _headers_kims(ws)
    return sum(_normalizar(h) in columnas for h in KIMS_ANCLAS) >= 6


def _hoja_kims(wb):
    completas = [ws for ws in wb.worksheets if _headers_kims(ws)[0]]
    if completas:
        return completas[0]
    incompletas = [ws for ws in wb.worksheets if _parece_kims(ws)]
    return incompletas[0] if incompletas else None


def _numero_positivo(valor):
    if isinstance(valor, bool):
        return None
    try:
        numero = float(valor)
    except (TypeError, ValueError):
        return None
    return numero if numero > 0 else None


def _headers_ag(ws):
    valores = [c.value for c in next(ws.iter_rows(min_row=1, max_row=1))]
    mapa = {_normalizar(v): i for i, v in enumerate(valores) if _texto(v)}
    return all(_normalizar(h) in mapa for h in AG_HEADERS), mapa


def _parece_ag(ws):
    _, columnas = _headers_ag(ws)
    return sum(_normalizar(h) in columnas for h in AG_ANCLAS) >= 5


def _hoja_ag(wb):
    combos = [ws for ws in wb.worksheets if _fila_header_ag_combos(ws)]
    if combos:
        return combos[0]
    completas = [ws for ws in wb.worksheets if _headers_ag(ws)[0]]
    return completas[0] if completas else next((ws for ws in wb.worksheets if _parece_ag(ws)), None)


def _mapa_headers(ws, fila=1):
    valores = next(ws.iter_rows(min_row=fila, max_row=fila, values_only=True), ())
    return {_normalizar(v): i for i, v in enumerate(valores) if _texto(v)}


def _fila_header_ag_combos(ws):
    """Encuentra el encabezado del master aun si hay título/notas arriba."""
    for fila in range(1, min(ws.max_row, 15) + 1):
        cols = _mapa_headers(ws, fila)
        requeridos = (k for k in AG_COMBO_ALIASES if k != "posicion")
        presentes = sum(any(_normalizar(alias) in cols for alias in AG_COMBO_ALIASES[k])
                        for k in requeridos)
        if presentes == len(AG_COMBO_ALIASES) - 1:
            return fila
    return None


def _parece_ag_combos(ws):
    return _fila_header_ag_combos(ws) is not None


def _leer_master_ag_combos(ws):
    fila_header = _fila_header_ag_combos(ws)
    cols = _mapa_headers(ws, fila_header) if fila_header else {}
    idx = {k: next((cols[_normalizar(n)] for n in names if _normalizar(n) in cols), None)
           for k, names in AG_COMBO_ALIASES.items()}
    faltan = [k for k, i in idx.items() if i is None and k != "posicion"]
    if faltan:
        raise ValueError("El master de combos AG requiere: " + ", ".join(faltan))
    componentes = [i for nombre, i in cols.items() if re.fullmatch(r"componente(?:\s*\d+)?", nombre)]
    grupos, errores, filas_master = {}, [], 0
    for n, fila in enumerate(ws.iter_rows(min_row=(fila_header or 1) + 1, values_only=True),
                               (fila_header or 1) + 1):
        if not any(_texto(v) for v in fila): continue
        filas_master += 1
        val = lambda k: fila[idx[k]] if idx[k] < len(fila) else None
        sku, producto = _texto(val("codigo")), _texto(val("producto"))
        reg = {"fila": n, "clave": sku, "producto": producto, "inicio_raw": val("desde"), "fin_raw": val("hasta")}
        grupo = grupos.setdefault(sku.upper(), {"registros": [], "sku": sku, "producto": producto})
        grupo["registros"].append((n, fila, reg))
    piezas, validas, invalidas, duplicados, sin_precio, inconsistentes = [], 0, 0, 0, 0, 0
    for sku, grupo in grupos.items():
        regs = grupo["registros"]; first = regs[0][2]
        def err(msg, r=first): errores.append(_error(r["fila"], {"clave": r["clave"], "modelo": r.get("aplicacion"), "inicio": r["inicio_raw"], "fin": r["fin_raw"]}, msg))
        if not sku or not grupo["producto"]: err("Falta Código o Producto"); continue
        stocks_raw = [row[idx["stock"]] if idx["stock"] < len(row) else None for _, row, _ in regs]
        stocks_parseados = [_stock_entero(v) for v in stocks_raw]
        stocks = [valor for valor, _ in stocks_parseados]
        costos_raw = [row[idx["precio"]] if idx["precio"] < len(row) else None for _, row, _ in regs]
        costos = [_numero_positivo(v) for v in costos_raw]
        invalido = False
        if any(valor is None for valor in stocks):
            motivo = ("Stock vacío dentro del SKU" if any(v is None or (isinstance(v, str) and not v.strip()) for v in stocks_raw)
                      else "Stock inválido dentro del SKU")
            err(motivo); invalido = True
        elif len(set(stocks)) != 1:
            err("Stock diferente dentro del SKU"); invalido = True
        if any(valor is None for valor in costos):
            sin_precio += 1
            motivo = ("Precio vacío dentro del SKU" if any(v is None or (isinstance(v, str) and not v.strip()) for v in costos_raw)
                      else "Precio inválido dentro del SKU")
            err(motivo); invalido = True
        elif len(set(costos)) != 1:
            inconsistentes += 1
            err("Precio diferente dentro del SKU"); invalido = True
        if invalido:
            continue
        pieza = {"clave": grupo["sku"], "linea": grupo["producto"], "producto": grupo["producto"], "formato": "master_ag", "tipo_ag": "combos", "stock": stocks[0], "costo": costos[0], "componentes": [], "compatibilidades": [], "equivalencias": {}, "filas_origen": [r[0] for r in regs]}
        visto_comp, visto_compat = set(), set()
        for n, fila, reg in regs:
            for i in componentes:
                comp = _texto(fila[i] if i < len(fila) else None)
                if comp and _normalizar(comp) not in visto_comp: visto_comp.add(_normalizar(comp)); pieza["componentes"].append(comp)
            aplicacion = _texto(fila[idx["aplicacion"]] if idx["aplicacion"] < len(fila) else None)
            inicio = _anio_entero(reg["inicio_raw"]); fin = _anio_entero(reg["fin_raw"])
            if not aplicacion or inicio is None or fin is None or not (1900 <= inicio <= fin <= 2100):
                invalidas += 1; reg["aplicacion"] = aplicacion; err("Aplicación vacía o años inválidos", reg); continue
            posicion = _texto(fila[idx["posicion"]] if idx.get("posicion") is not None and idx["posicion"] < len(fila) else None)
            firma = (_normalizar(aplicacion), _normalizar(posicion), inicio, fin)
            if firma in visto_compat: duplicados += 1; continue
            visto_compat.add(firma); validas += 1
            pieza["compatibilidades"].append({"aplicacion": aplicacion, "posicion": posicion, "inicio": inicio, "fin": fin, "fila": n})
        if pieza["compatibilidades"]: piezas.append(pieza)
    return ResultadoCatalogo(piezas, "master_ag", filas_master, validas, invalidas, duplicados, True, sin_precio, inconsistentes, errores, len(grupos))


def _leer_master_ag(ws) -> ResultadoCatalogo:
    if _parece_ag_combos(ws):
        return _leer_master_ag_combos(ws)
    valido, columnas = _headers_ag(ws)
    if not valido:
        faltan = [h for h in AG_HEADERS if _normalizar(h) not in columnas]
        raise ValueError("El master AG requiere los encabezados: " + ", ".join(faltan))

    def val(fila, nombre):
        i = columnas[_normalizar(nombre)]
        return fila[i] if i < len(fila) else None

    grupos, filas_master, observados = {}, 0, set()
    for numero, fila in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if not any(_texto(x) for x in fila):
            continue
        filas_master += 1
        sku = _texto(val(fila, "Código"))
        if sku: observados.add(sku.upper())
        grupos.setdefault(sku.upper(), []).append({
            "fila": numero, "clave": sku, "producto": _texto(val(fila, "Producto")),
            "marca": _texto(val(fila, "Marca")), "aplicacion": _texto(val(fila, "Aplicación")),
            "posicion": _texto(val(fila, "Posición")), "inicio_raw": val(fila, "Desde"),
            "fin_raw": val(fila, "Hasta"), "stock_raw": val(fila, "stock"),
            "costo_raw": val(fila, "Distribuidor"),
            "equivalencias": {marca: _texto(val(fila, marca)) for marca in AG_EQUIVALENCIAS},
        })

    piezas, errores, validas, invalidas, duplicados = [], [], 0, 0, 0
    sin_precio = inconsistentes = 0
    for sku, filas in grupos.items():
        primera = filas[0]
        def err(motivo, registro=primera):
            errores.append(_error(registro["fila"], {"clave": registro["clave"],
                "armadora": registro["marca"], "modelo": registro["aplicacion"],
                "inicio": registro["inicio_raw"], "fin": registro["fin_raw"]}, motivo))
        if not sku or not primera["producto"]:
            err("Falta Código o Producto"); continue
        stocks = [_stock_entero(f["stock_raw"])[0] for f in filas]
        if any(s is None for s in stocks):
            err("Stock vacío o inválido dentro del SKU", next(f for f, s in zip(filas, stocks) if s is None)); continue
        if len(set(stocks)) != 1:
            err("Stock diferente dentro del SKU"); continue
        costos = [_numero_positivo(f["costo_raw"]) for f in filas]
        if any(c is None for c in costos) or len(set(costos)) != 1:
            if any(c is None for c in costos): sin_precio += 1; err("Costo Distribuidor inválido o vacío")
            else: inconsistentes += 1; err("Costo Distribuidor diferente dentro del SKU")
            continue
        pieza = {"clave": primera["clave"], "linea": primera["producto"], "producto": primera["producto"],
            "formato": "master_ag", "stock": stocks[0], "costo": costos[0],
            "compatibilidades": [], "equivalencias": {m: [] for m in AG_EQUIVALENCIAS},
            "filas_origen": [f["fila"] for f in filas]}
        vistos = set()
        for f in filas:
            inicio, fin = _anio_entero(f["inicio_raw"]), _anio_entero(f["fin_raw"])
            if inicio is None or fin is None or not (1900 <= inicio <= 2100 and 1900 <= fin <= 2100) or inicio > fin:
                invalidas += 1; err("Años inválidos, faltantes o invertidos", f); continue
            firma = (_normalizar(f["aplicacion"]), _normalizar(f["marca"]), _normalizar(f["posicion"]), inicio, fin)
            if firma in vistos:
                duplicados += 1; continue
            vistos.add(firma); validas += 1
            pieza["compatibilidades"].append({"aplicacion": f["aplicacion"], "marca": f["marca"],
                "posicion": f["posicion"], "inicio": inicio, "fin": fin, "fila": f["fila"]})
            for marca, codigo in f["equivalencias"].items():
                if codigo and _normalizar(codigo) not in {_normalizar(x) for x in pieza["equivalencias"][marca]}:
                    pieza["equivalencias"][marca].append(codigo)
        if pieza["compatibilidades"]: piezas.append(pieza)
    return ResultadoCatalogo(piezas, "master_ag", filas_master, validas, invalidas, duplicados,
        True, sin_precio, inconsistentes, errores, len(observados))


def _leer_master_difrisa(ws) -> ResultadoCatalogo:
    """Lee los dos formatos conocidos de la primera hoja del master DIFIRSA."""
    headers = [_normalizar(c.value) for c in ws[1]]
    nuevo = (len(headers) >= 18 and headers[0] == "producto" and
             headers[1] in {"armadora", "marca"} and headers[2] in {"automovil", "automóvil", "modelo"} and
             headers[3] in {"cilindros", "cilindro"} and headers[4] == "litros" and
             headers[5] in {"ano", "año", "anio"} and headers[7] == "engine fil")
    anterior = (len(headers) >= 18 and headers[0] == "producto" and
                headers[1] == "armadora" and headers[2] == "modelo" and
                headers[3] == "motor" and headers[4] in {"inicio", "ano inicio", "año inicio"} and
                headers[5] in {"fin", "ano final", "año final"} and headers[7] == "engine fil")
    if not nuevo and not anterior:
        raise ValueError("Encabezados DIFIRSA no reconocidos: se esperaba Producto, compatibilidad y Engine Fil en H.")
    grupos, errores, validas, invalidas = {}, [], 0, 0
    filas_master = sku_observados = 0
    for n, row in enumerate(ws.iter_rows(min_row=2, max_col=18, values_only=True), 2):
        if not any(_texto(v) for v in row):
            continue
        filas_master += 1
        producto, sku = _texto(row[0]), _texto(row[7])
        if sku:
            sku_observados += 1
        if not sku or not producto:
            errores.append(_error(n, {"clave": sku, "modelo": producto}, "Falta Engine Fil o Producto"))
            continue
        if nuevo:
            cilindros, litros = _texto(row[3]), _texto(row[4])
            motor = " ".join(x for x in (cilindros, litros if litros.upper().endswith("L") else (litros + "L" if litros else "")) if x)
            raw_anios = _texto(row[5])
            rango = re.fullmatch(r"\s*(\d{4})\s*[-–—]\s*(\d{4})\s*", raw_anios)
            inicio_raw, fin_raw = (rango.group(1), rango.group(2)) if rango else (row[5], row[5])
        else:
            motor, inicio_raw, fin_raw = _texto(row[3]), row[4], row[5]
        compat = {"armadora": _texto(row[1]), "modelo": _texto(row[2]), "motor": motor,
                  "inicio_raw": inicio_raw, "fin_raw": fin_raw, "producto": producto, "fila": n}
        tiene_compat = all((compat["armadora"], compat["modelo"], compat["motor"], compat["inicio_raw"], compat["fin_raw"]))
        grupo = grupos.setdefault(sku.upper(), {"clave": sku, "producto": producto, "linea": producto,
            "formato": "master_difrisa", "compatibilidades": [], "equivalencias": [], "oems": [],
            "filas_origen": [], "precios": [], "stocks": []})
        grupo["filas_origen"].append(n)
        if tiene_compat:
            inicio, fin = _anio_entero(compat["inicio_raw"]), _anio_entero(compat["fin_raw"])
            if inicio is not None and fin is not None and 1900 <= inicio <= fin <= 2100:
                grupo["compatibilidades"].append({**compat, "inicio": inicio, "fin": fin})
                validas += 1
            else:
                invalidas += 1
                errores.append(_error(n, {"clave": sku, **compat}, "Años de compatibilidad inválidos"))
        else:
            invalidas += 1
            errores.append(_error(n, {"clave": sku, **compat}, "Compatibilidad incompleta (columnas B:F)"))
        precio = _numero_positivo(row[16])
        if precio is not None: grupo["precios"].append(precio)
        stock_raw = row[17]
        if stock_raw not in (None, ""):
            try: grupo["stocks"].append(int(float(str(stock_raw).strip())))
            except (TypeError, ValueError): pass
        for value in row[8:15]:
            _agregar_unico(grupo["equivalencias"], _texto(value))
        _agregar_unico(grupo["oems"], _texto(row[15]))
    piezas, sin_precio = [], 0
    for p in grupos.values():
        precios_raw = p.pop("precios")
        stocks = p.pop("stocks")
        p["stock"] = stocks[0] if len(stocks) == len(p["filas_origen"]) and len(set(stocks)) == 1 else None
        precios = set(precios_raw)
        p["costo"] = next(iter(precios)) if len(precios_raw) == len(p["filas_origen"]) and len(precios) == 1 else None
        # Precio inválido en cualquier fila impide asignar un precio engañoso.
        n_filas = len(p["filas_origen"])
        if len(precios_raw) != n_filas or len(precios) != 1:
            p["costo"] = None
            sin_precio += 1
            errores.append(_error(p["filas_origen"][0], {"clave": p["clave"]}, "Precio inválido o inconsistente"))
        if p["compatibilidades"]:
            piezas.append(p)
    return ResultadoCatalogo(piezas, "master_difrisa", filas_master, validas, invalidas,
                             precio_presente=True, sku_sin_precio=sin_precio, errores=errores,
                             sku_unicos_master=len(grupos))


VAZLO_OBLIGATORIOS = {"marca": "MARCA", "modelo": "MODELO", "cilindraje": "CILINDRAJE",
                      "anos": "AÑOS", "posicion": "POSICIÓN", "linea": "LINEA",
                      "producto": "PRODUCTO"}
VAZLO_OPCIONALES = {"descripcion": ("descripcion",), "notas": ("notas esp", "notas"),
                    "precio": ("precio",), "stock": ("existencias", "stock")}


def _parece_vazlo(ws) -> bool:
    """Huella del master VAZLO: sus 7 encabezados obligatorios en la fila 1."""
    headers = {_normalizar(c) for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())}
    return set(VAZLO_OBLIGATORIOS) <= headers


def _motor_vazlo(valor) -> str:
    """Normaliza CILINDRAJE del master VAZLO sin inventar datos.

    'L4 2' -> 'L4 2.0L' · 'V6 3.5' -> 'V6 3.5L' · '- -' -> '' · 'V6 -' -> 'V6'
    '- 2.5' -> '2.5L' · '- ELECTRIC' -> 'Eléctrico'. Lo demás pasa tal cual.
    """
    texto = _texto(valor)
    partes = texto.split(" ", 1)
    arq = partes[0] if partes and partes[0] != "-" else ""
    resto = partes[1].strip() if len(partes) > 1 else ""
    if not texto or texto.strip("- ") == "":
        return ""
    if resto.upper().startswith("ELECTRIC"):
        return " ".join(x for x in (arq, "Eléctrico") if x)
    if resto in ("", "-"):
        return arq
    if re.fullmatch(r"\d+(?:\.\d+)?", resto):
        litros = resto if "." in resto else resto + ".0"
        return " ".join(x for x in (arq, litros + "L") if x)
    return texto


def _leer_master_vazlo(ws) -> ResultadoCatalogo:
    """Lee la PRIMERA pestaña del master VAZLO (una fila por compatibilidad).

    Columnas por encabezado: A–G obligatorias; DESCRIPCION (H), Notas Esp (I),
    Precio (K) y Existencias (L) opcionales. La columna de imágenes se ignora.
    """
    headers = [_normalizar(c) for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())]
    idx = {}
    for clave in VAZLO_OBLIGATORIOS:
        if clave in headers:
            idx[clave] = headers.index(clave)
    faltan = [nombre for clave, nombre in VAZLO_OBLIGATORIOS.items() if clave not in idx]
    if faltan:
        raise ValueError("El master VAZLO no trae en la primera pestaña los encabezados: "
                         + ", ".join(faltan) + ".")
    for clave, alias in VAZLO_OPCIONALES.items():
        idx[clave] = next((headers.index(a) for a in alias if a in headers), None)

    def celda(row, clave):
        i = idx.get(clave)
        return row[i] if i is not None and i < len(row) else None

    grupos, errores, registros_stock = {}, [], {}
    filas_master = validas = invalidas = duplicados = 0
    stock_presente = False
    for n, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
        if not any(_texto(v) for v in row):
            continue
        filas_master += 1
        sku, linea = _texto(celda(row, "producto")), _texto(celda(row, "linea"))
        compat_err = {"clave": sku, "armadora": celda(row, "marca"), "modelo": celda(row, "modelo"),
                      "anio": celda(row, "anos")}
        if not sku or not linea:
            invalidas += 1
            errores.append(_error(n, compat_err, "Falta PRODUCTO (SKU) o LINEA"))
            continue
        clave = sku.upper()
        grupo = grupos.setdefault(clave, {
            "clave": sku, "producto": linea, "linea": linea, "lineas": [],
            "formato": "master_vazlo", "compatibilidades": [], "especificaciones": [],
            "filas_origen": [], "precios": [], "_vistos": {},
        })
        grupo["filas_origen"].append(n)
        _agregar_unico(grupo["especificaciones"], _texto(celda(row, "notas")))
        precio_raw = celda(row, "precio")
        if _texto(precio_raw) == "":
            grupo["precios"].append(None)
        else:
            numero = _numero_positivo(precio_raw)
            grupo["precios"].append(numero if numero is not None else "invalido")
        stock_raw = celda(row, "stock")
        if _texto(stock_raw):
            stock_presente = True
        stock, motivo = _stock_entero(stock_raw)
        registros_stock.setdefault(clave, []).append({"fila": n, "clave": sku, "stock": stock, "motivo": motivo})

        armadora, modelo = _texto(celda(row, "marca")), _texto(celda(row, "modelo"))
        rango = re.fullmatch(r"\s*(\d{4})\s*-\s*(\d{4})\s*", _texto(celda(row, "anos")))
        inicio, fin = (int(rango.group(1)), int(rango.group(2))) if rango else (None, None)
        if not armadora or not modelo:
            invalidas += 1
            errores.append(_error(n, compat_err, "Compatibilidad incompleta (MARCA/MODELO)"))
            continue
        if inicio is None or not (1900 <= inicio <= fin <= 2100):
            invalidas += 1
            errores.append(_error(n, compat_err, "Años de compatibilidad inválidos"))
            continue
        posicion = _texto(celda(row, "posicion"))
        if posicion.strip("- ") == "":
            posicion = ""
        compat = {"armadora": armadora, "modelo": modelo, "motor": _motor_vazlo(celda(row, "cilindraje")),
                  "posicion": posicion, "producto": linea, "linea": linea,
                  "inicio": inicio, "fin": fin, "fila": n, "notas": []}
        llave = tuple(_normalizar(compat[k]) for k in ("armadora", "modelo", "motor", "posicion", "producto")) + (inicio, fin)
        nota = _texto(celda(row, "descripcion"))
        existente = grupo["_vistos"].get(llave)
        if existente is not None:
            # Misma compatibilidad que sólo cambia en H (p.ej. AUTOMATIC/MANUAL):
            # una publicación; la nota se conserva para la descripción.
            duplicados += 1
            _agregar_unico(existente["notas"], nota)
            continue
        _agregar_unico(compat["notas"], nota)
        # Sólo cuentan las líneas con compatibilidad publicable: así el filtro
        # por Producto no muestra líneas que no generan nada.
        if not grupo["lineas"]:
            grupo["producto"] = grupo["linea"] = linea
        _agregar_unico(grupo["lineas"], linea)
        grupo["_vistos"][llave] = compat
        grupo["compatibilidades"].append(compat)
        validas += 1

    # Stock opcional (decisión de Mario): si NINGUNA celda trae dato, el stock
    # queda vacío para captura manual (como GONHER). Si trae algo, aplica la
    # misma validación estricta que KG/CAUPLAS.
    excluidos = set()
    stocks = {}
    if stock_presente:
        stocks, excluidos = _stocks_por_sku(
            registros_stock, lambda r, motivo: errores.append(_error(r["fila"], {"clave": r["clave"]}, motivo)))

    precio_presente = any(v is not None for g in grupos.values() for v in g["precios"])
    piezas, sin_precio, inconsistentes = [], 0, 0
    for clave, p in grupos.items():
        p.pop("_vistos")
        precios_raw = p.pop("precios")
        p["stock"] = stocks.get(clave) if stock_presente else None
        p["costo"] = None
        if precio_presente:
            distintos = {v for v in precios_raw if v is not None}
            if len(distintos) == 1 and "invalido" not in distintos and all(v is not None for v in precios_raw):
                p["costo"] = next(iter(distintos))
            else:
                sin_precio += 1
                if len(distintos - {"invalido"}) > 1:
                    inconsistentes += 1
                motivo = ("Precio vacío: se publica sin precio" if not distintos else
                          "Precio inválido o inconsistente: se publica sin precio")
                errores.append(_error(p["filas_origen"][0], {"clave": p["clave"]}, motivo))
        if clave in excluidos or not p["compatibilidades"]:
            continue
        piezas.append(p)
    return ResultadoCatalogo(piezas, "master_vazlo", filas_master, validas, invalidas,
                             duplicados_descartados=duplicados, precio_presente=precio_presente,
                             sku_sin_precio=sin_precio if precio_presente else len(grupos),
                             sku_precio_inconsistente=inconsistentes, errores=errores,
                             sku_unicos_master=len(grupos))


# --- SPR (Partech / Rodatech / Shark) -----------------------------------------
# El master llega en 4 pestañas unidas por PRODUCTO (= SKU). Contrato:
# docs/master-spr-publicaciones-masivas.md. APLICACIONES genera las
# publicaciones; PROPIEDADES da especificaciones + costo + stock; OEMS y
# CONVERSIONES sólo alimentan la descripción (opcionales).
SPR_HUELLAS = {
    "aplicaciones": {"empresa", "linea", "producto", "marca", "modelo", "anos", "motor"},
    "propiedades": {"empresa", "linea", "producto", "nombre", "valor"},
    "oems": {"empresa", "linea", "producto", "ensambladora", "codigo"},
    "conversiones": {"empresa", "linea", "producto", "marca", "codigo"},
}
SPR_OBLIGATORIAS = ("aplicaciones", "propiedades")
# Atributos de APLICACIONES que, si no vienen en '-', se agregan a la
# compatibilidad dentro de la descripción (nunca al título).
SPR_ATRIBUTOS = (("bodystyle", "{}"), ("mecanismo valvular", "{}"), ("combustible", "{}"),
                 ("traccion", "{}"), ("transmision", "{}"), ("aspirado", "{}"),
                 ("velocidades", "{} vel."), ("valvulas", "{} válvulas"), ("cod. motor", "motor {}"),
                 ("desc. corta (shorttype)", "{}"), ("sist. combustible", "{}"), ("opciones", "{}"),
                 ("rin frontal", "rin del. {}"), ("rin trasero", "rin tras. {}"),
                 ("plataforma auto", "plataforma {}"))


def _vacio_spr(valor) -> bool:
    """'-', vacío y los '#N/A' de Excel cuentan como dato ausente."""
    texto = _texto(valor)
    return texto.strip("- ") == "" or texto.upper().startswith("#N/A")


def _headers_spr(ws):
    return [_normalizar(c) for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())]


def _hojas_spr(wb):
    """Ubica las 4 pestañas por nombre y, si se renombraron, por su huella.

    La huella de CONVERSIONES está contenida en APLICACIONES (ambas traen
    MARCA), así que se exige además que no tenga MODELO.
    """
    hojas, headers = {}, {}
    for ws in wb.worksheets:
        headers[ws.title] = set(_headers_spr(ws))
    for ws in wb.worksheets:
        nombre = _normalizar(ws.title)
        if nombre in SPR_HUELLAS and nombre not in hojas and SPR_HUELLAS[nombre] <= headers[ws.title]:
            hojas[nombre] = ws
    for ws in wb.worksheets:
        if ws in hojas.values():
            continue
        h = headers[ws.title]
        for tipo, huella in SPR_HUELLAS.items():
            if tipo in hojas or not huella <= h:
                continue
            if tipo == "conversiones" and "modelo" in h:
                continue
            hojas[tipo] = ws
            break
    return hojas


def _parece_spr(wb) -> bool:
    return "aplicaciones" in _hojas_spr(wb)


def _costo_spr(valor):
    """Costo sin IVA: número o texto '$1,051.13'. '#N/A' o vacío -> None."""
    if _vacio_spr(valor):
        return None
    if isinstance(valor, (int, float)) and not isinstance(valor, bool):
        return _numero_positivo(valor)
    texto = _texto(valor).replace("$", "").replace(",", "").strip()
    return _numero_positivo(texto) if re.fullmatch(r"\d+(?:\.\d+)?", texto) else "invalido"


def _anios_spr(valor):
    """'1999-2000' · '2007' · '2000-2003,2007-2008' -> [(inicio, fin), ...].

    Devuelve None si algún tramo es inválido: la fila completa se reporta.
    """
    tramos = []
    for parte in _texto(valor).split(","):
        m = re.fullmatch(r"\s*(\d{4})\s*(?:-\s*(\d{4}))?\s*", parte)
        if not m:
            return None
        inicio = int(m.group(1))
        fin = int(m.group(2) or inicio)
        if not (1900 <= inicio <= fin <= 2100):
            return None
        tramos.append((inicio, fin))
    return tramos or None


def _motor_spr(valor) -> str:
    """'L3 1.6L (1618CC)' -> 'L3 1.6L'; '-' -> ''. Varios motores se conservan."""
    if _vacio_spr(valor):
        return ""
    texto = re.sub(r"\s*\(\s*\d+\s*CC\s*\)", "", _texto(valor), flags=re.IGNORECASE)
    return " ".join(texto.split()).strip(" -/")


def _leer_master_spr(wb) -> ResultadoCatalogo:
    hojas = _hojas_spr(wb)
    faltan = [t.upper() for t in SPR_OBLIGATORIAS if t not in hojas]
    if faltan:
        raise ValueError("El master SPR debe traer las pestañas " + " y ".join(faltan)
                         + " (con EMPRESA, LÍNEA y PRODUCTO).")
    errores = []

    def mapa(ws):
        return {h: i for i, h in reversed(list(enumerate(_headers_spr(ws)))) if h}

    def filas(ws):
        for n, row in enumerate(ws.iter_rows(min_row=2, values_only=True), 2):
            if any(_texto(v) for v in row):
                yield n, row

    def celda(row, idx, clave):
        i = idx.get(clave)
        return row[i] if i is not None and i < len(row) else None

    # PROPIEDADES: especificaciones + costo + stock por SKU.
    ws = hojas["propiedades"]
    idx = mapa(ws)
    i_precio = next((idx[a] for a in ("precio", "costo") if a in idx), None)
    i_stock = next((idx[a] for a in ("existencias", "stock") if a in idx), None)
    if i_precio is None or i_stock is None:
        raise ValueError("La pestaña PROPIEDADES de SPR debe traer las columnas Precio y Existencias.")
    especificaciones, costos, registros_stock = {}, {}, {}
    for n, row in filas(ws):
        sku = _texto(celda(row, idx, "producto"))
        if not sku:
            continue
        clave = sku.upper()
        nombre, valor = _texto(celda(row, idx, "nombre")), _texto(celda(row, idx, "valor"))
        if nombre and not _vacio_spr(valor):
            _agregar_unico(especificaciones.setdefault(clave, []), f"{nombre}: {valor}")
        costos.setdefault(clave, []).append(_costo_spr(row[i_precio] if i_precio < len(row) else None))
        stock_raw = row[i_stock] if i_stock < len(row) else None
        stock, motivo = _stock_entero(stock_raw)
        if motivo and _texto(stock_raw).upper().startswith("#N/A"):
            motivo = "Existencias #N/A en PROPIEDADES"
        registros_stock.setdefault(clave, []).append({"fila": n, "clave": sku, "stock": stock, "motivo": motivo})

    def agrupar(tipo, columna):
        grupos = {}
        if tipo not in hojas:
            return grupos
        ws = hojas[tipo]
        idx = mapa(ws)
        for _n, row in filas(ws):
            sku, codigo = _texto(celda(row, idx, "producto")), _texto(celda(row, idx, "codigo"))
            if not sku or _vacio_spr(codigo):
                continue
            grupo = _texto(celda(row, idx, columna))
            grupo = "" if _vacio_spr(grupo) else grupo.upper()
            codigos = grupos.setdefault(sku.upper(), {}).setdefault(grupo, [])
            if codigo not in codigos:
                codigos.append(codigo)
        return grupos

    oems = agrupar("oems", "ensambladora")
    conversiones = agrupar("conversiones", "marca")

    # APLICACIONES: una compatibilidad por tramo de años.
    ws = hojas["aplicaciones"]
    idx = mapa(ws)
    grupos = {}
    filas_master = validas = invalidas = duplicados = 0
    for n, row in filas(ws):
        filas_master += 1
        empresa = _texto(celda(row, idx, "empresa"))
        linea = _texto(celda(row, idx, "linea"))
        sku = _texto(celda(row, idx, "producto"))
        armadora, modelo = _texto(celda(row, idx, "marca")), _texto(celda(row, idx, "modelo"))
        err = {"clave": sku, "armadora": armadora, "modelo": modelo, "anio": celda(row, idx, "anos")}
        if not sku or not linea:
            invalidas += 1
            errores.append(_error(n, err, "Falta PRODUCTO (SKU) o LÍNEA"))
            continue
        if _normalizar(linea) == _normalizar(empresa):
            # Repuestos/accesorios (empaques, medidores) sin línea de producto.
            invalidas += 1
            errores.append(_error(n, err, "LÍNEA inválida: trae el nombre de la empresa (repuesto o accesorio)"))
            continue
        if _vacio_spr(armadora) or _vacio_spr(modelo):
            invalidas += 1
            errores.append(_error(n, err, "Compatibilidad incompleta (MARCA/MODELO)"))
            continue
        tramos = _anios_spr(celda(row, idx, "anos"))
        if tramos is None:
            invalidas += 1
            errores.append(_error(n, err, "Años de compatibilidad inválidos"))
            continue
        clave = sku.upper()
        grupo = grupos.setdefault(clave, {
            "clave": sku, "producto": linea, "linea": linea, "marca": empresa,
            "formato": "master_spr", "compatibilidades": [], "filas_origen": [],
            "especificaciones": especificaciones.get(clave, []),
            "oems": oems.get(clave, {}), "conversiones": conversiones.get(clave, {}), "_vistos": {},
        })
        grupo["filas_origen"].append(n)
        posicion = _texto(celda(row, idx, "posicion"))
        posicion = "" if _vacio_spr(posicion) else posicion
        notas = []
        for campo, formato in SPR_ATRIBUTOS:
            valor = celda(row, idx, campo)
            if not _vacio_spr(valor):
                notas.append(formato.format(_texto(valor)))
        if not _vacio_spr(celda(row, idx, "notas")):
            notas.append(_texto(celda(row, idx, "notas")))
        nota = ", ".join(notas)
        for inicio, fin in tramos:
            compat = {"armadora": armadora, "modelo": modelo, "motor": _motor_spr(celda(row, idx, "motor")),
                      "posicion": posicion, "producto": linea, "linea": linea,
                      "inicio": inicio, "fin": fin, "fila": n, "notas": []}
            llave = tuple(_normalizar(compat[k]) for k in ("armadora", "modelo", "motor", "posicion")) + (inicio, fin)
            existente = grupo["_vistos"].get(llave)
            if existente is not None:
                duplicados += 1
                _agregar_unico(existente["notas"], nota)
                continue
            _agregar_unico(compat["notas"], nota)
            grupo["_vistos"][llave] = compat
            grupo["compatibilidades"].append(compat)
            validas += 1

    # PROPIEDADES repite Existencias en cada propiedad del SKU: se reporta
    # UNA vez por SKU y motivo, no una por renglón.
    reportados = set()

    def error_stock(registro, motivo):
        if (registro["clave"].upper(), motivo) not in reportados:
            reportados.add((registro["clave"].upper(), motivo))
            errores.append(_error(registro["fila"], {"clave": registro["clave"]}, motivo))

    stocks, excluidos = _stocks_por_sku({k: v for k, v in registros_stock.items() if k in grupos},
                                        error_stock)
    piezas, sin_precio, inconsistentes = [], 0, 0
    for clave, p in grupos.items():
        p.pop("_vistos")
        if clave not in registros_stock:
            errores.append(_error(p["filas_origen"][0], {"clave": p["clave"]},
                                  "SKU sin fila en PROPIEDADES: no hay precio ni existencias"))
            continue
        if clave in excluidos:
            continue
        distintos = set(costos.get(clave, []))
        p["stock"] = stocks[clave]
        p["costo"] = None
        if len(distintos) == 1 and None not in distintos and "invalido" not in distintos:
            p["costo"] = next(iter(distintos))
        else:
            sin_precio += 1
            if len(distintos - {None, "invalido"}) > 1:
                inconsistentes += 1
            motivo = ("Precio vacío o #N/A: se publica sin precio" if distintos <= {None} else
                      "Precio inválido o inconsistente: se publica sin precio")
            errores.append(_error(p["filas_origen"][0], {"clave": p["clave"]}, motivo))
        piezas.append(p)
    return ResultadoCatalogo(piezas, "master_spr", filas_master, validas, invalidas,
                             duplicados_descartados=duplicados, precio_presente=True,
                             sku_sin_precio=sin_precio, sku_precio_inconsistente=inconsistentes,
                             errores=errores, sku_unicos_master=len(grupos))


def _leer_master_kims(ws) -> ResultadoCatalogo:
    valido, columnas = _headers_kims(ws)
    if not valido:
        faltan = [h for h in KIMS_HEADERS if _normalizar(h) not in columnas]
        raise ValueError(
            f"La hoja «{ws.title}» parece ser el master KIMS, pero le faltan "
            "los encabezados requeridos: " + ", ".join(faltan)
        )

    def val(fila, nombre):
        i = columnas.get(_normalizar(nombre))
        return fila[i] if i is not None and i < len(fila) else None

    registros, filas_master, observados = {}, 0, set()
    max_col = max(columnas.values()) + 1
    for numero, fila in enumerate(ws.iter_rows(min_row=2, max_col=max_col, values_only=True), 2):
        if not any(_texto(x) for x in fila):
            continue
        filas_master += 1
        sku = _texto(val(fila, "original"))
        if sku:
            observados.add(sku.upper())
        registro = {
            "fila": numero, "clave": sku, "producto": _producto_canonico(val(fila, "descripcion")),
            "marca": _texto(val(fila, "marca")), "sistema": _texto(val(fila, "sistema")),
            "stock_raw": val(fila, "cantidad"), "precio_raw": val(fila, "PRECIO"),
            "armadora": _texto(val(fila, "armadora")), "modelo": _texto(val(fila, "modelo")),
            "version": _texto(val(fila, "version")), "motor": _texto(val(fila, "motor")),
            "inicio_raw": val(fila, "Año Inicio"), "fin_raw": val(fila, "Año final"),
            "combustible": _texto(val(fila, "combustible")),
            "comentarios": _texto(val(fila, "comentarios")),
            "posiciones": [_texto(val(fila, f"posicion_{i}")) for i in range(1, 5)],
            # `original` es el SKU de KIMS; los OEM equivalentes viven en B:E.
            "oems": [_texto(val(fila, f"alterna_{i}")) for i in range(1, 5)],
            "imagenes": [_texto(val(fila, f"FOTO {i}")) for i in range(1, 5)],
            # Sólo lo usa la plantilla de Amazon (GTIN); la de ML no lo escribe.
            "codigo_barras": _texto(val(fila, "codigo_barras")),
        }
        registros.setdefault(sku.upper(), []).append(registro)

    piezas, errores, validas, invalidas, duplicados = [], [], 0, 0, 0
    excluidos_precio_stock = excluidos_marca = excluidos_producto = excluidos_estructura = 0
    for clave, filas in registros.items():
        primera = filas[0]
        def err(motivo, fila=primera):
            errores.append(_error_cauplas(fila["fila"], fila["clave"], {
                "armadora": fila["armadora"], "modelo": fila["modelo"],
                "inicio": fila["inicio_raw"], "fin": fila["fin_raw"],
            }, motivo))

        if not clave or any(not f["sistema"] for f in filas):
            excluidos_estructura += 1; err("Falta un campo estructural obligatorio"); continue
        stocks = [_stock_entero(f["stock_raw"])[0] for f in filas]
        precios = [_numero_positivo(f["precio_raw"]) for f in filas]
        marcas = {_normalizar(f["marca"]) for f in filas if f["marca"]}
        productos = {_normalizar(f["producto"]) for f in filas if f["producto"]}
        problema_precio_stock = (any(s is None or s <= 0 for s in stocks) or len(set(stocks)) != 1 or
                                 any(p is None for p in precios) or len(set(precios)) != 1)
        problema_marca = any(not f["marca"] for f in filas) or len(marcas) != 1
        problema_producto = any(not f["producto"] for f in filas) or len(productos) != 1
        # Las métricas son independientes: un mismo SKU puede tener más de una
        # causa. La exclusión se registra una sola vez con precedencia estable.
        excluidos_precio_stock += int(problema_precio_stock)
        excluidos_marca += int(problema_marca)
        excluidos_producto += int(problema_producto)
        if problema_precio_stock:
            err("Stock o precio USD cero, negativo, inválido o inconsistente"); continue
        if problema_marca:
            err("Marca vacía o conflictiva dentro del SKU"); continue
        if problema_producto:
            err("Producto vacío o contradictorio dentro del SKU"); continue

        pieza = {"clave": primera["clave"], "linea": primera["producto"], "producto": primera["producto"],
            "formato": "master_kims", "marca": primera["marca"], "stock": stocks[0],
            "costo_usd": precios[0], "sistemas": [], "compatibilidades": [], "oems": [],
            "combustibles": [], "comentarios": [], "posiciones": [], "imagenes": ["", "", "", ""],
            "codigo_barras": next((f["codigo_barras"] for f in filas if f["codigo_barras"]), ""),
            "filas_origen": [f["fila"] for f in filas]}
        vistos = set()
        for f in filas:
            _agregar_unico(pieza["sistemas"], f["sistema"])
            for nombre, valores in (("oems", f["oems"]), ("combustibles", [f["combustible"]]),
                                    ("comentarios", [f["comentarios"]]), ("posiciones", f["posiciones"])):
                for valor in valores: _agregar_unico(pieza[nombre], valor)
            for i, imagen in enumerate(f["imagenes"]):
                if imagen and not pieza["imagenes"][i]: pieza["imagenes"][i] = imagen
            inicio, fin = _anio_entero(f["inicio_raw"]), _anio_entero(f["fin_raw"])
            if inicio is None or fin is None or not (1900 <= inicio <= 2100 and 1900 <= fin <= 2100) or inicio > fin:
                invalidas += 1; err("Años inválidos o invertidos", f); continue
            firma = tuple([_normalizar(f[x]) for x in ("armadora", "modelo", "version", "motor")] + [inicio, fin])
            if firma in vistos:
                duplicados += 1; continue
            vistos.add(firma); validas += 1
            pieza["compatibilidades"].append({"armadora": f["armadora"], "modelo": f["modelo"],
                "version": f["version"], "motor": f["motor"], "inicio": inicio, "fin": fin, "fila": f["fila"]})
        piezas.append(pieza)

    resultado = ResultadoCatalogo(piezas, "master_kims", filas_master, validas, invalidas,
                                  duplicados, True, 0, 0, errores, len(observados))
    resultado.metricas_kims = {"sku_excluidos_precio_stock": excluidos_precio_stock,
        "sku_excluidos_marca": excluidos_marca, "sku_excluidos_producto": excluidos_producto,
        "sku_excluidos_estructura": excluidos_estructura}
    return resultado


def _partes_codigos(valor):
    """Separa listas del proveedor sin inventar estructura dentro del código."""
    return [p.strip() for p in re.split(r"\s*\|\s*", _texto(valor)) if p.strip() and p.strip() != "-"]


def _agregar_unico(lista, valor):
    if valor and _normalizar(valor) not in {_normalizar(x) for x in lista}:
        lista.append(valor)


def _error_cauplas(fila, sku, datos, motivo):
    return {
        "fila": fila, "clave": sku, "armadora": _texto(datos.get("armadora")),
        "modelo": _texto(datos.get("modelo")), "anio": _texto(datos.get("fecha")),
        "inicio": _texto(datos.get("inicio")), "fin": _texto(datos.get("fin")),
        "motivo": motivo,
    }


def _validar_anios_cauplas(datos):
    fecha = _texto(datos.get("fecha"))
    if fecha.casefold() == "all":
        return True, None, None, True, ""
    inicio, fin = _anio_entero(datos.get("inicio")), _anio_entero(datos.get("fin"))
    if inicio is None or fin is None or not (1900 <= inicio <= 2100 and 1900 <= fin <= 2100):
        return False, inicio, fin, False, "Inicio y Fin deben ser años enteros entre 1900 y 2100"
    if inicio > fin:
        return False, inicio, fin, False, "Inicio es mayor que Fin"
    anios_fecha = [int(x) for x in re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", fecha)]
    if not anios_fecha or min(anios_fecha) != inicio or max(anios_fecha) != fin:
        return False, inicio, fin, False, "Fecha no coincide con Inicio y Fin"
    return True, inicio, fin, False, ""


def _leer_master_cauplas(ws) -> ResultadoCatalogo:
    valido, columnas = _headers_cauplas(ws)
    if not valido or STOCK_HEADER not in columnas:
        faltan = [h for h in CAUPLAS_HEADERS if _normalizar(h) not in columnas]
        if STOCK_HEADER not in columnas:
            faltan.append("stock")
        raise ValueError(
            f"La hoja «{ws.title}» parece ser el master CAUPLAS, pero le faltan "
            "los encabezados requeridos: " + ", ".join(faltan)
        )

    def val(fila, nombre):
        i = columnas.get(_normalizar(nombre))
        return fila[i] if i is not None and i < len(fila) else None

    grupos, errores, sku_observados, stocks_registrados = {}, [], set(), {}
    filas_master = validas = universales = duplicados = 0
    max_col = max(columnas.values()) + 1
    for numero, fila in enumerate(ws.iter_rows(min_row=2, max_col=max_col, values_only=True), 2):
        if not any(_texto(x) for x in fila):
            continue
        filas_master += 1
        datos = {nombre: val(fila, encabezado) for nombre, encabezado in (
            ("armadora", "armadora"), ("modelo", "modelo"), ("cilindrada", "cilindrada"),
            ("producto", "uso"), ("especificacion", "especificaciones"), ("fecha", "fecha"),
            ("inicio", "inicio"), ("fin", "fin"), ("sku", "cauplas"), ("oem", "oe"),
        )}
        sku = _texto(datos["sku"])
        if sku:
            sku_observados.add(sku.upper())
            stock, motivo_stock = _stock_entero(val(fila, STOCK_HEADER))
            stocks_registrados.setdefault(sku.upper(), []).append({
                "fila": numero, "stock": stock, "motivo": motivo_stock, "datos": datos,
            })
        if not sku:
            errores.append(_error_cauplas(numero, sku, datos, "SKU CAUPLAS vacío"))
            continue
        ok, inicio, fin, universal, motivo = _validar_anios_cauplas(datos)
        if not ok:
            errores.append(_error_cauplas(numero, sku, datos, motivo))
            continue
        if universal:
            universales += 1
        else:
            validas += 1

        producto = _producto_canonico(datos["producto"])
        especificacion = _texto(datos["especificacion"])
        armadora, modelo, cilindrada = (_texto(datos[x]) for x in ("armadora", "modelo", "cilindrada"))
        g = grupos.setdefault(sku.upper(), {
            "clave": sku, "linea": producto, "lineas": [], "producto": producto,
            "formato": "master_cauplas", "compatibilidades": [],
            "productos_especificaciones": [], "oems": [],
            "equivalencias": {marca: [] for marca, _ in CAUPLAS_EQUIVALENCIAS},
            "medidas": {"Alto": [], "Largo": [], "Diámetro 1": [], "Diámetro 2": []},
            "imagenes": [], "_costos": set(), "filas_origen": [],
        })
        g["filas_origen"].append(numero)
        _agregar_unico(g["lineas"], producto)
        par_producto = {"producto": producto, "especificacion": especificacion}
        firma_producto = (_normalizar(producto), _normalizar(especificacion))
        if firma_producto not in {(_normalizar(x["producto"]), _normalizar(x["especificacion"]))
                                  for x in g["productos_especificaciones"]}:
            g["productos_especificaciones"].append(par_producto)

        compat = {"producto": producto, "armadora": armadora, "modelo": modelo,
                  "motor": cilindrada, "inicio": inicio, "fin": fin,
                  "universal": universal, "fila": numero}
        firma_compat = (_normalizar(producto), _normalizar(armadora), _normalizar(modelo),
                        _normalizar(cilindrada), inicio, fin, universal)
        firmas = {(_normalizar(c["producto"]), _normalizar(c["armadora"]),
                   _normalizar(c["modelo"]), _normalizar(c["motor"]), c["inicio"],
                   c["fin"], c["universal"]) for c in g["compatibilidades"]}
        if firma_compat in firmas:
            duplicados += 1
        else:
            g["compatibilidades"].append(compat)

        for codigo in _partes_codigos(datos["oem"]):
            _agregar_unico(g["oems"], codigo)
        for marca, encabezado in CAUPLAS_EQUIVALENCIAS:
            for codigo in _partes_codigos(val(fila, encabezado)):
                _agregar_unico(g["equivalencias"][marca], codigo)
        for etiqueta, encabezado in (("Alto", "alto"), ("Largo", "largo"),
                                     ("Diámetro 1", "diametro1"), ("Diámetro 2", "diametro2")):
            medida = _texto(val(fila, encabezado))
            try:
                es_cero = float(medida) == 0
            except (TypeError, ValueError):
                es_cero = False
            if medida and not es_cero:
                _agregar_unico(g["medidas"][etiqueta], medida)
        try:
            costo = float(val(fila, "Precio"))
            if costo > 0:
                g["_costos"].add(costo)
        except (TypeError, ValueError):
            pass

    def error_stock(registro, motivo):
        errores.append(_error_cauplas(registro["fila"], registro["datos"]["sku"],
                                      registro["datos"], motivo))

    stocks, sku_stock_invalido = _stocks_por_sku(stocks_registrados, error_stock)
    piezas = [g for clave, g in grupos.items() if clave not in sku_stock_invalido]
    sin_precio = inconsistentes = 0
    for g in piezas:
        g["stock"] = stocks[g["clave"].upper()]
        if len(g["_costos"]) == 1:
            g["costo"] = next(iter(g["_costos"]))
        else:
            g["costo"] = None
            if len(g["_costos"]) > 1:
                inconsistentes += 1
                errores.append(_error_cauplas(g["filas_origen"][0], g["clave"], {},
                                               "Precios diferentes dentro del SKU"))
            else:
                sin_precio += 1
        del g["_costos"]

    return ResultadoCatalogo(
        piezas, "master_cauplas", filas_master, validas,
        len([e for e in errores if e["motivo"] in {
            "Inicio y Fin deben ser años enteros entre 1900 y 2100",
            "Inicio es mayor que Fin", "Fecha no coincide con Inicio y Fin",
        }]), duplicados, True, sin_precio, inconsistentes, errores,
        len(sku_observados), universales,
    )


def _gonher_valido(valor):
    texto = _texto(valor)
    return "" if _normalizar(texto) in GONHER_PLACEHOLDERS else texto


def _validar_anios_gonher(valor):
    texto = _texto(valor)
    anios = [int(x) for x in re.findall(r"(?<!\d)(?:19|20)\d{2}(?!\d)", texto)]
    if len(anios) not in (1, 2) or any(not 1900 <= x <= 2100 for x in anios):
        return None, None, "Año debe contener uno o dos años de cuatro dígitos entre 1900 y 2100"
    if len(anios) == 2 and anios[0] > anios[1]:
        return anios[0], anios[1], "Rango de años invertido"
    # No aceptar texto con cifras/años adicionales escondidos.
    resto = re.sub(r"(?<!\d)(?:19|20)\d{2}(?!\d)", "", texto)
    if re.search(r"\d{3,}", resto):
        return None, None, "Año contiene un formato no reconocido"
    return anios[0], anios[-1], None


def _leer_master_gonher(ws) -> ResultadoCatalogo:
    valido, columnas = _headers_gonher(ws)
    if not valido:
        faltan = [h for h in GONHER_HEADERS if _normalizar(h) not in columnas]
        if len(columnas.get(_normalizar("Ø Int. cm"), [])) < 2:
            faltan.append("Ø Int. cm (segunda ocurrencia)")
        raise ValueError(
            f"La hoja «{ws.title}» parece ser el master GONHER, pero le faltan "
            "los encabezados requeridos: " + ", ".join(faltan)
        )

    def val(fila, nombre, ocurrencia=0):
        indices = columnas.get(_normalizar(nombre), [])
        if len(indices) <= ocurrencia:
            return None
        i = indices[ocurrencia]
        return fila[i] if i < len(fila) else None

    grupos, errores, observados = {}, [], set()
    filas_master = validas = invalidas = duplicados = 0
    max_col = max(i for indices in columnas.values() for i in indices) + 1
    for numero, fila in enumerate(ws.iter_rows(min_row=2, max_col=max_col, values_only=True), 2):
        if not any(_texto(x) for x in fila):
            continue
        filas_master += 1
        sku = _texto(val(fila, "Filtro"))
        linea = _texto(val(fila, "Línea")).upper()
        producto_base = _texto(val(fila, "Producto"))
        producto = " ".join(x for x in (producto_base.capitalize(), "de", linea.lower()) if x)
        datos = {"clave": sku, "armadora": val(fila, "Marca"), "modelo": val(fila, "Modelo"),
                 "anio": val(fila, "Año")}
        if not sku:
            errores.append(_error(numero, datos, "Filtro/SKU vacío"))
            continue
        observados.add(sku.upper())
        inicio, fin, motivo = _validar_anios_gonher(val(fila, "Año"))
        if motivo:
            invalidas += 1
            errores.append(_error(numero, datos, motivo))
            continue
        validas += 1
        g = grupos.setdefault(sku.upper(), {
            "clave": sku, "linea": linea, "lineas": [], "producto": producto,
            "formato": "master_gonher", "compatibilidades": [], "productos": [],
            "codigos_actuales": [], "tipos": [], "roscas": [],
            "medidas": {"Altura": [], "Diámetro exterior": [], "Diámetro interior 1": [],
                        "Diámetro interior 2": [], "Largo": [], "Ancho": []},
            "oems": [], "equivalencias": {"FRAM": [], "Interfill": []},
            "imagenes": [], "stock": None, "_costos": set(), "filas_origen": [],
        })
        g["filas_origen"].append(numero)
        # Sólo lo usa la plantilla de Amazon (GTIN); la de ML no lo escribe.
        if not g.get("codigo_barras"):
            g["codigo_barras"] = _gonher_valido(val(fila, "Código de barras"))
        _agregar_unico(g["lineas"], linea)
        _agregar_unico(g["productos"], producto)
        _agregar_unico(g["codigos_actuales"], _gonher_valido(val(fila, "Código Actual")))
        _agregar_unico(g["tipos"], _gonher_valido(val(fila, "Tipo")))
        _agregar_unico(g["roscas"], _gonher_valido(val(fila, "Rosca")))
        for etiqueta, encabezado, ocurrencia in (
            ("Altura", "Altura cm", 0), ("Diámetro exterior", "Ø Ext. cm", 0),
            ("Diámetro interior 1", "Ø Int. cm", 0), ("Diámetro interior 2", "Ø Int. cm", 1),
            ("Largo", "Largo. cm", 0), ("Ancho", "Ancho. cm", 0),
        ):
            _agregar_unico(g["medidas"][etiqueta], _gonher_valido(val(fila, encabezado, ocurrencia)))
        for encabezado in ("OEM 1", "OEM 2"):
            _agregar_unico(g["oems"], _gonher_valido(val(fila, encabezado)))
        _agregar_unico(g["equivalencias"]["FRAM"], _gonher_valido(val(fila, "Parte FRAM")))
        _agregar_unico(g["equivalencias"]["Interfill"], _gonher_valido(val(fila, "Parte Interfill")))
        costo = _numero_positivo(val(fila, "Precio"))
        if costo is not None:
            g["_costos"].add(costo)
        compat = {"producto": producto, "linea": linea, "armadora": _texto(val(fila, "Marca")),
                  "modelo": _texto(val(fila, "Modelo")), "motor": _texto(val(fila, "Motor")),
                  "anios": _texto(val(fila, "Año")), "inicio": inicio, "fin": fin, "fila": numero}
        firma = tuple(_normalizar(compat[x]) for x in ("producto", "armadora", "modelo", "motor", "anios"))
        existentes = {tuple(_normalizar(c[x]) for x in ("producto", "armadora", "modelo", "motor", "anios"))
                     for c in g["compatibilidades"]}
        if firma in existentes:
            duplicados += 1
        else:
            g["compatibilidades"].append(compat)

    sin_precio = inconsistentes = 0
    for g in grupos.values():
        if len(g["_costos"]) == 1:
            g["costo"] = next(iter(g["_costos"]))
        else:
            g["costo"] = None
            motivo = "Costo inválido o sin valor positivo"
            if len(g["_costos"]) > 1:
                inconsistentes += 1
                motivo = "Precios diferentes dentro del SKU"
            else:
                sin_precio += 1
            errores.append(_error(g["filas_origen"][0], {"clave": g["clave"]}, motivo))
        del g["_costos"]
    return ResultadoCatalogo(list(grupos.values()), "master_gonher", filas_master, validas,
                             invalidas, duplicados, True, sin_precio, inconsistentes,
                             errores, len(observados))


def _leer_master(ws) -> ResultadoCatalogo:
    valido, columnas, encabezado_costo = _headers_master(ws)
    if not valido or STOCK_HEADER not in columnas:
        faltan = [h for h in MASTER_HEADERS if _normalizar(h) not in columnas]
        if STOCK_HEADER not in columnas:
            faltan.append("stock")
        raise ValueError(
            f"La hoja «{ws.title}» parece ser el master KG, pero le faltan "
            "los encabezados requeridos: " + ", ".join(faltan)
        )
    costos_presentes = [h for h in MASTER_HEADERS_COSTO if _normalizar(h) in columnas]
    # Stock puede estar en cualquier posición; el costo no puede adelantarse a
    # las columnas estructurales (en particular Imagen 5), pero ya no se fija
    # a una letra absoluta.
    idx_imagen5 = columnas[_normalizar("Imagen 5")]
    if any(columnas[_normalizar(h)] < idx_imagen5 for h in costos_presentes):
        raise ValueError(
            "Gran Mayoreo o Precio debe ir después de Imagen 5; antes debía estar "
            "inmediatamente después de Imagen 5"
        )
    precio_presente = encabezado_costo is not None
    grupos, errores, vistos, claves_master, stocks_registrados = {}, [], set(), set(), {}
    filas_master = validas = duplicados = 0

    def val(fila, nombre):
        i = columnas.get(_normalizar(nombre))
        return fila[i] if i is not None and i < len(fila) else None

    for numero, fila in enumerate(ws.iter_rows(min_row=2, max_col=max(columnas.values()) + 1,
                                                values_only=True), 2):
        if not any(_texto(x) for x in fila): break
        filas_master += 1
        datos = {k: val(fila, n) for k, n in (("armadora", "Armadora"), ("modelo", "Modelo"),
                 ("motor", "Motor"), ("producto", "Producto"), ("anio", "Año"),
                 ("inicio", "Inicio"), ("fin", "Fin"), ("clave", "Clave"))}
        clave = _texto(datos["clave"]); inicio = _anio_entero(datos["inicio"]); fin = _anio_entero(datos["fin"])
        if clave:
            claves_master.add(clave.upper())
            stock, motivo_stock = _stock_entero(val(fila, STOCK_HEADER))
            stocks_registrados.setdefault(clave.upper(), []).append({
                "fila": numero, "stock": stock, "motivo": motivo_stock, "datos": datos,
            })
        if not clave:
            errores.append(_error(numero, datos, "Clave vacía")); continue
        if inicio is None or fin is None or not (1900 <= inicio <= 2100 and 1900 <= fin <= 2100):
            errores.append(_error(numero, datos, "Inicio y Fin deben ser años enteros entre 1900 y 2100")); continue
        if inicio > fin:
            errores.append(_error(numero, datos, "Inicio es mayor que Fin")); continue
        armadora, modelo, motor = (_texto(datos[x]) for x in ("armadora", "modelo", "motor"))
        producto = _producto_canonico(datos["producto"]); guia = _texto(val(fila, "Guía de Compradores"))
        firma = tuple(_normalizar(x) for x in fila)
        if firma in vistos: duplicados += 1; continue
        vistos.add(firma)
        g = grupos.setdefault(clave.upper(), {"clave": clave, "linea": producto, "producto": producto,
            "formato": "master_kg", "compatibilidades": [], "oems": [], "especificaciones": [],
            "caracteristicas": [], "imagenes": ["", "", "", "", ""], "_imagenes_sets": set(),
            "_costos": set(), "filas_origen": []})
        g["filas_origen"].append(numero)
        firma_compat = (_normalizar(armadora), _normalizar(modelo), _normalizar(motor), inicio, fin,
                        _normalizar(guia))
        existentes = {(_normalizar(c["armadora"]), _normalizar(c["modelo"]),
                       _normalizar(c["motor"]), c["inicio"], c["fin"], _normalizar(c["guia"]))
                      for c in g["compatibilidades"]}
        if firma_compat not in existentes:
            validas += 1
            g["compatibilidades"].append({"armadora": armadora, "modelo": modelo, "motor": motor,
                                          "inicio": inicio, "fin": fin, "guia": guia, "fila": numero})
        else:
            duplicados += 1
        for nombre, destino in (("OEM", "oems"), ("Especificaciones", "especificaciones"),
                                ("Características", "caracteristicas")):
            texto = _texto(val(fila, nombre))
            if texto and texto != "-" and _normalizar(texto) not in {_normalizar(x) for x in g[destino]}:
                g[destino].append(texto)
        imagenes = tuple(_texto(val(fila, "Imagen %d" % i)) for i in range(1, 6))
        if any(imagenes):
            g["_imagenes_sets"].add(imagenes)
            if not any(g["imagenes"]): g["imagenes"] = list(imagenes)
        if precio_presente:
            try:
                costo = float(val(fila, encabezado_costo))
                if costo > 0: g["_costos"].add(costo)
            except (TypeError, ValueError): pass

    def error_stock(registro, motivo):
        errores.append(_error(registro["fila"], registro["datos"], motivo))

    stocks, sku_stock_invalido = _stocks_por_sku(stocks_registrados, error_stock)
    piezas = [g for clave, g in grupos.items() if clave not in sku_stock_invalido]
    inconsistentes = sin_precio = 0
    for g in piezas:
        g["stock"] = stocks[g["clave"].upper()]
        if len(g["_costos"]) == 1: g["costo"] = next(iter(g["_costos"]))
        else:
            g["costo"] = None
            if len(g["_costos"]) > 1:
                inconsistentes += 1
                errores.append(_error(g["filas_origen"][0], {"clave": g["clave"]},
                                      "Precios diferentes dentro del SKU"))
            else: sin_precio += 1
        if len(g["_imagenes_sets"]) > 1:
            errores.append(_error(g["filas_origen"][0], {"clave": g["clave"]},
                                  "Imágenes inconsistentes dentro del SKU"))
        del g["_costos"], g["_imagenes_sets"]
    invalidas = sum(1 for e in errores if "Inicio" in e["motivo"])
    return ResultadoCatalogo(piezas, "master_kg", filas_master, validas, invalidas,
                             duplicados, precio_presente, sin_precio, inconsistentes, errores,
                             len(claves_master))


def _leer_legado(wb, perfil):
    ws = wb[perfil.nombre_hoja] if perfil.nombre_hoja else wb.worksheets[0]
    encabezados = [c.value for c in next(ws.iter_rows(min_row=perfil.fila_header,
                                                       max_row=perfil.fila_header))]
    columnas = {_normalizar(valor): i for i, valor in enumerate(encabezados) if _texto(valor)}
    if STOCK_HEADER not in columnas:
        raise ValueError(f"La hoja «{ws.title}» no tiene el encabezado requerido: stock")
    piezas, errores, stocks_registrados = [], [], {}
    for numero, fila in enumerate(ws.iter_rows(min_row=perfil.fila_header + 1, values_only=True),
                                  perfil.fila_header + 1):
        clave = _texto(fila[perfil.col_clave]) if len(fila) > perfil.col_clave else ""
        if not clave: continue
        celda = lambda i: fila[i] if i is not None and len(fila) > i else None
        stock, motivo_stock = _stock_entero(celda(columnas[STOCK_HEADER]))
        datos = {"clave": clave}
        stocks_registrados.setdefault(clave.upper(), []).append({
            "fila": numero, "stock": stock, "motivo": motivo_stock, "datos": datos,
        })
        piezas.append({"clave": clave, "linea": _texto(celda(perfil.col_linea)),
            "aplicaciones": celda(perfil.col_aplicaciones), "costo": celda(perfil.col_precio_costo),
            "codigo_barras": _texto(celda(perfil.col_codigo_barras)),
            "precio_publico": celda(perfil.col_precio_publico), "formato": "legado"})
    filas_master = len(piezas)
    stocks, sku_stock_invalido = _stocks_por_sku(
        stocks_registrados,
        lambda registro, motivo: errores.append(_error(registro["fila"], registro["datos"], motivo)),
    )
    piezas = [p for p in piezas if p["clave"].upper() not in sku_stock_invalido]
    for pieza in piezas:
        pieza["stock"] = stocks[pieza["clave"].upper()]
    return ResultadoCatalogo(piezas, "legado", filas_master, len(piezas), errores=errores)


def leer_catalogo_detallado(ruta, perfil: PerfilCatalogo) -> ResultadoCatalogo:
    wb = openpyxl.load_workbook(ruta, data_only=True, read_only=True)
    try:
        if perfil.codigo_bodega == "DIFIRSA":
            # DIFIRSA debe procesarse únicamente desde la primera pestaña.
            return _leer_master_difrisa(wb.worksheets[0])
        if perfil.codigo_bodega == "VAZLO":
            # VAZLO: sólo la primera pestaña. Va antes que AG porque el master
            # AG trae una columna 'VAZLO' (equivalencias).
            return _leer_master_vazlo(wb.worksheets[0])
        if perfil.codigo_bodega == "SPR":
            # SPR: 4 pestañas (APLICACIONES, PROPIEDADES, OEMS, CONVERSIONES).
            return _leer_master_spr(wb)
        if _parece_spr(wb):
            raise ValueError("Este archivo parece ser el master de SPR; selecciona SPR como proveedor.")
        if _parece_vazlo(wb.worksheets[0]):
            raise ValueError("Este archivo parece ser el master de VAZLO; selecciona VAZLO como proveedor.")
        hoja_ag = _hoja_ag(wb)
        if hoja_ag is not None:
            return _leer_master_ag(hoja_ag)
        if perfil.codigo_bodega == "AG":
            raise ValueError("El archivo no tiene la estructura esperada del master AG")
        hoja_gonher = _hoja_gonher(wb)
        if hoja_gonher is not None:
            return _leer_master_gonher(hoja_gonher)
        if perfil.codigo_bodega == "GONHER":
            raise ValueError("El archivo no tiene la estructura esperada del master GONHER")
        hoja_kims = _hoja_kims(wb)
        if hoja_kims is not None:
            return _leer_master_kims(hoja_kims)
        if perfil.codigo_bodega == "KIM":
            raise ValueError("El archivo no tiene la estructura esperada del master KIMS")
        hoja_cauplas = _hoja_cauplas(wb)
        if hoja_cauplas is not None:
            return _leer_master_cauplas(hoja_cauplas)
        if perfil.codigo_bodega == "CAUPLAS":
            raise ValueError("El archivo no tiene la estructura esperada del master CAUPLAS")
        hoja_master = _hoja_master(wb)
        return _leer_master(hoja_master) if hoja_master is not None else _leer_legado(wb, perfil)
    finally: wb.close()


def leer_catalogo(ruta, perfil): return leer_catalogo_detallado(ruta, perfil).piezas


def leer_publicaciones(ruta) -> Set[Tuple[str, str]]:
    wb = openpyxl.load_workbook(ruta, data_only=True, read_only=True)
    try:
        pares = set()
        for fila in wb.worksheets[0].iter_rows(min_row=2, values_only=True):
            if len(fila) <= COL_ATT_SELLER_SKU: continue
            titulo = normalizar_titulo(fila[COL_TITULO] if len(fila) > COL_TITULO else "")
            for parte in _texto(fila[COL_ATT_SELLER_SKU]).split("&"):
                if parte.strip() and titulo: pares.add((parte.strip().upper(), titulo))
        return pares
    finally: wb.close()


def leer_skus_publicados(ruta): return {sku for sku, _ in leer_publicaciones(ruta)}


def cruzar_variantes(filas, publicados):
    pendientes, existentes, vistos, deduplicadas = [], [], set(), 0
    # Un título AG que identifica dos compatibilidades distintas (por ejemplo,
    # dos posiciones) no cubre ninguna: la coincidencia no es verificable. Los
    # años de una misma compatibilidad conservan la misma firma y sí pueden
    # quedar cubiertos por un rango histórico.
    ag_por_sku = {}
    for fila in filas:
        if fila.compatibilidad.get("formato") == "master_ag":
            ag_por_sku.setdefault(fila.sku.upper(), []).append(fila)
    publicados_por_sku = {}
    for sku, titulo in publicados:
        publicados_por_sku.setdefault(sku, []).append((sku, titulo))
    ag_firmas_por_publicacion = {}
    for sku, titulo in publicados:
        candidatas = ag_por_sku.get(sku, [])
        if candidatas:
            ag_firmas_por_publicacion[(sku, titulo)] = {
                _firma_compatibilidad_ag(fila.compatibilidad) for fila in candidatas
                if _titulo_cubre_ag(titulo, fila.compatibilidad)
            }
    for fila in filas:
        if fila.compatibilidad:
            # GONHER y AG no dependen de que el título nuevo sea idéntico al
            # histórico: un rango cubre sus años, pero sólo si conserva todos
            # los campos que identifican esa compatibilidad.
            par = (fila.sku.upper(), normalizar_titulo(fila.titulo),
                   tuple(fila.compatibilidad.get("anios_cubiertos", ()))
                   if fila.compatibilidad.get("formato") == "master_ag" else None)
            if par in vistos:
                deduplicadas += 1
                continue
            vistos.add(par)
            cubre = (_titulo_cubre_ag if fila.compatibilidad.get("formato") == "master_ag"
                     else _titulo_cubre_gonher)
            # Sólo las publicaciones del mismo SKU pueden cubrir la variante:
            # recorrer todas (N variantes × M publicaciones) tardaba minutos.
            publicada = any(
                cubre(titulo, fila.compatibilidad) and
                (fila.compatibilidad.get("formato") != "master_ag" or
                 len(ag_firmas_por_publicacion.get((sku, titulo), set())) == 1)
                for sku, titulo in publicados_por_sku.get(fila.sku.upper(), ())
            )
            (existentes if publicada else pendientes).append(fila)
        else:
            par = (fila.sku.upper(), normalizar_titulo(fila.titulo))
            if par in vistos: deduplicadas += 1; continue
            vistos.add(par); (existentes if par in publicados else pendientes).append(fila)
    return {"pendientes": pendientes, "existentes": existentes, "deduplicadas": deduplicadas}


def cruzar(piezas: List[Dict], publicados: Set[str]) -> Dict:
    faltantes, ya = [], []
    for p in piezas: (ya if p["clave"].upper() in publicados else faltantes).append(p)
    return {"total_catalogo": len(piezas), "ya_publicadas": len(ya), "faltantes": len(faltantes),
            "piezas_faltantes": faltantes, "piezas_publicadas": ya}
