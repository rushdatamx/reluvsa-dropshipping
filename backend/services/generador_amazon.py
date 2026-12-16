"""
Generador de fichas para Amazon (Seller Central MX) — Módulo 2.

Contrato completo: docs/amazon-publicaciones-masivas.md. Reglas que no se rompen:

- 🔴 UNA FICHA POR SKU. En Mercado Libre una pieza genera N publicaciones (una por
  compatibilidad); en Amazon el SKU es único por fila (repetirlo REEMPLAZA la ficha) y
  las fichas duplicadas están prohibidas. Las compatibilidades van dentro de la ficha:
  Opciones de compatibilidad (3), viñetas, descripción y palabras clave.
- Precio, stock, marca y fotos salen IGUAL que en la plantilla de ML (misma pieza, mismo
  `calcular_precio`, misma conversión USD de KIMS); sólo cambia la comisión (15 % default).
  Precio incalculable -> celda vacía, nunca 0.
- Título ≤ 75 con la cascada de ML: nunca se recorta modelo, motor, años ni palabras. Si
  no cabe, la ficha va a "Por corregir".
- Nada en MAYÚSCULAS sostenidas (Amazon lo prohíbe; VAZLO y SPR vienen así).
- Marca = la del proveedor (decisión de Mario 2026-12-16); GTIN del master sólo si su
  dígito verificador es válido, si no "Exento de GTIN".
"""
import re
import unicodedata
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from services.generador_plantilla import (
    ALIAS_PRODUCTO, ALIAS_PRODUCTO_AG, ALIAS_PRODUCTO_CAUPLAS, ALIAS_PRODUCTO_SPR,
    ALIAS_PRODUCTO_VAZLO, FilaPublicacion, _cilindrada,
)
from services.precio_publicacion import ParametrosPrecio, calcular_precio

# Límites en UN solo lugar. Título: decisión de Mario (75). Descripción y palabras
# clave: límites publicados de Amazon. Viñetas: criterio prudente (Amazon admite más).
LIMITES_AMAZON = {
    "titulo": 75, "vineta": 250, "descripcion": 2000, "keywords_bytes": 250,
    "sku": 40, "imagenes": 9, "oems": 5, "compat": 3, "posiciones": 2, "vinetas": 5,
}
COMISION_AMAZON_DEFAULT = 0.15
TIEMPO_TRAMITACION_DEFAULT = 3
MOTIVO_TITULO = "Título excede 75 caracteres"

CONSTANTES_AMAZON = {
    "product_type#1.value": "AUTO_PART",
    "::record_action": "Crear o reemplazar (actualización completa)",
    "number_of_items#1.value": 1,
    "is_assembly_required#1.value": "No",
    "skip_offer#1.value": "No",
    "condition_type#1.value": "Nuevo",
    "fulfillment_availability#1.fulfillment_channel_code": "Gestionado por el vendedor (predeterminado)",
    "merchant_shipping_group#1.value": "Plantilla de Amazon",
    "country_of_origin#1.value": "México",
    "warranty_description#1.value": "De dos meses con el vendedor",
    "supplier_declared_dg_hz_regulation#1.value": "No aplicable",
    "contains_liquid_contents#1.value": "No",
}

AJUSTE_ESPECIFICO = "Ajuste específico para el vehículo"
AJUSTE_UNIVERSAL = "Ajuste universal"
EXENTO_GTIN = "Exento de GTIN"

_PROHIBIDOS = re.compile(r"[!$?_{}^¬¦]")
_RUIDO_KEYWORD = re.compile(r"\d{4}(-\d{4})?|\d[.,]\dl?")
_CONECTORES = {"para", "de", "del", "con", "y", "e", "o", "u", "la", "el", "los", "las",
               "en", "a", "al", "por", "sin"}
_SIGLAS = {"OEM", "ABS", "GM", "VW", "BMW", "GMC", "AC", "A/C", "SUV", "4X4", "4WD", "2WD",
           "AWD", "FWD", "RWD", "TBI", "MPFI", "DOHC", "SOHC", "CVT", "ATF", "EGR", "PCV",
           "TPMS", "LED", "HID", "USA", "VVT", "ECU", "MAF", "MAP", "TPS", "CKP", "CMP"}


