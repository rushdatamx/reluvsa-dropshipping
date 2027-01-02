"""
Plantilla de carga de Amazon (Seller Central MX) — lectura y llenado.

Contrato completo: docs/amazon-publicaciones-masivas.md.

🔴 La plantilla NO se genera desde cero (a diferencia de la de Mercado Libre): la
fila 1 oculta trae `settings=…` con la cuenta de vendedor, la fecha y el árbol de
categorías, y Amazon la usa para validar el archivo. Por eso Gaby sube SU plantilla
vigente cada vez y aquí sólo se llena una copia.

🔴 Las columnas se ubican por la CLAVE de atributo de la fila 5
(`item_name[marketplace_id=…][language_tag=es_MX]#1.value`), nunca por posición:
Amazon reordena y agrega columnas entre versiones.

Estructura de la hoja `Plantilla` (medida sobre la plantilla real, 2026-11-26):
  fila 1 settings (oculta) · fila 3 grupos · fila 4 etiquetas visibles ·
  fila 5 claves de atributo (oculta) · fila 6 ejemplo de Amazon · fila 7 aviso
  "No elimines esta fila" · fila 8 en adelante: datos.
"""
import re
from dataclasses import dataclass, field
from typing import Dict, List, Tuple

import openpyxl

HOJA = "Plantilla"
FILA_ETIQUETAS = 4
FILA_CLAVES = 5
FILA_DATOS = 8
HOJA_POR_CORREGIR = "Por corregir (no subir)"
HOJA_REVISAR = "Revisar compatibilidades"
TIPO_PRODUCTO = "AUTO_PART"

# Claves (sin marketplace/idioma) que debe traer cualquier versión de la plantilla.
CLAVES_OBLIGATORIAS = (
    "contribution_sku#1.value", "product_type#1.value", "item_name#1.value",
    "brand#1.value", "amzn1.volt.ca.product_id_type", "amzn1.volt.ca.product_id_value",
    "product_description#1.value", "bullet_point#1.value", "country_of_origin#1.value",
    "fulfillment_availability#1.quantity",
    "purchasable_offer[audience=ALL]#1.our_price#1.schedule#1.value_with_tax",
)

_CORCHETE_CONTEXTO = re.compile(r"\[(?:marketplace_id|language_tag)=[^\]]*\]")


def clave_base(clave: str) -> str:
    """Quita marketplace e idioma: la clave queda estable entre cuentas/versiones."""
    return _CORCHETE_CONTEXTO.sub("", str(clave or "").strip())


def _texto(valor) -> str:
    return "" if valor is None else str(valor).strip()


@dataclass
class PlantillaAmazon:
    columnas: Dict[str, int]                       # clave base -> columna (1-based)
    valores_validos: Dict[str, List[str]] = field(default_factory=dict)  # etiqueta -> valores
    nodos: List[str] = field(default_factory=list)  # "Ruta > … (id)" tal como lo acepta Amazon

    def validos(self, prefijo: str) -> List[str]:
        """Valores válidos cuya etiqueta empieza con `prefijo` (p.ej. 'Marca')."""
        for etiqueta, valores in self.valores_validos.items():
            if etiqueta.split(" - [")[0].strip() == prefijo:
                return valores
        return []


def _error():
    return ValueError("El archivo no es la plantilla de carga de Amazon: descárgala de Seller Central "
                      "(Agregar productos mediante carga, categoría Autopartes) y súbela sin modificar.")


def _leer_valores_validos(wb) -> Dict[str, List[str]]:
    if "Valores válidos" not in wb.sheetnames:
        return {}
    resultado = {}
    for fila in wb["Valores válidos"].iter_rows(values_only=True):
        valores = [_texto(v) for v in fila if _texto(v)]
        if len(valores) >= 2:
            resultado[valores[0]] = valores[1:]
    return resultado


