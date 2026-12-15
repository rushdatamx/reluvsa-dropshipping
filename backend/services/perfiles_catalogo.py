"""
Perfiles de catálogo: lo ÚNICO que cambia entre proveedores.

Gaby lo dijo textual: *"cada proveedor me pasa su información diferente"*. Un
perfil describe dónde vive cada dato en el Excel de ESE proveedor; de ahí en
adelante (expansión de títulos, descripción, cruce, generación del .xlsx) el
motor es común. Agregar CAUPLAS o KIM después es escribir un perfil, no un
módulo nuevo.

Las columnas van por índice 0-based sobre la hoja del catálogo.
"""
from dataclasses import dataclass, field
from typing import Dict, Optional


@dataclass
class PerfilCatalogo:
    codigo_bodega: str          # llave del proveedor (CAUPLAS, KG, KIM, AG, VAZLO)
    nombre_hoja: Optional[str]  # None = la primera hoja
    fila_header: int            # 1-based, la fila con los nombres de columna
    col_clave: int              # SKU del proveedor
    col_linea: int              # línea/familia del producto ('BOMBA DE AGUA')
    col_aplicaciones: int       # la columna que genera las publicaciones
    col_precio_costo: int       # el costo con el que se calcula el precio
    col_codigo_barras: Optional[int] = None
    col_precio_publico: Optional[int] = None
    # Ancla para reconocer el archivo por su contenido (candado de tipo).
    anclas_header: tuple = ()
    marca_ml: str = ""          # lo que va en la columna Marca de la plantilla
    dominios_imagenes: tuple = () # hosts exactos autorizados para imágenes
    # Lado mínimo (px) que debe medir cada foto. 1200 es la regla común
    # (docs/validacion-imagenes-catalogo.md); sólo se baja por perfil y con
    # decisión explícita de Gaby/Mario.
    minimo_pixeles_imagenes: int = 1200


