# Publicaciones masivas → Amazon (Seller Central MX)

> Implementado 2026-12-16. Leer completo antes de tocar `services/generador_amazon.py`,
> `services/plantilla_amazon.py` o la rama `marketplace=amazon` de `routers/publicaciones.py`.

## Qué es

La misma sección de Publicaciones masivas (cargar → analizar → generar → historial) ahora
deja elegir el **destino**: Mercado Libre (default, sin cambios) o **Amazon**. Con Amazon se
llena una **copia de la plantilla de carga de Seller Central** (categoría Autopartes,
`AUTO_PART`) que Gaby sube cada vez. Igual que ML: Excel → Excel, **sin API de Amazon ni de ML**.

## Por qué es distinto de ML

| | Mercado Libre | Amazon |
|---|---|---|
| Pieza → filas | 1 pieza = N publicaciones (una por compatibilidad) | **1 pieza = 1 ficha** (SKU único; Amazon prohíbe fichas duplicadas) |
| Compatibilidades | En el título de cada publicación | En título, `compatibility_options` (3), viñeta 1, descripción y keywords |
| Archivo | Lo genera el portal (39 columnas fijas) | **Copia de la plantilla de Gaby**: trae una fila oculta `settings=` ligada a la cuenta y fechada |
| Columnas | Por posición | **Por clave de atributo** (fila 5), nunca por posición |
| Título | ≤ 60 | **≤ 75** |
| Comisión | 13 % | **15 %** editable (también se divide) |
| Envío gratis | Derivado del precio | No existe: lo define la plantilla de envío de la cuenta |

## Plantilla (`plantilla_amazon.py`)

- Hoja `Plantilla`; fila 4 = etiquetas, **fila 5 = claves**, **datos desde la fila 8**. Filas 1–7
  se conservan. La fila 8 de ejemplo (perfil de Gaby) se borra y las constantes se escriben
  explícitas.
- `clave_base` quita `[marketplace_id=…]` y `[language_tag=…]` para que el mapeo sobreviva si
  Amazon cambia el marketplace o el idioma.
- `leer_plantilla` rechaza (400 con mensaje en español) si falta la hoja, la fila `settings=`,
  alguna clave obligatoria o `AUTO_PART` en Valores válidos.
- El round-trip de openpyxl conserva nombres definidos (353), validaciones (225), formatos
  condicionales (133), hojas ocultas y la fila `settings=`. ⚠️ **Se pierden las imágenes
  ilustrativas de la hoja «Imágenes»** (sólo instructivas; vigilar en el piloto).
- Se agrega la hoja **«Por corregir (no subir)»** con las fichas cuyo título no cupo.

## Contrato de campos (clave base → valor)

| Atributo | Valor |
|---|---|
| `contribution_sku` | Clave del proveedor (= SKU de ML); > 40 → excluida |
| `product_type` / `::record_action` | `AUTO_PART` / `Crear o reemplazar (actualización completa)` |
| `item_name` | Título (regla abajo), ≤ 75 |
| `brand`, `manufacturer` | **Marca del proveedor** (por SKU en KIMS/SPR) |
| `product_id_type/value` | UPC/EAN/GTIN si el dígito verificador es válido (KIMS, GONHER); si no `Exento de GTIN` y valor vacío |
| `recommended_browse_nodes` | Nodo elegido en pantalla (lista leída de la plantilla); uno por archivo |
| `model_number`, `part_number` | SKU |
| `main_product_image_locator` + `other_…_1..8` | Fotos validadas (máx. 9) |
| `product_description` | ≤ 2,000 |
| `bullet_point#1..5` | 5 viñetas ≤ 250 |
| `generic_keyword` | ≤ 250 **bytes UTF-8**, sin palabras del título, años ni cilindradas |
| `oem_equivalent_part_number#1..5` | OEM (no equivalencias de competencia) |
| `auto_part_position#1..2` | Posición mapeada a los valores válidos; sin mapeo → vacío |
| `compatibility_options#1..3` | `Armadora Modelo inicio-fin` |
| `automotive_fit_type` | Ajuste específico (universal si la compat es universal) |
| `fulfillment_availability…quantity` | Stock del master (`None` → vacío) |
| `…lead_time_to_ship_max_days` | Tiempo de tramitación de pantalla (1–30, default 3) |
| `purchasable_offer…our_price` | `calcular_precio` con la comisión Amazon; `None` → vacío, nunca 0 |
| Constantes | `number_of_items` 1, `is_assembly_required` No, `skip_offer` No, `condition_type` Nuevo, canal "Gestionado por el vendedor", `merchant_shipping_group` "Plantilla de Amazon", `country_of_origin` México, garantía "De dos meses con el vendedor", DG "No aplicable", `contains_liquid_contents` No |