def leer_plantilla(ruta) -> PlantillaAmazon:
    """Valida la plantilla y devuelve el mapa de columnas y las listas válidas."""
    try:
        wb = openpyxl.load_workbook(ruta, read_only=True, data_only=True)
    except Exception:
        raise _error()
    try:
        if HOJA not in wb.sheetnames:
            raise _error()
        ws = wb[HOJA]
        filas = list(ws.iter_rows(min_row=1, max_row=FILA_CLAVES, values_only=True))
        if len(filas) < FILA_CLAVES or not _texto(filas[0][0] if filas[0] else "").startswith("settings="):
            raise _error()
        columnas = {}
        for i, valor in enumerate(filas[FILA_CLAVES - 1], 1):
            clave = clave_base(valor)
            if clave and clave not in columnas:
                columnas[clave] = i
        if any(c not in columnas for c in CLAVES_OBLIGATORIAS):
            raise _error()
        valores = _leer_valores_validos(wb)
        plantilla = PlantillaAmazon(columnas, valores)
        if TIPO_PRODUCTO not in plantilla.validos("Tipo de producto"):
            raise ValueError("La plantilla de Amazon no es de la categoría Autopartes (AUTO_PART). "
                             "Descárgala para esa categoría en Seller Central.")
        plantilla.nodos = plantilla.validos("Nodos recomendados de búsqueda")
        return plantilla
    finally:
        wb.close()


def _escribir_fila(ws, numero, valores: Dict[str, object], columnas: Dict[str, int]):
    for clave, valor in valores.items():
        col = columnas.get(clave)
        if col is None or valor is None or valor == "":
            continue
        ws.cell(numero, col, valor)


def escribir_amazon(filas: List[Dict[str, object]], ruta_plantilla, destino,
                    por_corregir: List[Dict[str, object]] = (),
                    revision: List[Tuple[str, str, str, str]] = ()) -> int:
    """Llena una COPIA de la plantilla desde la fila 8, por clave de atributo.

    `filas` y `por_corregir` son dicts {clave_base: valor}. Las filas 1–7, las
    hojas ocultas, los nombres definidos y las validaciones se conservan.
    Las fichas por corregir van a una hoja aparte que Gaby revisa y NO sube.
    `revision`: (SKU, título, vehículo, dónde quedó) de las fichas cuyos vehículos no
    caben en las 5 viñetas; esas fichas SÍ van en `Plantilla`.
    """
    plantilla = leer_plantilla(ruta_plantilla)
    wb = openpyxl.load_workbook(ruta_plantilla)
    ws = wb[HOJA]
    # La fila 8 trae los valores precargados del perfil de la cuenta: se limpia y
    # cada constante se escribe explícitamente en todas las fichas.
    for fila in ws.iter_rows(min_row=FILA_DATOS, max_row=ws.max_row):
        for celda in fila:
            if celda.value is not None:
                celda.value = None
    for n, valores in enumerate(filas, FILA_DATOS):
        _escribir_fila(ws, n, valores, plantilla.columnas)

    if HOJA_POR_CORREGIR in wb.sheetnames:
        del wb[HOJA_POR_CORREGIR]
    hoja = wb.create_sheet(HOJA_POR_CORREGIR)
    hoja.cell(1, 1, "Estas fichas NO caben en el límite de título de Amazon. Corrige el título "
                    "y cópialas a la hoja Plantilla; esta hoja no se sube.")
    for clave, col in plantilla.columnas.items():
        hoja.cell(2, col, ws.cell(FILA_ETIQUETAS, col).value)
        hoja.cell(3, col, ws.cell(FILA_CLAVES, col).value)
    for n, valores in enumerate(por_corregir, 4):
        _escribir_fila(hoja, n, valores, plantilla.columnas)
    hoja.freeze_panes = "A4"

    if HOJA_REVISAR in wb.sheetnames:
        del wb[HOJA_REVISAR]
    hoja = wb.create_sheet(HOJA_REVISAR)
    hoja.append(["Vehículos de las fichas que no caben en las 5 viñetas. «No cupo» = no sale en la ficha. "
                 "Para quitar o cambiar alguno, edita la ficha en la hoja Plantilla; esta hoja no se sube."])
    hoja.append(["SKU", "Título", "Vehículo", "Dónde quedó"])
    for fila in revision:
        hoja.append(list(fila))
    hoja.auto_filter.ref = f"A2:D{max(hoja.max_row, 2)}"
    hoja.freeze_panes = "A3"
    for letra, ancho in (("A", 22), ("B", 75), ("C", 50), ("D", 14)):
        hoja.column_dimensions[letra].width = ancho

    wb.active = wb.sheetnames.index(HOJA)
    wb.save(destino)
    return len(filas)