@dataclass
class ConfiguracionAmazon:
    codigo_bodega: str
    marca: str = ""                      # marca del perfil o la que teclea Gaby
    descripcion_base: str = ""
    nodo: str = ""                       # "Ruta > … (id)" de la plantilla
    tiempo_tramitacion: int = TIEMPO_TRAMITACION_DEFAULT
    tipo_cambio_usd: float = 18.50
    params_precio: ParametrosPrecio = field(
        default_factory=lambda: ParametrosPrecio(comision_ml=COMISION_AMAZON_DEFAULT))
    posiciones_validas: Tuple[str, ...] = ()


@dataclass
class FichaAmazon:
    sku: str
    titulo: str
    marca: str
    linea: str
    precio: Optional[float]
    stock: Optional[int]
    gtin_tipo: str
    gtin_valor: str
    vinetas: List[str]
    descripcion: str
    keywords: str
    oems: List[str]
    posiciones: List[str]
    compat_opciones: List[str]
    universal: bool = False
    imagenes: List[str] = field(default_factory=list)
    motivo: str = ""                     # vacío = publicable; si no, va a "Por corregir"


# --------------------------------------------------------------------------- texto
def _sin_acentos(txt) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(txt or ""))
                   if unicodedata.category(c) != "Mn")


def _norm(txt) -> str:
    return " ".join(_sin_acentos(txt).casefold().split())


def _limpiar(texto) -> str:
    """Quita los caracteres que Amazon prohíbe y colapsa espacios."""
    return " ".join(_PROHIBIDOS.sub(" ", str(texto or "")).split())


def _palabra(palabra: str, primera: bool, vehiculo: bool) -> str:
    if not palabra:
        return palabra
    letras = [c for c in palabra if c.isalpha()]
    if any(c.isdigit() for c in palabra) or palabra.upper() in _SIGLAS:
        return palabra.upper() if palabra.upper() in _SIGLAS else palabra
    if letras and not all(c.isupper() for c in letras) and not all(c.islower() for c in letras):
        return palabra                                     # MixedCase: KeepOnGreen
    if vehiculo and letras and all(c.isupper() for c in letras) and len(letras) <= 3:
        return palabra                                     # CR-V, GT, SS, LS
    if not primera and _norm(palabra).strip(".,;:") in _CONECTORES:
        return palabra.lower()
    # Respeta separadores internos: DEL./TRAS. -> Del./Tras.
    return re.sub(r"[^\W\d_]+", lambda m: m.group(0)[:1].upper() + m.group(0)[1:].lower(), palabra)


def tipo_titulo(texto, vehiculo: bool = False) -> str:
    """Mayúscula inicial por palabra, conectores en minúscula; respeta códigos y siglas."""
    palabras = _limpiar(texto).split(" ")
    return " ".join(_palabra(p, i == 0, vehiculo) for i, p in enumerate(palabras) if p)


def sin_mayusculas(texto) -> str:
    """Corrige sólo las palabras en MAYÚSCULAS sostenidas de un texto libre."""
    letras = [c for c in str(texto or "") if c.isalpha()]
    if letras and sum(c.isupper() for c in letras) / len(letras) > 0.7:
        return tipo_titulo(texto)             # texto entero en mayúsculas (VAZLO, SPR)

    def arreglar(m):
        p = m.group(0)
        if p.upper() in _SIGLAS or len(p) <= 3:
            return p
        return p[:1] + p[1:].lower()
    return re.sub(r"\b[A-ZÁÉÍÓÚÑÜ]{2,}\b", arreglar, _limpiar(texto))


def _cortar_por_items(prefijo: str, items: List[str], limite: int, sep: str = ", ",
                      sufijo_faltan: str = " y {n} más") -> str:
    """prefijo + items completos que quepan (+ 'y N más'); nunca corta un item."""
    usados = []
    for i, item in enumerate(items):
        faltan = len(items) - (len(usados) + 1)
        cola = sufijo_faltan.format(n=faltan) if faltan else ""
        candidato = prefijo + sep.join(usados + [item]) + cola
        if len(candidato) > limite:
            break
        usados.append(item)
    if not usados:
        return ""
    faltan = len(items) - len(usados)
    return prefijo + sep.join(usados) + (sufijo_faltan.format(n=faltan) if faltan else "")