PERFILES: Dict[str, PerfilCatalogo] = {
    "AG": PerfilCatalogo(
        codigo_bodega="AG", nombre_hoja=None, fila_header=1,
        col_clave=1, col_linea=0, col_aplicaciones=8, col_precio_costo=12,
        anclas_header=("producto", "codigo", "aplicacion", "desde", "hasta", "distribuidor", "stock"),
        marca_ml="ARGENPARTS", dominios_imagenes=("apimagenes.s3.amazonaws.com",),
    ),
    "GONHER": PerfilCatalogo(
        codigo_bodega="GONHER",
        nombre_hoja=None,
        fila_header=1,
        col_clave=3,
        col_linea=1,
        col_aplicaciones=8,
        col_precio_costo=23,
        anclas_header=("producto", "linea", "codigo actual", "filtro", "marca", "modelo", "ano", "precio"),
        marca_ml="GONHER",
    ),
    "KIM": PerfilCatalogo(
        codigo_bodega="KIM",
        nombre_hoja=None,
        fila_header=1,
        col_clave=0,
        col_linea=19,
        col_aplicaciones=5,
        col_precio_costo=24,
        anclas_header=("original", "armadora", "modelo", "descripcion", "cantidad", "precio"),
        marca_ml="",
        dominios_imagenes=("www.kimsauto.com.mx",),
    ),
    # QUALITY HOSES / CAUPLAS — el master vigente se reconoce por encabezados
    # y tiene un lector exclusivo en parser_catalogo.py. Estos índices conservan
    # el contrato físico documentado por Gaby y sirven para mensajes de error.
    "CAUPLAS": PerfilCatalogo(
        codigo_bodega="CAUPLAS",
        nombre_hoja=None,
        fila_header=1,
        col_clave=13,            # N  'cauplas'
        col_linea=8,             # I  'uso'
        col_aplicaciones=27,     # AB 'compatibilidad' (informativa; no da años)
        col_precio_costo=31,     # AF 'Precio' (costo sin IVA)
        anclas_header=("armadora", "modelo", "uso", "cauplas", "precio"),
        marca_ml="CAUPLAS",
        dominios_imagenes=("ik.imagekit.io",),
    ),
    # KeepOnGreen — 'LISTA PRECIOS KG.xlsx', hoja 'KeepOnGreen® Ecommerce'.
    # Header en la fila 3; los datos arrancan en la 4. Medido: 3,676 piezas.
    "KG": PerfilCatalogo(
        codigo_bodega="KG",
        nombre_hoja=None,
        fila_header=3,
        col_clave=2,             # C  'Clave KeepOnGreen®'
        col_linea=1,             # B  'Nombre de la Linea'
        col_aplicaciones=6,      # G  'Aplicaciones Principales'
        col_precio_costo=8,      # I  ' Gran Mayoreo'  (sin IVA)
        col_codigo_barras=3,     # D  'Código de Barras'
        col_precio_publico=9,    # J  'Precio Sugerido PMS (incluye IVA)'
        anclas_header=("clave", "aplicaciones principales", "gran mayoreo"),
        marca_ml="KeepOnGreen",
        dominios_imagenes=("kgmedia.mx",),
    ),
    # VAZLO — 'MASTER VAZLO.xlsx'. Sólo la PRIMERA pestaña (decisión de Mario:
    # Gaby consolida ahí todos los productos). Las columnas se ubican por
    # encabezado en parser_catalogo._leer_master_vazlo; estos índices son el
    # contrato físico documentado (A..L) y sirven para mensajes de error.
    "VAZLO": PerfilCatalogo(
        codigo_bodega="VAZLO", nombre_hoja=None, fila_header=1,
        col_clave=6,             # G  'PRODUCTO' (el SKU)
        col_linea=5,             # F  'LINEA'
        col_aplicaciones=1,      # B  'MODELO'
        col_precio_costo=10,     # K  'Precio' (costo sin IVA, MXN)
        anclas_header=("marca", "modelo", "cilindraje", "anos", "posicion", "linea", "producto"),
        marca_ml="VAZLO",
        # Fotos desde el export de AutoAzur (services/imagenes_vazlo.py). El
        # contenedor es compartido: el lector exige además la carpeta /VAZLO/.
        dominios_imagenes=("stoautoazurprod.blob.core.windows.net",),
        # Las fotos de VAZLO (AutoAzur) miden 800×800: con 1200 se vaciaban todas.
        # Decisión de Mario 2026-12-15: mínimo 800 SÓLO para VAZLO (piezas y kits);
        # los demás proveedores siguen en 1200.
        minimo_pixeles_imagenes=800,
    ),
    # SPR — 'MASIVO SPR.xlsx', 4 pestañas unidas por PRODUCTO (lector propio
    # en parser_catalogo._leer_master_spr). La marca de ML sale de EMPRESA por
    # SKU (Partech / Rodatech / Shark), por eso marca_ml va vacía. Índices de
    # la pestaña APLICACIONES como contrato físico. Sin fotos por ahora.
    "SPR": PerfilCatalogo(
        codigo_bodega="SPR", nombre_hoja="APLICACIONES", fila_header=1,
        col_clave=2,             # C  'PRODUCTO' (el SKU)
        col_linea=1,             # B  'LÍNEA'
        col_aplicaciones=5,      # F  'MODELO'
        col_precio_costo=5,      # PROPIEDADES F 'Precio' (costo sin IVA, MXN)
        anclas_header=("empresa", "linea", "producto", "marca", "modelo", "anos", "motor"),
        marca_ml="",
    ),
    "DIFIRSA": PerfilCatalogo(
        codigo_bodega="DIFIRSA", nombre_hoja=None, fila_header=1,
        col_clave=7, col_linea=0, col_aplicaciones=1, col_precio_costo=16,
        anclas_header=("producto", "engine fil"), marca_ml="Engine Fil",
    ),
}


def perfil_de(codigo_bodega: str) -> Optional[PerfilCatalogo]:
    return PERFILES.get((codigo_bodega or "").strip().upper())


def proveedores_soportados() -> list:
    return sorted(PERFILES.keys())
