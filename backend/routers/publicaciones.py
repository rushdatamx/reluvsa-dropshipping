"""
Módulo 2 — Publicaciones masivas (admin).

Convierte el catálogo de un proveedor en la plantilla .xlsx que Gaby sube a
Mercado Libre. NO toca la API de ML ni los datos del Módulo 1: es un
transformador Excel -> Excel, todo en memoria/temporal.

Flujo de 3 pasos que ve Gaby:
  1. POST /api/publicaciones/analizar  -> catálogo (+ publicaciones ML opcional)
  2. revisa el cruce: cuántas faltan, por línea de producto
  3. POST /api/publicaciones/generar   -> descarga el .xlsx listo para ML
"""
import json
import logging
import math
import shutil
import tempfile
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from database import get_db
from models import UserInfo
from routers.auth import require_admin
from services.generador_plantilla import (
    ConfiguracionProveedor, escribir_xlsx, generar_filas, generar_filas_con_reporte,
)
from services.imagenes_cauplas import asignar_imagenes_cauplas, leer_imagenes_cauplas
from services.imagenes_ag import asignar_imagenes_ag, leer_imagenes_ag
from services.imagenes_vazlo import asignar_imagenes_vazlo, leer_imagenes_vazlo
from services import kits_vazlo
from services.parser_catalogo import (cruzar, cruzar_variantes, leer_catalogo_detallado,
                                      leer_publicaciones, leer_skus_publicados)
from services.perfiles_catalogo import perfil_de, proveedores_soportados
from services.precio_publicacion import ParametrosPrecio, envio_pendiente
from services.validacion_imagenes import filtrar_imagenes
from services.historial_publicaciones import (RETENCION_DIAS, listar as listar_reportes, purgar_vencidos,
                                              registrar as registrar_reporte, ruta_para_descarga)
from services.generador_amazon import (ConfiguracionAmazon, fila_plantilla, generar_fichas_amazon,
                                       proxies_imagenes)
from services.plantilla_amazon import escribir_amazon, leer_plantilla

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/publicaciones", tags=["publicaciones"])

# Formatos master: generan una fila por variante y cruzan SKU + título.
FORMATOS_MASTER = {"master_kg", "master_cauplas", "master_kims", "master_gonher",
                   "master_ag", "master_difrisa", "master_vazlo", "master_spr"}
# Formatos cuyo Producto vive en CADA compatibilidad (un SKU puede tener varios).
FORMATOS_PRODUCTO_POR_COMPAT = {"master_cauplas", "master_gonher", "master_vazlo"}

TMP_DIR = Path(tempfile.gettempdir()) / "reluvsa_publicaciones"
TMP_DIR.mkdir(parents=True, exist_ok=True)


def _guardar_tmp(file: UploadFile) -> Path:
    suffix = Path(file.filename or "catalogo.xlsx").suffix or ".xlsx"
    fd, ruta = tempfile.mkstemp(suffix=suffix, dir=TMP_DIR)
    with open(fd, "wb") as out:
        shutil.copyfileobj(file.file, out)
    return Path(ruta)


def _perfil_o_400(codigo_bodega: str):
    perfil = perfil_de(codigo_bodega)
    if perfil is None:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Todavía no hay un perfil de catálogo para «{codigo_bodega}». "
                f"Hoy están listos: {', '.join(proveedores_soportados())}. "
                "Cada proveedor manda su información distinta, así que hay que "
                "configurar cómo viene su Excel."
            ),
        )
    return perfil


def _leer_o_400(ruta, perfil):
    try:
        resultado = leer_catalogo_detallado(ruta, perfil)
    except KeyError:
        raise HTTPException(
            status_code=400,
            detail=(f"El archivo no tiene la hoja «{perfil.nombre_hoja}» que "
                    f"esperamos del catálogo de {perfil.codigo_bodega}."),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="No pude leer este archivo como Excel. Verifica que sea el catálogo del proveedor.",
        )
    if not resultado.piezas:
        if resultado.formato in {"master_difrisa", "master_vazlo", "master_spr"}:
            motivos = Counter(error.get("motivo", "Registro inválido") for error in resultado.errores)
            detalle = "; ".join(f"{motivo}: {cantidad}" for motivo, cantidad in motivos.most_common(4))
            raise HTTPException(status_code=400, detail=(
                f"Leí los encabezados {perfil.codigo_bodega}, pero no quedaron piezas con compatibilidades utilizables. "
                f"{detalle or 'Revisa las filas de compatibilidad.'}"
            ))
        if perfil.codigo_bodega == "AG" and resultado.formato == "master_ag":
            motivos = Counter(error.get("motivo", "Registro inválido") for error in resultado.errores)
            detalle = "; ".join(f"{motivo}: {cantidad}" for motivo, cantidad in motivos.most_common(4))
            if not detalle:
                detalle = "No se encontraron filas de datos debajo de los encabezados."
            raise HTTPException(
                status_code=400,
                detail=f"Leí el catálogo AG, pero no quedaron productos utilizables. {detalle}",
            )
        raise HTTPException(
            status_code=400,
            detail=("No encontré piezas en el archivo. ¿Es el catálogo de "
                    f"{perfil.codigo_bodega}? Esperamos la clave en la columna "
                    f"{chr(65 + perfil.col_clave)}."),
        )
    formato_esperado = {"AG": "master_ag", "CAUPLAS": "master_cauplas", "KIM": "master_kims",
                        "GONHER": "master_gonher", "DIFIRSA": "master_difrisa",
                        "VAZLO": "master_vazlo", "SPR": "master_spr"}.get(perfil.codigo_bodega)
    if formato_esperado and resultado.formato != formato_esperado:
        raise HTTPException(
            status_code=400,
            detail=f"Este archivo no corresponde al master de {perfil.codigo_bodega}.",
        )
    if resultado.formato == "master_cauplas" and perfil.codigo_bodega != "CAUPLAS":
        raise HTTPException(
            status_code=400,
            detail="Este archivo parece ser el master de CAUPLAS; selecciona CAUPLAS como proveedor.",
        )
    if resultado.formato == "master_ag" and perfil.codigo_bodega != "AG":
        raise HTTPException(status_code=400, detail="Este archivo parece ser el master de AG; selecciona ARGENPARTS.")
    if resultado.formato == "master_kims" and perfil.codigo_bodega != "KIM":
        raise HTTPException(status_code=400,
                            detail="Este archivo parece ser el master de KIMS; selecciona KIMS como proveedor.")
    if resultado.formato == "master_gonher" and perfil.codigo_bodega != "GONHER":
        raise HTTPException(status_code=400,
                            detail="Este archivo parece ser el master de GONHER; selecciona GONHER como proveedor.")
    return resultado


def _validar_tipo_ag(resultado, tipo_ag):
    """Valida la opción AG elegida; solicitudes antiguas conservan autodetección."""
    if not tipo_ag:
        return
    if tipo_ag not in {"individuales", "kits"}:
        raise HTTPException(status_code=400, detail="La opción de catálogo AG no es válida.")
    es_kits = any(p.get("tipo_ag") == "combos" for p in resultado.piezas)
    esperado = "kits" if es_kits else "individuales"
    if esperado != tipo_ag:
        catalogo = "Combos por aplicaciones AG.xlsx" if tipo_ag == "kits" else "Master AG.xlsx"
        opcion = "Kits AG" if tipo_ag == "kits" else "Productos individuales AG"
        raise HTTPException(status_code=400,
            detail=f"{opcion} requiere {catalogo}; el archivo cargado corresponde a la otra opción de AG.")