# --------------------------------------------------------------------------- GTIN
def gtin(valor) -> Tuple[str, str]:
    """(tipo, valor): UPC/EAN/GTIN sólo con dígito verificador válido; si no, exento."""
    if isinstance(valor, float) and valor.is_integer():
        valor = int(valor)
    texto = str(valor if valor is not None else "").strip()
    if re.fullmatch(r"\d+\.0+", texto):          # Excel entrega 7503059684342.0
        texto = texto.split(".")[0]
    digitos = re.sub(r"\D", "", texto)
    tipos = {12: "UPC", 13: "EAN", 14: "GTIN"}
    if len(digitos) not in tipos or not digitos.strip("0"):
        return EXENTO_GTIN, ""
    cuerpo, verificador = digitos[:-1], int(digitos[-1])
    suma = sum(int(d) * (3 if i % 2 == 0 else 1) for i, d in enumerate(reversed(cuerpo)))
    if (10 - suma % 10) % 10 != verificador:
        return EXENTO_GTIN, ""
    return tipos[len(digitos)], digitos


# --------------------------------------------------------------------------- datos de la pieza
def _compat(pieza: dict, c: dict) -> dict:
    """Normaliza una compatibilidad de cualquier master a un solo formato."""
    armadora = c.get("armadora") or c.get("marca") or ""
    modelo = c.get("modelo") or c.get("aplicacion") or ""
    motor_raw = c.get("motor") or ""
    motor = (_cilindrada(motor_raw) + "L") if _cilindrada(motor_raw) else _limpiar(motor_raw)
    return {"armadora": tipo_titulo(armadora, vehiculo=True), "modelo": tipo_titulo(modelo, vehiculo=True),
            "motor": motor, "inicio": c.get("inicio"), "fin": c.get("fin"),
            "posicion": c.get("posicion") or "", "universal": bool(c.get("universal"))}


def _rangos(anios: List[Tuple[int, int]]) -> str:
    """Une tramos de años sin inventar los huecos: '2000-2003 2007-2008'."""
    tramos = sorted((a, b) for a, b in anios if a is not None and b is not None)
    unidos = []
    for a, b in tramos:
        if unidos and a <= unidos[-1][1] + 1:
            unidos[-1][1] = max(unidos[-1][1], b)
        else:
            unidos.append([a, b])
    return " ".join(str(a) if a == b else f"{a}-{b}" for a, b in unidos)


def _vehiculos(compats: List[dict]) -> "OrderedDict":
    """(armadora, modelo, motor) -> tramos de años, en orden de aparición."""
    grupos = OrderedDict()
    for c in compats:
        if c["universal"] or not c["modelo"]:
            continue
        grupos.setdefault((c["armadora"], c["modelo"], c["motor"]), []).append((c["inicio"], c["fin"]))
    return grupos


def _texto_vehiculo(llave, tramos, con_motor=True) -> str:
    armadora, modelo, motor = llave
    return " ".join(x for x in (armadora, modelo, motor if con_motor else "", _rangos(tramos)) if x)


def _alias(producto: str, formato: str) -> str:
    tablas = {"master_vazlo": ALIAS_PRODUCTO_VAZLO, "master_cauplas": ALIAS_PRODUCTO_CAUPLAS,
              "master_ag": ALIAS_PRODUCTO_AG, "master_spr": ALIAS_PRODUCTO_SPR}
    clave = _sin_acentos(producto)
    for tabla in (tablas.get(formato, {}), ALIAS_PRODUCTO):
        for k, v in tabla.items():
            if _norm(k) == _norm(clave):
                return v
    return producto


def _repite(titulo: str) -> bool:
    """Amazon no admite la misma palabra más de 2 veces en el título."""
    cuenta = Counter(_norm(p) for p in titulo.split() if len(p) > 2 and not p[0].isdigit())
    return any(n > 2 for n in cuenta.values())