## Reglas de texto (no romper)

1. **Título** — cascada, nunca se recorta texto: `Producto Marca para Armadora Modelo años …`
   (armadora principal; **cada modelo con sus propios años**, compartidos sólo si todos
   coinciden; motor sólo con un modelo) → sin marca → con alias (`ALIAS_PRODUCTO*`) → sin
   armadora. Si nada cabe en 75 → hoja «Por corregir». 🔴 Unir varios modelos bajo un solo rango
   de años exagera la compatibilidad: no hacerlo.
2. **Nada en MAYÚSCULAS** (Amazon lo prohíbe): `tipo_titulo` conserva tokens con dígitos, siglas,
   MixedCase y conectores en minúscula. Si > 70 % de las letras van en mayúscula, el texto
   completo pasa por `tipo_titulo`. Caracteres prohibidos `! $ ? _ { } ^ ¬ ¦` se eliminan.
3. **Viñetas**: 1 compatibilidad (corta por entradas completas + "y N más (ver descripción)"),
   2 número de parte + OEM, 3 especificaciones, 4 marca + garantía, 5 verificar vehículo. Nunca vacías.
4. **Descripción** ≤ 2,000: producto/marca/número de parte → OEM → especificaciones →
   compatibilidades → descripción base. Si no cabe, se recortan primero las compatibilidades;
   si la base sola excede → 400. La descripción base de Amazon es propia (corta y neutra; sin
   promociones ni contacto).
5. **Paridad con ML**: precio, stock, marca y fotos salen con las mismas reglas que la
   plantilla de ML del mismo proveedor (KIMS en USD × tipo de cambio, GONHER/DIFIRSA sin stock,
   SPR `#N/A` sin precio…).

## Endpoints

`POST /api/publicaciones/analizar` y `/generar` aceptan `marketplace` (`ml` default | `amazon`;
otro → 400). Amazon exige `plantilla_amazon`; `/generar` además `nodo_amazon` (debe existir en
la plantilla) y `tiempo_tramitacion`. `publicaciones_ml` se ignora. **Kits VAZLO + Amazon → 400**.
Ambos siguen como `def`. Archivo `amazon_<prov>_<N>.xlsx`; headers `X-Amazon-Fichas`,
`X-Amazon-Por-Corregir` (+ los `X-Imagenes-*` de siempre). El historial guarda
`reportes_publicaciones.marketplace` (`ml` | `amazon`, migración idempotente).

## Pantalla

Selector **Destino** arriba del proveedor. Con Amazon: archivo obligatorio «Plantilla de
Amazon», se oculta «Publicaciones ML», Categoría ML y Envío; aparecen Nodo de búsqueda y
Tiempo de tramitación; la comisión cambia a 15 %; tarjetas en fichas; avisos de marcas no
registradas en la plantilla y de fichas «Exento de GTIN». Historial con columna Destino.

## Línea base (masters locales + plantilla real, 2026-12-16)

KIMS 4,851 fichas (1 por corregir, 1,654 EAN) · GONHER 859 (833 UPC) · VAZLO 5,089 ·
DIFIRSA 851 · SPR 5,467. Todos los títulos ≤ 75. Regresión: `test_publicaciones_amazon.py` 74/74.

## Riesgos y pendientes

- 🔴 **Marcas**: la plantilla de la cuenta sólo lista ACDelco/RELUVSA. Las fichas con marca de
  proveedor se rechazan hasta que Gaby la dé de alta en Seller Central (la UI lo advierte).
- **Exención de GTIN**: sólo sirve si la marca la tiene aprobada.
- Peso/medidas del paquete: sólo KIMS los trae; llenarlos si el piloto los exige.
- Fila de ejemplo 6 y hoja «Imágenes» sin imágenes tras escribir: revisar en el piloto.
- Cruce «ya publicado» contra el inventario de Amazon (fase 2); tabla línea → nodo; Kits VAZLO;
  confirmar la comisión real de Automotriz.
- **Siguiente paso: piloto con Gaby de ≤ 15 fichas** y leer el informe de procesamiento.