def _leer_fotos_vazlo(archivo: UploadFile, piezas):
    ruta = _guardar_tmp(archivo)
    try:
        return leer_imagenes_vazlo(ruta, (p["clave"] for p in piezas))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        ruta.unlink(missing_ok=True)


@router.get("/proveedores")
def listar_proveedores_soportados(_=Depends(require_admin)):
    """Proveedores con perfil de catálogo listo."""
    return {
        "soportados": proveedores_soportados(),
        "marcas": {codigo: perfil_de(codigo).marca_ml for codigo in proveedores_soportados()},
        "nombres": {**{codigo: codigo for codigo in proveedores_soportados()}, "KIM": "KIMS", "AG": "ARGENPARTS"},
        "envio_pendiente": envio_pendiente(),
    }


# 🔴 analizar y generar son `def`, NO `async def`: hacen trabajo de CPU pesado
# (VAZLO ~128k variantes) y en el event loop trababan todo el portal, login
# incluido (2026-12-04). Con `def`, FastAPI los corre en un hilo aparte.
# --- Kits VAZLO (docs/kits-vazlo-portal.md) ----------------------------------

def _es_kits_vazlo(perfil, tipo_vazlo) -> bool:
    """`tipo_vazlo` = individuales | kits; vacío = individuales (llamadas antiguas)."""
    tipo = (tipo_vazlo or "").strip().lower()
    if tipo and tipo not in {"individuales", "kits"}:
        raise HTTPException(status_code=400, detail="La opción de catálogo VAZLO no es válida.")
    if tipo == "kits" and perfil.codigo_bodega != "VAZLO":
        raise HTTPException(status_code=400, detail="Los kits sólo aplican para VAZLO.")
    return tipo == "kits"


def _preparar_kits_vazlo(ruta_cat, imagenes_vazlo):
    """Lee el master, arma los kits (regla aprobada), deja sólo los que tienen costo y stock
    en TODAS sus piezas y cruza las fotos por pieza.

    -> (filas_master, descartadas, kits, aplica, fotos, resumen_fotos, valores, excluidos)
    """
    try:
        filas_master, descartadas, a_mx, datos_piezas = kits_vazlo.leer_master(ruta_cat, con_datos=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not filas_master:
        raise HTTPException(status_code=400, detail="El master VAZLO no trae filas con años válidos.")
    kits, aplica = kits_vazlo.generar(filas_master)
    if not kits:
        raise HTTPException(status_code=400, detail="Con este master no se arma ningún kit.")
    # 🔴 Un kit sin costo o stock en alguna pieza NO se crea (ni código ni kit_componentes).
    kits, valores, excluidos = kits_vazlo.filtrar_kits_con_datos(kits, datos_piezas, a_mx)
    if not kits:
        raise HTTPException(status_code=400, detail=(
            "Ningún kit tiene costo (Precio) y stock (Existencias) en todas sus piezas. "
            "Llena esas columnas en la primera pestaña del master VAZLO: el precio del kit es la "
            "suma del costo de sus piezas y su cantidad sale de la pieza con menos stock."))
    fotos, resumen_fotos = {}, None
    if imagenes_vazlo:
        skus = {f["sku"] for f in filas_master}
        galerias, resumen_fotos = _leer_fotos_vazlo_skus(imagenes_vazlo, skus | set(a_mx))
        fotos = kits_vazlo.fotos_por_pieza(galerias, skus, a_mx)
    return filas_master, descartadas, kits, aplica, fotos, resumen_fotos, valores, excluidos


def _errores_kits_sin_datos(excluidos):
    """Una fila por pieza que impide crear kits (lo que Gaby tiene que corregir)."""
    por_pieza = {}
    for _, sku, motivo in excluidos:
        motivo_previo, n = por_pieza.get(sku, (motivo, 0))
        por_pieza[sku] = (motivo_previo, n + 1)
    return [{"fila": None, "clave": sku, "armadora": "", "modelo": "", "anio": "", "inicio": "",
             "fin": "", "motivo": f"{motivo}: no se crean {n} kit{'s' if n != 1 else ''} con esta pieza"}
            for sku, (motivo, n) in sorted(por_pieza.items(), key=lambda kv: (-kv[1][1], kv[0]))]


def _leer_fotos_vazlo_skus(archivo: UploadFile, skus):
    ruta = _guardar_tmp(archivo)
    try:
        return leer_imagenes_vazlo(ruta, skus)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        ruta.unlink(missing_ok=True)


def _cruce_publicadas(filas, ruta_pub):
    if not ruta_pub:
        return filas, 0, 0
    try:
        publicados = leer_publicaciones(ruta_pub)
    except Exception:
        raise HTTPException(status_code=400, detail=("No pude leer el reporte de Publicaciones de "
                                                     "Mercado Libre. Debe ser el Excel que descargas de ML."))
    cruce = cruzar_variantes(filas, publicados)
    return cruce["pendientes"], len(cruce["existentes"]), cruce["deduplicadas"]


def _analizar_kits_vazlo(perfil, ruta_cat, ruta_pub, imagenes_vazlo):
    """Sólo cuenta. 🔴 No escribe en la BD: los códigos nuevos se muestran provisionales y
    se registran hasta generar la plantilla."""
    filas_master, descartadas, kits, aplica, fotos, resumen_fotos, valores, excluidos = _preparar_kits_vazlo(
        ruta_cat, imagenes_vazlo)
    with get_db() as conn:
        codigos = kits_vazlo.codigos_provisionales(conn, kits)
        nuevos = len({kits_vazlo.firma(k) for k in kits} - set(kits_vazlo.codigos_existentes(conn)))
    res = kits_vazlo.filas_publicacion(kits, aplica, codigos, fotos, valores=valores)
    errores = _errores_kits_sin_datos(excluidos)
    pendientes, existentes, dedup = _cruce_publicadas(res.filas, ruta_pub)
    faltantes_por_linea = Counter(f.linea for f in pendientes)
    por_linea = []
    for linea, st in sorted(res.por_linea.items()):
        por_linea.append({"linea": linea, "producto": linea, "piezas": st["kits"],
                          "compatibilidades": st["publicaciones"] + st["titulos_por_corregir"],
                          "kits_por_revisar": st["kits_por_revisar"],
                          "publicaciones": st["publicaciones"],
                          "publicaciones_faltantes": faltantes_por_linea.get(linea, 0)})
    piezas = {s for comps, _ in kits.values() for s in comps}
    return {
        "proveedor": "VAZLO", "formato": "kits_vazlo", "cruce_realizado": ruta_pub is not None,
        "filas_master": len(filas_master) + descartadas, "total_catalogo": len(kits),
        "sku_unicos": len(kits), "compatibilidades_validas": len(res.filas) + len(res.titulos_por_corregir),
        "compatibilidades_invalidas": descartadas, "duplicados_descartados": 0,
        "precio_presente": True, "sku_sin_precio": 0, "sku_precio_inconsistente": 0,
        "variantes_estimadas": len(res.filas), "variantes_existentes": existentes,
        "variantes_faltantes": len(pendientes), "variantes_deduplicadas": res.deduplicadas + dedup,
        "variantes_excluidas": len(res.titulos_por_corregir), "publicaciones_estimadas": len(pendientes),
        "ya_publicadas": existentes, "faltantes": len(pendientes), "aplicaciones_truncadas": 0,
        "envio_pendiente": envio_pendiente(), "errores_total": len(errores), "errores": errores[:200],
        "por_linea": por_linea, "por_sistema": [],
        "kits": {"total": len(kits), "por_revisar": sum(1 for _, alt in kits.values() if alt),
                 "publicaciones_por_revisar": len(res.por_revisar),
                 "titulos_por_corregir": len(res.titulos_por_corregir),
                 "piezas_distintas": len(piezas), "codigos_nuevos": nuevos,
                 "excluidos_sin_datos": len(excluidos), "piezas_sin_datos": len(errores),
                 **kits_vazlo.resumen_fotos(kits, fotos)},
        **({"fotos": {**resumen_fotos, "minimo_pixeles": perfil.minimo_pixeles_imagenes}}
           if resumen_fotos is not None else {}),
    }


def _generar_kits_vazlo(ruta_cat, ruta_pub, imagenes_vazlo, lineas, descripcion_base, categoria_ml,
                        params_precio=None):
    """Asigna los KVZ permanentes, carga kit -> piezas al Módulo 1 y arma las filas.

    🔴 La carga al Módulo 1 NO es accesoria (a diferencia del historial): un kit publicado
    sin sus piezas en kit_componentes deja sus facturas sin cruzar. Si falla, la descarga
    falla con un mensaje claro.
    """
    _, _, kits, aplica, fotos, resumen_fotos, valores, _ = _preparar_kits_vazlo(ruta_cat, imagenes_vazlo)
    params_precio = params_precio or ParametrosPrecio()
    elegidas = None
    if lineas.strip():
        try:
            elegidas = [str(l) for l in json.loads(lineas)]
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="El filtro de líneas no es una lista válida.")
    try:
        with get_db() as conn:
            proveedor_id = kits_vazlo.proveedor_id_vazlo(conn)
            if proveedor_id is None:
                raise RuntimeError("No existe el proveedor VAZLO en la base de datos.")
            codigos = kits_vazlo.asignar_codigos(conn, kits)
            kits_vazlo.cargar_componentes(conn, kits, codigos, proveedor_id)
    except Exception:
        logger.exception("No se pudieron registrar los kits VAZLO")
        raise HTTPException(status_code=500, detail=(
            "No pude registrar los códigos de los kits ni sus piezas para el Módulo 1, así que "
            "no generé la plantilla (sin esas piezas las facturas de VAZLO no cruzarían). "
            "Intenta de nuevo; si se repite, avísale a soporte."))
    res = kits_vazlo.filas_publicacion(kits, aplica, codigos, fotos, elegidas or None, descripcion_base,
                                       valores=valores, params_precio=params_precio)
    filas, _, _ = _cruce_publicadas(res.filas, ruta_pub)
    if not filas and not res.titulos_por_corregir and not res.por_revisar:
        raise HTTPException(status_code=400, detail="No quedaron kits por publicar con esos filtros.")
    config = ConfiguracionProveedor(codigo_bodega="VAZLO", descripcion_base=descripcion_base,
                                    marca=kits_vazlo.MARCA_KITS, categoria_ml=categoria_ml,
                                    params_precio=params_precio)
    # Pestaña «Componentes de kits»: sólo los kits que quedaron en alguna hoja del archivo.
    ubicaciones = {}
    for hoja, skus in (("Publicaciones", (f.sku for f in filas)),
                       ("Títulos por corregir", (t["sku"] for t in res.titulos_por_corregir)),
                       ("Kits por revisar", (f.sku for f, _ in res.por_revisar))):
        for sku in skus:
            ubicaciones.setdefault(sku, set()).add(hoja)
    componentes = kits_vazlo.filas_componentes(kits, codigos, ubicaciones)
    return filas, res.titulos_por_corregir, res.por_revisar, resumen_fotos, config, componentes