def titulo_amazon(producto: str, marca: str, compats: List[dict], formato: str = "",
                  limite: int = LIMITES_AMAZON["titulo"]) -> Tuple[Optional[str], str]:
    """Devuelve (titulo, candidato). titulo=None si nada cabe sin recortar."""
    producto = tipo_titulo(producto)
    alias = tipo_titulo(_alias(producto, formato))
    marca = _limpiar(marca)
    if any(c["universal"] for c in compats) and not _vehiculos(compats):
        intentos = [f"{producto} {marca} Universal", f"{producto} Universal", f"{alias} Universal"]
        return next(((t, t) for t in (" ".join(x.split()) for x in intentos)
                     if len(t) <= limite and not _repite(t)), (None, intentos[0]))
    vehiculos = _vehiculos(compats)
    if not vehiculos:
        t = " ".join(f"{producto} {marca}".split())
        return (t, t) if len(t) <= limite else (None, t)
    # Armadora principal: la de más compatibilidades; sus modelos, del más frecuente al menos.
    por_armadora = Counter(a for (a, _m, _mo) in vehiculos for _ in vehiculos[(a, _m, _mo)])
    armadora = por_armadora.most_common(1)[0][0]
    modelos = OrderedDict()
    for (a, modelo, motor), tramos in vehiculos.items():
        if a == armadora:
            modelos.setdefault(modelo, {"tramos": [], "motores": []})
            modelos[modelo]["tramos"] += tramos
            if motor and motor not in modelos[modelo]["motores"]:
                modelos[modelo]["motores"].append(motor)
    orden = sorted(modelos, key=lambda m: -len(modelos[m]["tramos"]))

    def armar(prod, con_marca, k, con_motor, con_armadora=True):
        elegidos = orden[:k]
        anios = [_rangos(modelos[m]["tramos"]) for m in elegidos]
        motor = (modelos[elegidos[0]]["motores"][0]
                 if con_motor and k == 1 and len(modelos[elegidos[0]]["motores"]) == 1 else "")
        # 🔴 Cada modelo con SUS años: "Touareg Passat 1996-2011" prometería años que
        # un modelo no tiene. Sólo se comparten si todos los modelos coinciden.
        if len(set(anios)) == 1:
            vehiculo = " ".join(elegidos + ([motor] if motor else []) + [anios[0]])
        else:
            vehiculo = " ".join(f"{m} {a}" for m, a in zip(elegidos, anios))
        partes = [prod, marca if con_marca else "", "para", armadora if con_armadora else "", vehiculo]
        return " ".join(" ".join(x for x in partes if x).split())

    candidato = armar(producto, True, 1, True)
    productos = [producto] + ([alias] if _norm(alias) != _norm(producto) else [])
    for prod in productos:
        for con_marca in ([True, False] if marca else [False]):
            for k in range(len(orden), 0, -1):
                for con_motor in ([True, False] if k == 1 else [False]):
                    t = armar(prod, con_marca, k, con_motor)
                    if len(t) <= limite and not _repite(t):
                        return t, t
    t = armar(productos[-1], False, 1, False, con_armadora=False)
    if len(t) <= limite and not _repite(t):
        return t, t
    return None, candidato


def _especificaciones(pieza: dict) -> List[str]:
    specs = []

    def agregar(valor, prefijo=""):
        valor = sin_mayusculas(valor)
        if valor and valor.strip("- ") and (prefijo + valor) not in specs:
            specs.append(prefijo + valor)

    for clave in ("especificaciones", "caracteristicas", "comentarios"):
        for valor in pieza.get(clave) or []:
            agregar(valor)
    combustibles = [c for c in pieza.get("combustibles") or [] if c]
    if combustibles:
        agregar(", ".join(combustibles), "Combustible: ")
    for par in pieza.get("productos_especificaciones") or []:
        agregar(par.get("especificacion"))
    for etiqueta, valores in (pieza.get("medidas") or {}).items():
        valores = [v for v in valores if v]
        if valores:
            agregar(", ".join(valores), f"{etiqueta}: ")
    for clave, etiqueta in (("tipos", "Tipo"), ("roscas", "Rosca")):
        valores = [v for v in pieza.get(clave) or [] if v]
        if valores:
            agregar(", ".join(valores), f"{etiqueta}: ")
    if pieza.get("componentes"):
        agregar(", ".join(pieza["componentes"]), "Incluye: ")
    return specs


