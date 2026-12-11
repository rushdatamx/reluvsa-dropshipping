"""Fotos VAZLO: export del almacenamiento de AutoAzur (``imagenes-vazlo.xlsx``).

El libro trae ``NOMBRE`` y ``URL`` de TODO el contenedor de AutoAzur: además
de la carpeta ``VAZLO`` vienen ESAEVER, GONHER, MICHELLE, LLANTAS, etc. Por eso
sólo se aceptan URLs cuya carpeta inmediata sea ``VAZLO`` (medido 2026-12-11:
sin ese filtro, focos ESAEVER ``1157.png`` cruzaban con SKU de SOPORTE).

🔴 Los SKU de VAZLO llevan guion (``20-039``): NO se usa la regla ``SKU-2`` de
CAUPLAS/AG, porque ``20-039`` se leería como el SKU ``20`` foto 39. El nombre
completo es Imagen1; ``SKU (n)`` (como duplica AutoAzur/Windows) es Imagen n+1.
"""
import re
from pathlib import PurePath
from typing import Dict, Iterable, List, Tuple
from urllib.parse import unquote, urlsplit

import openpyxl

from services.parser_catalogo import _normalizar, _texto

HOST = "stoautoazurprod.blob.core.windows.net"
CARPETA = "VAZLO"
EXTENSIONES = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
_COPIA = re.compile(r"^(.*?)\s+\((\d+)\)$")


def _sku(valor) -> str:
    texto = _texto(valor).strip()
    return (texto[:-2] if texto.endswith(".0") else texto).upper()


def _carpeta_vazlo(url: str) -> bool:
    try:
        partes = urlsplit(url)
    except ValueError:
        return False
    segmentos = [unquote(s) for s in partes.path.split("/") if s]
    return (partes.hostname or "").casefold() == HOST and len(segmentos) >= 2 \
        and segmentos[-2].upper() == CARPETA


def leer_imagenes_vazlo(ruta, skus_master: Iterable[str]) -> Tuple[Dict[str, List[str]], Dict[str, int]]:
    """Devuelve ``{SKU: [Imagen1..Imagen10]}`` y el resumen del cruce.

    Las estadísticas son de cruce; HTTPS/host/tipo/resolución se validan una
    sola vez al generar el Excel (``validacion_imagenes.filtrar_imagenes``).
    """
    try:
        wb = openpyxl.load_workbook(ruta, data_only=True, read_only=True)
    except Exception as exc:
        raise ValueError("No pude leer el archivo de fotos VAZLO: debe ser el .xlsx con NOMBRE y URL.") from exc
    skus = {_sku(s) for s in skus_master if _sku(s)}
    galerias: Dict[str, List[str]] = {}
    resumen = {"skus_con_fotos": 0, "urls_detectadas": 0, "urls_validas": 0,
               "urls_omitidas": 0, "urls_sin_match": 0, "urls_otra_carpeta": 0,
               "sku_master_sin_foto": 0}
    try:
        filas = wb.worksheets[0].iter_rows(values_only=True)
        header = next(filas, None) or ()
        cols = {_normalizar(x): i for i, x in enumerate(header) if _texto(x)}
        col_nombre = next((cols[k] for k in ("nombre", "name") if k in cols), None)
        col_url = cols.get("url")
        if col_nombre is None or col_url is None:
            raise ValueError("El archivo de fotos VAZLO debe incluir las columnas NOMBRE y URL.")
        for fila in filas:
            def valor(i):
                return fila[i] if i < len(fila) else None
            url = _texto(valor(col_url)).strip()
            if not url:
                continue
            resumen["urls_detectadas"] += 1
            nombre = PurePath(_texto(valor(col_nombre)).strip().replace("\\", "/"))
            if not _carpeta_vazlo(url) or nombre.suffix.lower() not in EXTENSIONES:
                resumen["urls_otra_carpeta"] += 1
                resumen["urls_omitidas"] += 1
                continue
            stem = nombre.stem.strip()
            sku, posicion = (stem.upper(), 1) if stem.upper() in skus else (None, None)
            if sku is None:
                copia = _COPIA.match(stem)
                if copia and copia.group(1).strip().upper() in skus:
                    sku, posicion = copia.group(1).strip().upper(), int(copia.group(2)) + 1
            if sku is None:
                resumen["urls_sin_match"] += 1
                resumen["urls_omitidas"] += 1
                continue
            if posicion > 10:
                resumen["urls_omitidas"] += 1
                continue
            galeria = galerias.setdefault(sku, [""] * 10)
            # La primera fila es canónica: no se adivina entre dos URLs por posición.
            if url in galeria or galeria[posicion - 1]:
                resumen["urls_omitidas"] += 1
                continue
            galeria[posicion - 1] = url
            resumen["urls_validas"] += 1
    finally:
        wb.close()
    galerias = {sku: fotos for sku, fotos in galerias.items() if any(fotos)}
    resumen["skus_con_fotos"] = len(galerias)
    resumen["sku_master_sin_foto"] = len(skus - set(galerias))
    return galerias, resumen


def asignar_imagenes_vazlo(filas, galerias: Dict[str, List[str]]) -> None:
    """La misma galería va a todas las publicaciones del SKU."""
    for fila in filas:
        fila.imagenes = list(galerias.get(_sku(fila.sku), []))