# --- Amazon (docs/amazon-publicaciones-masivas.md) ----------------------------
# 🔴 Rama aparte: la de Mercado Libre no se toca. Una ficha por SKU (en Amazon el
# SKU no se repite), la plantilla la sube Gaby y se llena por clave de atributo.
MARKETPLACES = {"ml", "amazon"}


def _marketplace_o_400(marketplace: str) -> str:
    valor = (marketplace or "ml").strip().lower()
    if valor not in MARKETPLACES:
        raise HTTPException(status_code=400, detail="El destino debe ser Mercado Libre o Amazon.")
    return valor


def _plantilla_amazon_o_400(archivo: UploadFile):
    if not archivo:
        raise HTTPException(status_code=400,
                            detail="Para Amazon sube la plantilla de carga que descargas de Seller Central (.xlsx).")
    ruta = _guardar_tmp(archivo)
    try:
        return ruta, leer_plantilla(ruta)
    except ValueError as exc:
        ruta.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc))


def _galerias(perfil, piezas, imagenes_cauplas, imagenes_ag, imagenes_vazlo):
    """(galerías, función de asignación, resumen) con los mismos lectores que ML."""
    if perfil.codigo_bodega == "CAUPLAS":
        try:
            galerias, resumen = leer_imagenes_cauplas(imagenes_cauplas.file.read(), (p["clave"] for p in piezas))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return galerias, asignar_imagenes_cauplas, resumen
    if perfil.codigo_bodega == "AG":
        ruta = _guardar_tmp(imagenes_ag)
        try:
            galerias, resumen = leer_imagenes_ag(ruta, (p["clave"] for p in piezas),
                exact_only=any(p.get("tipo_ag") == "combos" for p in piezas))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        finally:
            ruta.unlink(missing_ok=True)
        return galerias, asignar_imagenes_ag, resumen
    if perfil.codigo_bodega == "VAZLO" and imagenes_vazlo:
        galerias, resumen = _leer_fotos_vazlo(imagenes_vazlo, piezas)
        return galerias, asignar_imagenes_vazlo, resumen
    return None, None, None


def _filtrar_piezas_amazon(lectura, piezas, lineas, sistemas):
    """Mismos filtros que ML; en formatos con producto por compatibilidad la ficha
    toma el producto de la línea elegida."""
    if lineas.strip():
        try:
            elegidas = {l.strip().upper() for l in json.loads(lineas)}
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(status_code=400, detail="El filtro de líneas no es una lista válida.")
        if elegidas:
            if lectura.formato in FORMATOS_PRODUCTO_POR_COMPAT:
                campo = "linea" if lectura.formato == "master_gonher" else "producto"
                filtradas = []
                for pieza in piezas:
                    compat = [c for c in pieza.get("compatibilidades", []) if (c.get(campo) or "").upper() in elegidas]
                    if compat:
                        linea = compat[0].get(campo) or pieza.get("linea", "")
                        filtradas.append({**pieza, "compatibilidades": compat, "linea": linea,
                                          "producto": compat[0].get("producto") or linea})
                piezas = filtradas
            else:
                piezas = [p for p in piezas if (p["linea"] or "").upper() in elegidas]
    if sistemas.strip():
        if lectura.formato != "master_kims":
            raise HTTPException(status_code=400, detail="El filtro de sistemas sólo aplica para KIMS.")
        try:
            elegidos = {s.strip().upper() for s in json.loads(sistemas) if isinstance(s, str)}
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="El filtro de sistemas no es una lista válida.")
        if elegidos:
            piezas = [p for p in piezas if elegidos & {s.upper() for s in p.get("sistemas", [])}]
    return piezas