def _oems(pieza: dict) -> List[str]:
    """Sólo números OEM (de armadora). Las equivalencias de otras marcas NO van:
    Amazon prohíbe marcas de la competencia en la ficha."""
    oems = pieza.get("oems") or []
    if isinstance(oems, dict):
        oems = [c for codigos in oems.values() for c in codigos]
    vistos, resultado = set(), []
    for codigo in oems:
        codigo = _limpiar(codigo)
        if codigo and codigo.strip("- ") and _norm(codigo) not in vistos:
            vistos.add(_norm(codigo))
            resultado.append(codigo)
    return resultado


def _posicion_amazon(texto: str, validas) -> Optional[str]:
    t = " " + _norm(texto).replace(".", " ").replace("/", " ") + " "
    tiene = lambda *ps: any(f" {p} " in t or t.strip().startswith(p) for p in ps)  # noqa: E731
    frente = tiene("del", "delantero", "delantera", "delanteros", "frontal")
    atras = tiene("tras", "trasero", "trasera", "traseros", "post", "posterior")
    izq, der = tiene("izq", "izquierdo", "izquierda"), tiene("der", "derecho", "derecha")
    sup, inf = tiene("sup", "superior"), tiene("inf", "inferior")
    lado = " izquierda" if izq and not der else " derecha" if der and not izq else ""
    altura = " superior" if sup and not inf else " inferior" if inf and not sup else ""
    if frente != atras:
        base = "Parte delantera" if frente else "Parte trasera"
        opciones = [base + lado + altura, base + lado, base]
    elif lado:
        opciones = [lado.strip().capitalize()]
    elif altura:
        opciones = ["Superior" if sup else "Parte inferior"]
    else:
        return None
    validas = set(validas or ())
    return next((o for o in opciones if not validas or o in validas), None)


def _keywords(titulo: str, piezas_texto: List[str], limite_bytes: int) -> str:
    en_titulo = {_norm(p) for p in titulo.split()}
    vistas, palabras = set(), []
    for texto in piezas_texto:
        for p in _limpiar(texto).split():
            n = _norm(p)
            # Años y cilindradas sueltos no se buscan: ocupan bytes sin aportar.
            if (len(n) < 2 or n in en_titulo or n in vistas or n in _CONECTORES
                    or _RUIDO_KEYWORD.fullmatch(n)):
                continue
            candidato = " ".join(palabras + [p.lower() if not any(c.isdigit() for c in p) else p])
            if len(candidato.encode("utf-8")) > limite_bytes:
                return " ".join(palabras)
            vistas.add(n)
            palabras.append(p.lower() if not any(c.isdigit() for c in p) else p)
    return " ".join(palabras)


def _descripcion(cabeza: List[str], compat_textos: List[str], base: str, limite: int) -> str:
    base = base.strip()
    fijo = "\n".join([x for x in cabeza if x] + ([base] if base else []))
    if len(base) > limite:
        raise ValueError(f"La descripción base mide {len(base)} caracteres y Amazon admite "
                         f"{limite}. Acórtala para generar la plantilla de Amazon.")
    disponible = limite - len(fijo) - (2 if compat_textos else 0)
    compat = _cortar_por_items("Compatible con: ", compat_textos, disponible, sep=", ",
                               sufijo_faltan="… y {n} más")
    partes = [x for x in cabeza if x] + ([compat] if compat else []) + ([base] if base else [])
    texto = "\n".join(partes)
    while len(texto) > limite and len(cabeza) > 1:
        cabeza = cabeza[:-1]                  # se sacrifican las especificaciones del final
        texto = "\n".join([x for x in cabeza if x] + ([compat] if compat else []) + ([base] if base else []))
    return texto[:limite] if len(texto) > limite else texto