def _config_amazon(perfil, plantilla, marca="", descripcion_base="", nodo="", tiempo_tramitacion=3,
                   tipo_cambio_usd=18.50, iva=0.16, utilidad=0.50, comision=0.15, envio=0.0):
    return ConfiguracionAmazon(
        codigo_bodega=perfil.codigo_bodega, marca=marca or perfil.marca_ml,
        descripcion_base=descripcion_base, nodo=nodo, tiempo_tramitacion=tiempo_tramitacion,
        tipo_cambio_usd=tipo_cambio_usd,
        params_precio=ParametrosPrecio(iva=iva, utilidad=utilidad, comision_ml=comision, envio_default=envio),
        posiciones_validas=tuple(plantilla.validos("Posición de la pieza del vehículo")),
    )


def _fichas_o_400(piezas, cfg):
    try:
        return generar_fichas_amazon(piezas, cfg)
    except ValueError as exc:                      # descripción base demasiado larga
        raise HTTPException(status_code=400, detail=str(exc))


def _analizar_amazon(perfil, ruta_cat, plantilla_amazon, imagenes_cauplas, imagenes_ag,
                     imagenes_vazlo, tipo_ag):
    ruta_pl, plantilla = _plantilla_amazon_o_400(plantilla_amazon)
    try:
        lectura = _leer_o_400(ruta_cat, perfil)
        if perfil.codigo_bodega == "AG":
            _validar_tipo_ag(lectura, tipo_ag)
        piezas = lectura.piezas
        _, _, resumen_fotos = _galerias(perfil, piezas, imagenes_cauplas, imagenes_ag, imagenes_vazlo)
        cfg = _config_amazon(perfil, plantilla)
        publicables, por_corregir, excluidas = _fichas_o_400(piezas, cfg)
        por_compat = lectura.formato in FORMATOS_PRODUCTO_POR_COMPAT
        campo = "linea" if lectura.formato == "master_gonher" else "producto"
        sku_ok = {f.sku.upper() for f in publicables}
        por_linea = []
        lineas = ({c.get(campo) for p in piezas for c in p.get("compatibilidades", []) if c.get(campo)}
                  if por_compat else {p["linea"] for p in piezas})
        for linea in sorted(l for l in lineas if l):
            pp = [p for p in piezas if (any(c.get(campo) == linea for c in p.get("compatibilidades", []))
                                         if por_compat else p["linea"] == linea)]
            n = sum(1 for p in pp if str(p["clave"]).upper() in sku_ok)
            por_linea.append({"linea": linea, "producto": linea, "piezas": len(pp),
                              "compatibilidades": sum(len(p.get("compatibilidades", [])) for p in pp),
                              "publicaciones": n, "publicaciones_faltantes": n})
        por_sistema = []
        if lectura.formato == "master_kims":
            for sistema in sorted({s for p in piezas for s in p.get("sistemas", [])}):
                sp = [p for p in piezas if sistema in p.get("sistemas", [])]
                por_sistema.append({"sistema": sistema, "productos": sorted({p["producto"] for p in sp}),
                    "piezas": len(sp), "compatibilidades": sum(len(p["compatibilidades"]) for p in sp),
                    "publicaciones_faltantes": sum(1 for p in sp if str(p["clave"]).upper() in sku_ok)})
        marcas_validas = {m.casefold() for m in plantilla.validos("Marca")}
        marcas = sorted({f.marca for f in publicables + por_corregir if f.marca})
        errores = lectura.errores + excluidas + [
            {"clave": f.sku, "motivo": f.motivo, "titulo": f.titulo} for f in por_corregir]
        return {
            "proveedor": perfil.codigo_bodega, "marketplace": "amazon", "formato": lectura.formato,
            "cruce_realizado": False, "filas_master": lectura.filas_master,
            "total_catalogo": len(piezas), "sku_unicos": lectura.sku_unicos_master or len(piezas),
            "fichas_estimadas": len(publicables), "publicaciones_estimadas": len(publicables),
            "faltantes": len(publicables), "variantes_faltantes": len(publicables),
            "por_corregir": len(por_corregir), "excluidas": len(excluidas),
            # Fichas cuyos vehículos no caben en las 5 viñetas (hoja «Revisar compatibilidades»).
            "por_revisar": sum(1 for f in publicables + por_corregir if f.revision),
            "vehiculos_sin_lugar": sum(1 for f in publicables + por_corregir
                                       for _v, donde in f.revision if donde == "No cupo"),
            "con_gtin": sum(1 for f in publicables if f.gtin_valor),
            "sin_gtin": sum(1 for f in publicables if not f.gtin_valor),
            "sin_precio": sum(1 for f in publicables if f.precio is None),
            "nodos": plantilla.nodos, "marcas": marcas,
            "marcas_no_registradas": [m for m in marcas if m.casefold() not in marcas_validas],
            "envio_pendiente": envio_pendiente(), "aplicaciones_truncadas": 0,
            "errores_total": len(errores), "errores": errores[:200],
            "por_linea": por_linea, "por_sistema": por_sistema,
            **({"fotos": {**resumen_fotos, "minimo_pixeles": perfil.minimo_pixeles_imagenes}}
               if resumen_fotos is not None else {}),
        }
    finally:
        ruta_pl.unlink(missing_ok=True)


def _generar_amazon(perfil, codigo_bodega, catalogo, ruta_cat, plantilla_amazon, imagenes_cauplas,
                    imagenes_ag, imagenes_vazlo, tipo_ag, descripcion_base, marca, nodo_amazon,
                    tiempo_tramitacion, iva, utilidad, comision_ml, envio, tipo_cambio_usd,
                    lineas, sistemas, user):
    if not 1 <= tiempo_tramitacion <= 30:
        raise HTTPException(status_code=400, detail="El tiempo de tramitación debe estar entre 1 y 30 días.")
    ruta_pl, plantilla = _plantilla_amazon_o_400(plantilla_amazon)
    try:
        nodo = (nodo_amazon or "").strip()
        if nodo and nodo not in plantilla.nodos:
            raise HTTPException(status_code=400, detail="El nodo de búsqueda no está en la plantilla de Amazon.")
        lectura = _leer_o_400(ruta_cat, perfil)
        if perfil.codigo_bodega == "AG":
            _validar_tipo_ag(lectura, tipo_ag)
        if lectura.formato == "master_kims" and (not math.isfinite(tipo_cambio_usd) or tipo_cambio_usd <= 0):
            raise HTTPException(status_code=400, detail="El tipo de cambio USD debe ser mayor que cero.")
        galerias, asignar, resumen_fotos = _galerias(perfil, lectura.piezas, imagenes_cauplas,
                                                     imagenes_ag, imagenes_vazlo)
        piezas = _filtrar_piezas_amazon(lectura, lectura.piezas, lineas, sistemas)
        if not piezas:
            raise HTTPException(status_code=400, detail="No quedaron piezas por publicar con esos filtros.")
        cfg = _config_amazon(perfil, plantilla, marca, descripcion_base, nodo, tiempo_tramitacion,
                             tipo_cambio_usd, iva, utilidad, comision_ml, envio)
        publicables, por_corregir, _excluidas = _fichas_o_400(piezas, cfg)
        if not publicables and not por_corregir:
            raise HTTPException(status_code=400, detail="Ninguna pieza generó una ficha de Amazon.")

        # Fotos: mismas galerías y misma validación (host exacto, HTTPS, resolución) que ML.
        fichas = publicables + por_corregir
        proxies = proxies_imagenes(fichas)
        if galerias is not None:
            asignar(proxies, galerias)
        imagenes = {"revisadas": 0, "validas": 0, "eliminadas": 0, "no_disponibles": 0,
                    "resolucion_insuficiente": 0, "dominio_no_autorizado": 0, "formato_no_verificable": 0}
        if any(any(isinstance(u, str) and u.strip() for u in p.imagenes) for p in proxies):
            try:
                imagenes = filtrar_imagenes(proxies, perfil.dominios_imagenes,
                                            minimo_pixeles=perfil.minimo_pixeles_imagenes)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        for ficha, proxy in zip(fichas, proxies):
            ficha.imagenes = [u for u in proxy.imagenes if isinstance(u, str) and u.strip()]

        fd, destino = tempfile.mkstemp(suffix=".xlsx", dir=TMP_DIR)
        Path(destino).unlink(missing_ok=True)
        escribir_amazon([fila_plantilla(f, cfg) for f in publicables], ruta_pl, destino,
                        [fila_plantilla(f, cfg) for f in por_corregir],
                        [(f.sku, f.titulo, vehiculo, donde) for f in fichas for vehiculo, donde in f.revision])
    finally:
        ruta_pl.unlink(missing_ok=True)

    nombre_archivo = f"amazon_{codigo_bodega.lower()}_{len(publicables)}.xlsx"
    ruta_servir, reporte_id, registro = Path(destino), None, None
    try:
        with get_db() as conn:
            purgar_vencidos(conn)
    except Exception:
        logger.exception("No se pudo purgar el historial de publicaciones")
    try:
        with get_db() as conn:
            registro = registrar_reporte(conn, destino, user, {
                "codigo_bodega": codigo_bodega, "marketplace": "amazon",
                "tipo_ag": tipo_ag if perfil.codigo_bodega == "AG" else "",
                "nombre_archivo": nombre_archivo, "publicaciones": len(publicables),
                "titulos_por_corregir": len(por_corregir), "catalogo_nombre": catalogo.filename,
                "filtros": {"lineas": json.loads(lineas) if lineas.strip() else [],
                            "sistemas": json.loads(sistemas) if sistemas.strip() else []},
                "config": {"marca": cfg.marca, "nodo": nodo, "tiempo_tramitacion": tiempo_tramitacion,
                           "iva": iva, "utilidad": utilidad, "comision": comision_ml, "envio": envio,
                           "tipo_cambio_usd": tipo_cambio_usd},
            })
        ruta_servir, reporte_id = registro["ruta"], registro["id"]
    except Exception:
        logger.exception("No se pudo guardar el reporte de Amazon en el historial")
        if registro and not Path(destino).exists():
            ruta_servir = registro["ruta"]
    limpieza = (BackgroundTask(Path(ruta_servir).unlink, missing_ok=True)
                if reporte_id is None and Path(ruta_servir).parent == TMP_DIR else None)
    return FileResponse(
        ruta_servir, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=nombre_archivo, background=limpieza,
        headers={
            "X-Reporte-Id": str(reporte_id or ""),
            "X-Amazon-Fichas": str(len(publicables)),
            "X-Amazon-Por-Corregir": str(len(por_corregir)),
            "X-Imagenes-Revisadas": str(imagenes["revisadas"]),
            "X-Imagenes-Validas": str(imagenes["validas"]),
            "X-Imagenes-Eliminadas": str(imagenes["eliminadas"]),
            "X-Imagenes-No-Disponibles": str(imagenes["no_disponibles"]),
            "X-Imagenes-Resolucion-Insuficiente": str(imagenes["resolucion_insuficiente"]),
            "X-Imagenes-Dominio-No-Autorizado": str(imagenes["dominio_no_autorizado"]),
            "X-Imagenes-Formato-No-Verificable": str(imagenes["formato_no_verificable"]),
            "X-Fotos-CAUPLAS-Detectadas": str((resumen_fotos or {}).get("urls_detectadas", 0)),
            "X-Fotos-CAUPLAS-Sin-Match": str((resumen_fotos or {}).get("urls_sin_match", 0)),
            "X-Fotos-AG-Detectadas": str((resumen_fotos or {}).get("urls_detectadas", 0)),
            "X-Fotos-AG-Sin-Match": str((resumen_fotos or {}).get("urls_sin_match", 0)),
            "X-Imagenes-Minimo-Pixeles": str(perfil.minimo_pixeles_imagenes),
        },
    )