# --------------------------------------------------------------------------- precio/stock/marca
def _precio(pieza: dict, cfg: ConfiguracionAmazon) -> Optional[float]:
    """Misma base que la plantilla de ML (KIMS convierte USD con el tipo de cambio)."""
    if pieza.get("formato") == "master_kims":
        costo = (pieza.get("costo_usd") or 0) * cfg.tipo_cambio_usd
    else:
        costo = pieza.get("costo")
    return calcular_precio(costo, pieza.get("linea", ""), cfg.params_precio)


def _stock(pieza: dict) -> Optional[int]:
    # GONHER y DIFIRSA no aportan stock operativo: en ML también salen vacíos.
    if pieza.get("formato") in {"master_gonher", "master_difrisa"}:
        return None
    return pieza.get("stock")


def _marca(pieza: dict, cfg: ConfiguracionAmazon) -> str:
    if pieza.get("formato") in {"master_kims", "master_spr"} and pieza.get("marca"):
        return tipo_titulo(pieza["marca"])
    if pieza.get("formato") == "master_difrisa":
        return "Engine Fil"
    return cfg.marca


# --------------------------------------------------------------------------- ficha
def ficha_amazon(pieza: dict, cfg: ConfiguracionAmazon) -> FichaAmazon:
    sku = str(pieza.get("clave") or "").strip()
    formato = pieza.get("formato", "")
    producto = pieza.get("producto") or pieza.get("linea") or ""
    marca = _marca(pieza, cfg)
    compats = [_compat(pieza, c) for c in pieza.get("compatibilidades", [])]
    vehiculos = _vehiculos(compats)
    universal = any(c["universal"] for c in compats) and not vehiculos
    titulo, candidato = titulo_amazon(producto, marca, compats, formato)
    compat_textos = [_texto_vehiculo(k, t) for k, t in vehiculos.items()]
    especificaciones = _especificaciones(pieza)
    oems = _oems(pieza)
    lim = LIMITES_AMAZON

    posiciones = []
    for texto in [c["posicion"] for c in compats] + list(pieza.get("posiciones") or []):
        p = _posicion_amazon(texto, cfg.posiciones_validas) if texto else None
        if p and p not in posiciones:
            posiciones.append(p)

    v1 = ("Ajuste universal para múltiples vehículos." if universal else
          _cortar_por_items("Compatible con: ", compat_textos, lim["vineta"],
                            sufijo_faltan=" y {n} más (ver descripción)")
          or "Compatible con múltiples vehículos (ver descripción).")
    v2 = _cortar_por_items(f"Número de parte: {sku}. Números OEM: ", oems, lim["vineta"]) \
        if oems else f"Número de parte: {sku}."
    v3 = _cortar_por_items("Especificaciones: ", especificaciones, lim["vineta"], sep="; ",
                           sufijo_faltan="") or f"Producto: {tipo_titulo(producto)}."
    v4 = (f"Refacción nueva marca {marca}. Garantía de 2 meses con el vendedor." if marca
          else "Refacción nueva. Garantía de 2 meses con el vendedor.")
    v5 = "Verifica año, modelo y motor de tu vehículo antes de comprar."
    vinetas = [v[:lim["vineta"]] for v in (v1, v2, v3, v4, v5)]

    cabeza = [f"{tipo_titulo(producto)}" + (f" marca {marca}" if marca else "") + f". Número de parte: {sku}.",
              ("Números OEM: " + ", ".join(oems) + ".") if oems else "",
              ("Especificaciones: " + "; ".join(especificaciones) + ".") if especificaciones else ""]
    if universal:
        cabeza.append("Ajuste universal.")
    descripcion = _descripcion(cabeza, compat_textos, cfg.descripcion_base, lim["descripcion"])

    titulo_final = titulo or candidato
    keywords = _keywords(titulo_final, [_alias(producto, formato)] + oems + compat_textos,
                         lim["keywords_bytes"])
    tipo_id, valor_id = gtin(pieza.get("codigo_barras"))

    motivo = ""
    if len(sku) > lim["sku"]:
        motivo = f"SKU excede {lim['sku']} caracteres"
    elif titulo is None:
        motivo = MOTIVO_TITULO
    return FichaAmazon(
        sku=sku, titulo=titulo_final, marca=marca, linea=pieza.get("linea", ""),
        precio=_precio(pieza, cfg), stock=_stock(pieza), gtin_tipo=tipo_id, gtin_valor=valor_id,
        vinetas=vinetas, descripcion=descripcion, keywords=keywords,
        oems=oems[:lim["oems"]], posiciones=posiciones[:lim["posiciones"]],
        compat_opciones=([] if universal else
                         [_texto_vehiculo(k, t, con_motor=False) for k, t in vehiculos.items()][:lim["compat"]]),
        universal=universal, imagenes=[u for u in (pieza.get("imagenes") or []) if u], motivo=motivo,
    )