@router.post("/analizar")
def analizar(
    codigo_bodega: str = Form(...),
    catalogo: UploadFile = File(...),
    publicaciones_ml: UploadFile = File(None),
    imagenes_cauplas: UploadFile = File(None),
    imagenes_ag: UploadFile = File(None),
    imagenes_vazlo: UploadFile = File(None),
    tipo_ag: str = Form(""),
    tipo_vazlo: str = Form(""),
    marketplace: str = Form("ml"),
    plantilla_amazon: UploadFile = File(None),
    _=Depends(require_admin),
):
    """Lee el catálogo y lo cruza contra lo ya publicado.

    `publicaciones_ml` es opcional: sin él se reporta el catálogo completo como
    faltante (no se asume que nada está publicado — se dice explícitamente que
    no se pudo cruzar).
    """
    perfil = _perfil_o_400(codigo_bodega)
    marketplace = _marketplace_o_400(marketplace)
    if marketplace == "amazon" and _es_kits_vazlo(perfil, tipo_vazlo):
        raise HTTPException(status_code=400, detail="Kits VAZLO aún no está disponible para Amazon.")
    if perfil.codigo_bodega == "CAUPLAS" and not imagenes_cauplas:
        raise HTTPException(status_code=400, detail="CAUPLAS requiere el Archivo de imágenes CAUPLAS (.csv).")
    if perfil.codigo_bodega != "CAUPLAS" and imagenes_cauplas:
        raise HTTPException(status_code=400, detail="El archivo de imágenes sólo aplica para CAUPLAS.")
    if perfil.codigo_bodega == "AG" and not imagenes_ag:
        raise HTTPException(status_code=400, detail="ARGENPARTS requiere el Archivo de fotos AG (.xlsx).")
    if perfil.codigo_bodega != "AG" and imagenes_ag:
        raise HTTPException(status_code=400, detail="El archivo de fotos AG sólo aplica para ARGENPARTS.")
    # VAZLO: el archivo de fotos es OPCIONAL (sin él, Imagen1–10 quedan vacías).
    if perfil.codigo_bodega != "VAZLO" and imagenes_vazlo:
        raise HTTPException(status_code=400, detail="El archivo de fotos VAZLO sólo aplica para VAZLO.")
    ruta_cat = _guardar_tmp(catalogo)
    ruta_pub = _guardar_tmp(publicaciones_ml) if publicaciones_ml else None

    try:
        if marketplace == "amazon":
            return _analizar_amazon(perfil, ruta_cat, plantilla_amazon, imagenes_cauplas,
                                    imagenes_ag, imagenes_vazlo, tipo_ag)
        if _es_kits_vazlo(perfil, tipo_vazlo):
            return _analizar_kits_vazlo(perfil, ruta_cat, ruta_pub, imagenes_vazlo)
        lectura = _leer_o_400(ruta_cat, perfil)
        if perfil.codigo_bodega == "AG": _validar_tipo_ag(lectura, tipo_ag)
        piezas = lectura.piezas
        fotos_cauplas = None
        if perfil.codigo_bodega == "CAUPLAS":
            try:
                fotos_cauplas, resumen_fotos = leer_imagenes_cauplas(
                    imagenes_cauplas.file.read(), (p["clave"] for p in piezas))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
        fotos_ag = None
        if perfil.codigo_bodega == "AG":
            ruta_fotos_ag = _guardar_tmp(imagenes_ag)
            try:
                fotos_ag, resumen_fotos = leer_imagenes_ag(ruta_fotos_ag, (p["clave"] for p in piezas),
                    exact_only=any(p.get("tipo_ag") == "combos" for p in piezas))
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))
            finally:
                ruta_fotos_ag.unlink(missing_ok=True)
        fotos_vazlo = None
        if perfil.codigo_bodega == "VAZLO" and imagenes_vazlo:
            fotos_vazlo, resumen_fotos = _leer_fotos_vazlo(imagenes_vazlo, piezas)

        publicados = set()
        if ruta_pub:
            try:
                publicados = (leer_publicaciones(ruta_pub) if lectura.formato in FORMATOS_MASTER
                              else leer_skus_publicados(ruta_pub))
            except Exception:
                raise HTTPException(
                    status_code=400,
                    detail=("No pude leer el reporte de Publicaciones de Mercado "
                            "Libre. Debe ser el Excel que descargas de ML."),
                )

        cfg = ConfiguracionProveedor(codigo_bodega=codigo_bodega)
        if lectura.formato in FORMATOS_MASTER:
            candidatos, reporte = generar_filas_con_reporte(piezas, cfg)
            cruce_v = cruzar_variantes(candidatos, publicados)
            filas = cruce_v["pendientes"]
            sku_publicados = {sku for sku, _ in publicados}
            por_producto = []
            por_compat = lectura.formato in FORMATOS_PRODUCTO_POR_COMPAT
            productos = ({producto for p in piezas for producto in p.get("lineas", [])} if por_compat
                         else {p["linea"] for p in piezas})
            for producto in sorted(productos):
                pp = [p for p in piezas if (producto in p.get("lineas", []) if por_compat
                                            else p["linea"] == producto)]
                cand = [f for f in candidatos if f.linea == producto]
                pend = [f for f in filas if f.linea == producto]
                por_producto.append({"linea": producto, "producto": producto, "piezas": len(pp),
                    "compatibilidades": (sum(1 for p in pp for c in p["compatibilidades"]
                            if c.get("linea" if lectura.formato == "master_gonher" else "producto") == producto)
                        if por_compat else sum(len(p["compatibilidades"]) for p in pp)),
                    "publicaciones": len(cand), "publicaciones_faltantes": len(pend)})
            errores = lectura.errores + reporte["exclusiones"]
            por_sistema = []
            if lectura.formato == "master_kims":
                for sistema in sorted({s for p in piezas for s in p.get("sistemas", [])}):
                    sp = [p for p in piezas if sistema in p.get("sistemas", [])]
                    productos_sistema = sorted({p["producto"] for p in sp})
                    por_sistema.append({"sistema": sistema, "productos": productos_sistema,
                        "piezas": len(sp), "compatibilidades": sum(len(p["compatibilidades"]) for p in sp),
                        "publicaciones_faltantes": sum(1 for f in filas if f.sku.upper() in
                            {p['clave'].upper() for p in sp})})
            return {"proveedor": codigo_bodega, "formato": lectura.formato,
                "cruce_realizado": ruta_pub is not None, "filas_master": lectura.filas_master,
                "total_catalogo": len(piezas), "sku_unicos": lectura.sku_unicos_master or len(piezas),
                "compatibilidades_validas": lectura.compatibilidades_validas,
                "compatibilidades_invalidas": lectura.compatibilidades_invalidas,
                "universales": lectura.universales,
                "duplicados_descartados": lectura.duplicados_descartados,
                "precio_presente": lectura.precio_presente, "sku_sin_precio": lectura.sku_sin_precio,
                "sku_precio_inconsistente": lectura.sku_precio_inconsistente,
                "sku_con_alguna_publicacion": len(sku_publicados & {p['clave'].upper() for p in piezas}),
                "variantes_estimadas": len(candidatos), "variantes_existentes": len(cruce_v["existentes"]),
                "variantes_faltantes": len(filas), "variantes_deduplicadas": reporte["deduplicadas"] + cruce_v["deduplicadas"],
                "variantes_excluidas": len(reporte["exclusiones"]), "publicaciones_estimadas": len(filas),
                "ya_publicadas": len(cruce_v["existentes"]), "faltantes": len(filas),
                "aplicaciones_truncadas": 0, "envio_pendiente": envio_pendiente(),
                "errores_total": len(errores), "errores": errores[:200], "por_linea": por_producto,
                "por_sistema": por_sistema,
                **getattr(lectura, "metricas_kims", {}),
                **({"fotos": {**resumen_fotos, "minimo_pixeles": perfil.minimo_pixeles_imagenes}} if (fotos_cauplas is not None or fotos_ag is not None
                                                      or fotos_vazlo is not None) else {})}

        resultado = cruzar(piezas, publicados)
        por_linea = Counter(p["linea"] or "(sin línea)" for p in resultado["piezas_faltantes"])
        filas = generar_filas(resultado["piezas_faltantes"], cfg)
        truncadas = generar_filas(resultado["piezas_faltantes"], cfg, incluir_truncadas=True)

        return {
            "proveedor": codigo_bodega,
            "cruce_realizado": ruta_pub is not None,
            "total_catalogo": resultado["total_catalogo"],
            "filas_master": lectura.filas_master, "sku_unicos": resultado["total_catalogo"],
            "ya_publicadas": resultado["ya_publicadas"],
            "faltantes": resultado["faltantes"],
            "publicaciones_estimadas": len(filas),
            "aplicaciones_truncadas": len(truncadas) - len(filas),
            "envio_pendiente": envio_pendiente(),
            # Todos los lectores, incluso los perfiles futuros de catálogo
            # legado, exponen las exclusiones con el mismo contrato que los
            # masters KG y CAUPLAS para que la pantalla las pueda mostrar.
            "errores_total": len(lectura.errores), "errores": lectura.errores[:200],
            "por_linea": [
                {"linea": l, "piezas": n} for l, n in por_linea.most_common()
            ],
        }
    finally:
        ruta_cat.unlink(missing_ok=True)
        if ruta_pub:
            ruta_pub.unlink(missing_ok=True)


@router.post("/generar")
def generar(
    codigo_bodega: str = Form(...),
    catalogo: UploadFile = File(...),
    publicaciones_ml: UploadFile = File(None),
    imagenes_cauplas: UploadFile = File(None),
    imagenes_ag: UploadFile = File(None),
    imagenes_vazlo: UploadFile = File(None),
    tipo_ag: str = Form(""),
    tipo_vazlo: str = Form(""),
    descripcion_base: str = Form(""),
    marca: str = Form(""),
    categoria_ml: str = Form(""),
    iva: float = Form(0.16),
    utilidad: float = Form(0.50),
    comision_ml: float = Form(0.13),
    envio: float = Form(0.0),
    tipo_cambio_usd: float = Form(18.50),
    lineas: str = Form(""),          # JSON con las líneas elegidas; vacío = todas
    sistemas: str = Form(""),        # JSON con sistemas KIMS; vacío = todos
    solo_faltantes: bool = Form(True),
    marketplace: str = Form("ml"),
    plantilla_amazon: UploadFile = File(None),
    nodo_amazon: str = Form(""),
    tiempo_tramitacion: int = Form(3),
    user: UserInfo = Depends(require_admin),
):
    """Genera el .xlsx listo para subir a Mercado Libre."""
    perfil = _perfil_o_400(codigo_bodega)
    marketplace = _marketplace_o_400(marketplace)
    if marketplace == "amazon" and _es_kits_vazlo(perfil, tipo_vazlo):
        raise HTTPException(status_code=400, detail="Kits VAZLO aún no está disponible para Amazon.")
    if perfil.codigo_bodega == "CAUPLAS" and not imagenes_cauplas:
        raise HTTPException(status_code=400, detail="CAUPLAS requiere el Archivo de imágenes CAUPLAS (.csv).")
    if perfil.codigo_bodega != "CAUPLAS" and imagenes_cauplas:
        raise HTTPException(status_code=400, detail="El archivo de imágenes sólo aplica para CAUPLAS.")
    if perfil.codigo_bodega == "AG" and not imagenes_ag:
        raise HTTPException(status_code=400, detail="ARGENPARTS requiere el Archivo de fotos AG (.xlsx).")
    if perfil.codigo_bodega != "AG" and imagenes_ag:
        raise HTTPException(status_code=400, detail="El archivo de fotos AG sólo aplica para ARGENPARTS.")
    # VAZLO: el archivo de fotos es OPCIONAL (sin él, Imagen1–10 quedan vacías).
    if perfil.codigo_bodega != "VAZLO" and imagenes_vazlo:
        raise HTTPException(status_code=400, detail="El archivo de fotos VAZLO sólo aplica para VAZLO.")
    ruta_cat = _guardar_tmp(catalogo)
    ruta_pub = _guardar_tmp(publicaciones_ml) if publicaciones_ml else None

    try:
        if marketplace == "amazon":
            return _generar_amazon(perfil, codigo_bodega, catalogo, ruta_cat, plantilla_amazon,
                                   imagenes_cauplas, imagenes_ag, imagenes_vazlo, tipo_ag,
                                   descripcion_base, marca, nodo_amazon, tiempo_tramitacion, iva,
                                   utilidad, comision_ml, envio, tipo_cambio_usd, lineas, sistemas, user)
        kits_por_revisar = None
        componentes_kits = None
        if _es_kits_vazlo(perfil, tipo_vazlo):
            filas, titulos_por_corregir, kits_por_revisar, resumen_fotos, config, componentes_kits = _generar_kits_vazlo(
                ruta_cat, ruta_pub if solo_faltantes else None, imagenes_vazlo, lineas, descripcion_base,
                categoria_ml, ParametrosPrecio(iva=iva, utilidad=utilidad, comision_ml=comision_ml,
                                               envio_default=envio))
        else:
            lectura = _leer_o_400(ruta_cat, perfil)
            if perfil.codigo_bodega == "AG": _validar_tipo_ag(lectura, tipo_ag)
            piezas = lectura.piezas
            if lectura.formato == "master_kims" and (not math.isfinite(tipo_cambio_usd) or tipo_cambio_usd <= 0):
                raise HTTPException(status_code=400, detail="El tipo de cambio USD debe ser mayor que cero.")
            galerias_cauplas = None
            resumen_fotos = None
            if perfil.codigo_bodega == "CAUPLAS":
                try:
                    galerias_cauplas, resumen_fotos = leer_imagenes_cauplas(
                        imagenes_cauplas.file.read(), (p["clave"] for p in piezas))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc))
            galerias_ag = None
            if perfil.codigo_bodega == "AG":
                ruta_fotos_ag = _guardar_tmp(imagenes_ag)
                try:
                    galerias_ag, resumen_fotos = leer_imagenes_ag(ruta_fotos_ag, (p["clave"] for p in piezas),
                        exact_only=any(p.get("tipo_ag") == "combos" for p in piezas))
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc))
                finally:
                    ruta_fotos_ag.unlink(missing_ok=True)
            galerias_vazlo = None
            if perfil.codigo_bodega == "VAZLO" and imagenes_vazlo:
                galerias_vazlo, resumen_fotos = _leer_fotos_vazlo(imagenes_vazlo, piezas)

            if ruta_pub and solo_faltantes and lectura.formato == "legado":
                publicados = leer_skus_publicados(ruta_pub)
                piezas = cruzar(piezas, publicados)["piezas_faltantes"]

            # `lineas` se conserva por compatibilidad con el frontend/API, pero en el
            # master su valor es exclusivamente Producto (RADIADOR, BOMBA DE AGUA...).
            if lineas.strip():
                try:
                    elegidas = {l.strip().upper() for l in json.loads(lineas)}
                except (ValueError, TypeError):
                    raise HTTPException(status_code=400, detail="El filtro de líneas no es una lista válida.")
                if elegidas:
                    if lectura.formato in FORMATOS_PRODUCTO_POR_COMPAT:
                        filtradas = []
                        for pieza in piezas:
                            campo = "linea" if lectura.formato == "master_gonher" else "producto"
                            compatibilidades = [c for c in pieza.get("compatibilidades", [])
                                                if (c.get(campo) or "").upper() in elegidas]
                            if compatibilidades:
                                copia = dict(pieza)
                                copia["compatibilidades"] = compatibilidades
                                filtradas.append(copia)
                        piezas = filtradas
                    else:
                        piezas = [p for p in piezas if (p["linea"] or "").upper() in elegidas]

            if sistemas.strip():
                if lectura.formato != "master_kims":
                    raise HTTPException(status_code=400, detail="El filtro de sistemas sólo aplica para KIMS.")
                try:
                    sistemas_json = json.loads(sistemas)
                    if not isinstance(sistemas_json, list): raise TypeError
                    sistemas_elegidos = {s.strip().upper() for s in sistemas_json if isinstance(s, str)}
                except (ValueError, TypeError):
                    raise HTTPException(status_code=400, detail="El filtro de sistemas no es una lista válida.")
                if sistemas_elegidos:
                    piezas = [p for p in piezas if sistemas_elegidos &
                              {s.upper() for s in p.get("sistemas", [])}]

            if not piezas:
                raise HTTPException(
                    status_code=400,
                    detail="No quedaron piezas por publicar con esos filtros.",
                )

            config = ConfiguracionProveedor(
                codigo_bodega=codigo_bodega,
                descripcion_base=descripcion_base,
                marca=marca or perfil.marca_ml,
                categoria_ml=categoria_ml,
                tipo_cambio_usd=tipo_cambio_usd,
                params_precio=ParametrosPrecio(
                    iva=iva, utilidad=utilidad, comision_ml=comision_ml,
                    envio_default=envio,
                ),
            )

            titulos_por_corregir = []
            if lectura.formato in FORMATOS_MASTER:
                filas, reporte_titulos = generar_filas_con_reporte(piezas, config)
                titulos_por_corregir = [e for e in reporte_titulos["exclusiones"]
                                         if e.get("motivo") == "Título excede 60 caracteres"]
            else:
                filas = generar_filas(piezas, config)
            if galerias_cauplas is not None:
                asignar_imagenes_cauplas(filas + [e["fila_publicacion"] for e in titulos_por_corregir], galerias_cauplas)
            if galerias_ag is not None:
                asignar_imagenes_ag(filas + [e["fila_publicacion"] for e in titulos_por_corregir], galerias_ag)
            if galerias_vazlo is not None:
                asignar_imagenes_vazlo(filas + [e["fila_publicacion"] for e in titulos_por_corregir], galerias_vazlo)
            if ruta_pub and solo_faltantes and lectura.formato in FORMATOS_MASTER:
                filas = cruzar_variantes(filas, leer_publicaciones(ruta_pub))["pendientes"]
            if not filas and not titulos_por_corregir:
                raise HTTPException(
                    status_code=400,
                    detail=("Ninguna pieza tiene aplicaciones utilizables: todas vienen "
                            "cortadas en el catálogo del proveedor. Pídele el archivo completo."),
                )

        # Toda URL se valida contra los hosts explícitos del perfil proveedor.
        imagenes = {"revisadas": 0, "validas": 0, "eliminadas": 0,
                    "no_disponibles": 0, "resolucion_insuficiente": 0,
                    "dominio_no_autorizado": 0, "formato_no_verificable": 0}
        filas_con_imagenes = (filas + [e["fila_publicacion"] for e in titulos_por_corregir]
                              + [f for f, _ in (kits_por_revisar or [])])
        if any(any(isinstance(url, str) and url.strip() for url in fila.imagenes) for fila in filas_con_imagenes):
            try:
                # El endpoint ya corre en un hilo aparte (def, no async def).
                imagenes = filtrar_imagenes(filas_con_imagenes, perfil.dominios_imagenes,
                                            minimo_pixeles=perfil.minimo_pixeles_imagenes)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc))

        fd, destino = tempfile.mkstemp(suffix=".xlsx", dir=TMP_DIR)
        Path(destino).unlink(missing_ok=True)
        escribir_xlsx(filas, config, destino, titulos_por_corregir=titulos_por_corregir,
                      kits_por_revisar=kits_por_revisar, componentes_kits=componentes_kits)
        sufijo = "_kits" if kits_por_revisar is not None else ""
        nombre_archivo = f"publicaciones_{codigo_bodega.lower()}{sufijo}_{len(filas)}.xlsx"

        # Historial (últimos 30 días). 🔴 Es accesorio: si falla, la descarga sigue.
        ruta_servir, reporte_id = Path(destino), None
        try:
            with get_db() as conn:
                purgar_vencidos(conn)
        except Exception:
            logger.exception("No se pudo purgar el historial de publicaciones")
        registro = None
        try:
            with get_db() as conn:
                registro = registrar_reporte(conn, destino, user, {
                    "codigo_bodega": codigo_bodega,
                    # Etiqueta del historial: sólo AG y VAZLO tienen dos opciones (el
                    # frontend manda tipo_ag aunque el proveedor no sea AG).
                    "tipo_ag": (tipo_ag if perfil.codigo_bodega == "AG" else
                                tipo_vazlo if perfil.codigo_bodega == "VAZLO" else ""),
                    "nombre_archivo": nombre_archivo,
                    "publicaciones": len(filas), "titulos_por_corregir": len(titulos_por_corregir),
                    "catalogo_nombre": catalogo.filename,
                    "filtros": {"lineas": json.loads(lineas) if lineas.strip() else [],
                                "sistemas": json.loads(sistemas) if sistemas.strip() else []},
                    "config": {"marca": config.marca, "categoria_ml": categoria_ml, "iva": iva,
                               "utilidad": utilidad, "comision_ml": comision_ml, "envio": envio,
                               "tipo_cambio_usd": tipo_cambio_usd},
                })
            ruta_servir, reporte_id = registro["ruta"], registro["id"]
        except Exception:
            logger.exception("No se pudo guardar el reporte en el historial")
            # Si el archivo ya se movió pero la fila no se guardó, servirlo desde
            # donde quedó (la purga de huérfanos lo limpia a los 30 días).
            if registro and not Path(destino).exists():
                ruta_servir = registro["ruta"]

        # Si no se guardó en el historial, el temporal se borra tras enviarlo.
        limpieza = (BackgroundTask(Path(ruta_servir).unlink, missing_ok=True)
                    if reporte_id is None and Path(ruta_servir).parent == TMP_DIR else None)
        return FileResponse(
            ruta_servir,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=nombre_archivo,
            background=limpieza,
            headers={
                "X-Reporte-Id": str(reporte_id or ""),
                "X-Imagenes-Revisadas": str(imagenes["revisadas"]),
                "X-Imagenes-Validas": str(imagenes["validas"]),
                "X-Imagenes-Eliminadas": str(imagenes["eliminadas"]),
                "X-Imagenes-No-Disponibles": str(imagenes["no_disponibles"]),
                "X-Imagenes-Resolucion-Insuficiente": str(imagenes["resolucion_insuficiente"]),
                "X-Imagenes-Dominio-No-Autorizado": str(imagenes["dominio_no_autorizado"]),
                "X-Imagenes-Formato-No-Verificable": str(imagenes["formato_no_verificable"]),
                "X-Fotos-CAUPLAS-Detectadas": str((resumen_fotos or {}).get("urls_detectadas", 0)),
                "X-Fotos-CAUPLAS-Sin-Match": str((resumen_fotos or {}).get("urls_sin_match", 0)),
                "X-Fotos-AG-Detectadas": str((resumen_fotos or {}).get("urls_detectadas", 0)),
                "X-Fotos-AG-Sin-Match": str((resumen_fotos or {}).get("urls_sin_match", 0)),
                "X-Imagenes-Minimo-Pixeles": str(perfil.minimo_pixeles_imagenes),
            },
        )
    finally:
        ruta_cat.unlink(missing_ok=True)
        if ruta_pub:
            ruta_pub.unlink(missing_ok=True)


# --- Historial de reportes (últimos 30 días) ---------------------------------

@router.get("/reportes")
def historial_reportes(_=Depends(require_admin)):
    """Plantillas generadas en los últimos 30 días, la más reciente primero."""
    with get_db() as conn:
        purgar_vencidos(conn)
        return {"retencion_dias": RETENCION_DIAS, "reportes": listar_reportes(conn)}


@router.get("/reportes/{reporte_id}/descargar")
def descargar_reporte(reporte_id: int, _=Depends(require_admin)):
    with get_db() as conn:
        purgar_vencidos(conn)
        try:
            ruta, nombre = ruta_para_descarga(conn, reporte_id)
        except LookupError:
            raise HTTPException(status_code=404, detail="Ese reporte no existe o ya venció (se guardan 30 días).")
        except FileNotFoundError:
            raise HTTPException(status_code=410, detail="El archivo de este reporte ya no está disponible.")
    return FileResponse(
        ruta, filename=nombre,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