def generar_fichas_amazon(piezas: List[dict], cfg: ConfiguracionAmazon):
    """Una ficha por SKU. Devuelve (publicables, por_corregir, excluidas)."""
    publicables, por_corregir, excluidas, vistos = [], [], [], set()
    for pieza in piezas:
        clave = str(pieza.get("clave") or "").strip().upper()
        if not clave or clave in vistos:
            continue
        vistos.add(clave)
        ficha = ficha_amazon(pieza, cfg)
        if not ficha.motivo:
            publicables.append(ficha)
        elif ficha.motivo == MOTIVO_TITULO:
            por_corregir.append(ficha)
        else:
            excluidas.append({"clave": ficha.sku, "motivo": ficha.motivo})
    return publicables, por_corregir, excluidas


def proxies_imagenes(fichas: List[FichaAmazon]) -> List[FilaPublicacion]:
    """Filas-puente para reutilizar asignar_imagenes_* y filtrar_imagenes de ML."""
    return [FilaPublicacion(f.titulo, f.sku, f.linea, f.precio, "", "", imagenes=list(f.imagenes))
            for f in fichas]


def fila_plantilla(ficha: FichaAmazon, cfg: ConfiguracionAmazon) -> Dict[str, object]:
    """{clave_base: valor} para plantilla_amazon.escribir_amazon."""
    valores = dict(CONSTANTES_AMAZON)
    valores.update({
        "contribution_sku#1.value": ficha.sku,
        "item_name#1.value": ficha.titulo,
        "brand#1.value": ficha.marca,
        "manufacturer#1.value": ficha.marca,
        "amzn1.volt.ca.product_id_type": ficha.gtin_tipo,
        "amzn1.volt.ca.product_id_value": ficha.gtin_valor,
        "recommended_browse_nodes#1.value": cfg.nodo,
        "model_number#1.value": ficha.sku,
        "part_number#1.value": ficha.sku,
        "product_description#1.value": ficha.descripcion,
        "generic_keyword#1.value": ficha.keywords,
        "automotive_fit_type#1.value": AJUSTE_UNIVERSAL if ficha.universal else AJUSTE_ESPECIFICO,
        "fulfillment_availability#1.lead_time_to_ship_max_days": cfg.tiempo_tramitacion,
        "fulfillment_availability#1.quantity": ficha.stock,
        "purchasable_offer[audience=ALL]#1.our_price#1.schedule#1.value_with_tax": ficha.precio,
    })
    imagenes = ficha.imagenes[:LIMITES_AMAZON["imagenes"]]
    if imagenes:
        valores["main_product_image_locator#1.media_location"] = imagenes[0]
    for i, url in enumerate(imagenes[1:], 1):
        valores[f"other_product_image_locator_{i}#1.media_location"] = url
    for i, texto in enumerate(ficha.vinetas, 1):
        valores[f"bullet_point#{i}.value"] = texto
    for i, codigo in enumerate(ficha.oems, 1):
        valores[f"oem_equivalent_part_number#{i}.value"] = codigo
    for i, posicion in enumerate(ficha.posiciones, 1):
        valores[f"auto_part_position#{i}.value"] = posicion
    for i, texto in enumerate(ficha.compat_opciones, 1):
        valores[f"compatibility_options#{i}.value"] = texto
    return valores
