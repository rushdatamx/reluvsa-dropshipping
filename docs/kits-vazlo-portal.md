# Kits VAZLO en el portal (Publicaciones masivas + Módulo 1)

> Leer completo antes de tocar `backend/services/kits_vazlo.py`, la tabla
> `kits_vazlo_codigos`, la opción "Kits VAZLO" de `routers/publicaciones.py`, la hoja
> "Kits por revisar" de `generador_plantilla.escribir_xlsx` o el cruce VAZLO de
> `matcher._match_por_kit`.
> Regresión: `backend/scripts/test_kits_vazlo_portal.py` (todos los casos en verde).
> Regla de los kits (APROBADA por RELUVSA el 2026-12-11, **no se rediseña**):
> `kits-vazlo/LOGICA-KITS-VAZLO.md`.

## Qué hace

En **Publicaciones masivas → VAZLO → "Kits VAZLO"**, Gaby sube el mismo master VAZLO (primera
pestaña) y, opcionalmente, el mismo archivo de fotos de AutoAzur (`imagenes-vazlo.xlsx`).
El portal:

1. Arma los kits con la regla aprobada: es una copia fiel del script `kits-vazlo/generar_kits_vazlo.py`,
   que queda como referencia. La prueba exige resultados idénticos con el master real.
2. Asigna a cada kit su **código KVZ permanente**.
3. Al **generar**, carga las piezas de todos los kits en `kit_componentes` con el proveedor
   VAZLO (Módulo 1).
4. Escribe la plantilla con tres hojas: **Publicaciones**, **Títulos por corregir** y
   **Kits por revisar**.

No toca la API de Mercado Libre.

## 🔴 Códigos KVZ permanentes (`kits_vazlo_codigos`)

- **Firma** = `LÍNEA|sku×cant,sku×cant…` (piezas ordenadas). Es la identidad del kit.
- Una firma conserva su código para siempre. **Un código nunca se reutiliza**, aunque el kit
  desaparezca del master y vuelva después.
- Si la tabla está vacía, se numera en el orden del script (línea, piezas): reproduce el Excel
  que vio RELUVSA si el master es el mismo. Después, cada firma nueva recibe `MAX + 1`.
- `BEGIN IMMEDIATE` antes de leer el máximo, para que dos generaciones simultáneas no repitan
  número.
- **Por qué:** el script numeraba en cada corrida. Quitar un SKU del master renumeraba del 28%
  al 94% de los kits (medido 2026-12-15). En ML y en `kit_componentes`, un KVZ ya publicado
  habría pasado a ser otro juego de piezas sin que nadie lo note.
- Como el código va ligado a las piezas, **un KVZ nunca cambia de composición**. Por eso la
  carga a `kit_componentes` sólo agrega o confirma relaciones: nunca hay que borrar.
- `/analizar` **no escribe**: muestra códigos provisionales y cuántos serían nuevos. Los
  códigos se registran en `/generar`.

## Publicaciones

- Una fila por **kit × auto × rango de años** (los años seguidos se juntan, como en el script).
- **SKU y Modelo** = `KVZ-#####`. **Marca** = VAZLO.
- **Precio, Cantidad y bodega VAZLO** salen de las piezas (ver «Precio y stock del kit»). Las
  otras bodegas van en 0, como en el resto de proveedores.
- **Título**, máximo 60 caracteres y nunca recortado. Se prueba en cascada:
  1. `KIT|PAR|JUEGO <LÍNEA> para <MARCA> <MODELO> <MOTOR> <AÑOS> <VERSIÓN>`
  2. sin MARCA
  3. `Kit|Par|Juego <alias>` con `ALIAS_PRODUCTO_VAZLO`, sin marca

  El motor `- -` (sirve para cualquier motor) no aparece. Lo que no cabe va a
  **Títulos por corregir** con la fila completa.
- **Descripción:** nombre del kit, `Marca: VAZLO`, `Incluye:` (`2 × 60-086 (DEL. IZQ. / DEL. DER.)`),
  `Compatibilidades:` (todos los autos del kit) y la descripción base. Tope de 32,000
  caracteres, recortando por compatibilidades completas con "…y N compatibilidades más".
- **Fotos:** las de sus piezas. Primero la principal de cada pieza, en el orden del kit;
  después las adicionales, sin repetir y hasta 10. Si una pieza no tiene foto propia, se usa
  la de su gemela `-MX`. VAZLO escribe Imagen1–10 (`BODEGAS_10_IMAGENES`).
- 🔴 **Kits "¿Revisar?"** (una posición con 2 o más piezas que no se distinguen por versión): el
  kit trae **las dos opciones**. **Nunca van a Publicaciones**, porque el cliente recibiría
  piezas de más. Van a **Kits por revisar**, con las 39 columnas más `DETALLE A REVISAR`, para
  que Gaby decida.
- **Componentes de kits** (pedido de Gaby, 2026-12-17): pestaña al final del libro con **una
  fila por pieza** de cada kit que quedó en el archivo: `KIT (KVZ)`, `NOMBRE DEL KIT`, `LÍNEA`,
  `PIEZA (SKU VAZLO)`, `CANTIDAD` (número), `POSICIÓN` y `HOJA` (Publicaciones / Títulos por
  corregir / Kits por revisar). Tiene autofiltro: filtrar una pieza muestra todos los kits que
  la traen. Respeta el filtro por línea y «solo faltantes». «Kits por revisar» suma la columna
  **COMPONENTES** (`2 × 40-057 (DEL.); 2 × 40-382 (DEL.)`) después de `DETALLE A REVISAR`.
  `kits_vazlo.piezas_en_orden` es la fuente única de esto y de «Incluye:», así que nunca
  difieren. 🔴 **Publicaciones no lleva columnas extra**: es la plantilla de ML con columnas
  fijas; las pestañas extra no se suben.
- Filtro por **línea** (`lineas`) y cruce contra el reporte de Publicaciones ML
  (`cruzar_variantes`, por SKU + título), igual que los demás masters.

## 🔴 Precio y stock del kit (2026-12-22, pedido de Gaby)

Fuente: **el mismo master**, columnas `Precio` (K, costo sin IVA en MXN) y `Existencias` (L) de
cada pieza. `kits_vazlo.leer_master(ruta, con_datos=True)` las lee por SKU original, y
`filtrar_kits_con_datos` decide qué kits se crean. **El armado (`generar`) no cambia.**

- **Costo del kit** = Σ (costo de la pieza × cantidad en el kit). Un par cuenta doble.
- **Precio** = `calcular_precio(costo_kit, línea, params)`: la fórmula de todos los proveedores
  (IVA, utilidad, envío de pantalla / `ENVIO_POR_LINEA` una vez por publicación, comisión
  dividida), con los parámetros que Gaby teclea. Envío Gratis sale del precio, como siempre.
- **Cantidad y bodega VAZLO** = kits armables = `min(stock de la pieza // cantidad)`. Un **0 sí
  se escribe**: hay datos, pero no alcanza para armar uno.
- 🔴 **Si a UNA pieza le falta costo o stock, el kit NO se crea** (decisión de Mario): no sale en
  ninguna hoja, no recibe código KVZ y no entra a `kit_componentes`. Un precio sin una pieza
  saldría barato. Mismo criterio de validez que las piezas sueltas VAZLO: vacío, inválido, ≤ 0
  (costo), decimal o negativo (stock) o **distinto entre filas del mismo SKU** = sin dato.
- **Gemelas `-MX`:** si la pieza del kit (`7872-MX`) no trae dato completo, se toma el de su
  gemela (`7872`), y al revés. Es la misma pieza.
- **Kits por revisar** siguen la misma regla. Si están completos, se calculan sobre todas las
  piezas listadas (incluidas las dos opciones); son para que Gaby decida, no se publican.
- **Análisis:** `kits.excluidos_sin_datos`, `kits.piezas_sin_datos` y `errores` (una fila por
  pieza: motivo y cuántos kits bloquea, ordenadas de más a menos kits). Si no queda **ningún**
  kit (master sin Precio/Existencias) → 400 con un mensaje que lo explica.
- Si un kit excluido vuelve a estar completo, recibe su código entonces (`MAX + 1`); ningún
  código se mueve ni se reutiliza.

Medido con el master unificado más un precio de prueba de $100 y `STOCK VAZLO.xlsx` (nov):
11,136 kits creados, 927 no creados por 373 piezas sin datos, 25,730 publicaciones;
Cavalier (8476H + 8607) = (200 × 1.16 × 1.5) / 0.87 = $400.00. Analizar ~13 s, generar una
línea ~14 s, pico ~345 MB.

## Módulo 1: `kit_componentes`

- Se carga **al generar**, en la misma transacción que los códigos, con **todos** los kits
  creados del master (no sólo las líneas filtradas; los que no tienen costo o stock no entran), `proveedor_id` = VAZLO y el código de pieza tal cual
  del master. En las gemelas, con `-MX`.
- 🔴 La carga **no es accesoria**: si falla, la descarga falla (500 con mensaje claro). Un kit
  publicado sin sus piezas dejaría sus facturas sin cruzar.

## Matcher: cruce EXACTO para VAZLO

- Evidencia: VAZLO factura el código exacto del master (FMX0092818 → `7872-MX`, la gemela -MX;
  FMX0087277 → `20-355`, que no tiene gemela). Sólo hay PDF; falta ver un XML. Decisión de
  Mario: desplegar sin esperarlo.
- `_match_por_kit_vazlo`: el componente debe ser `base`, `base-MX` o `baseMX`, donde `base` es
  el código facturado sin el sufijo `-?MX`. **Sin substring ni tokens.** Es la única tolerancia.
- **Por qué:** 923 de 11,910 piezas de kits VAZLO caben dentro de otra distinta (`1012` ⊂
  `1012R`, `1002` ⊂ `6451002`). Con substring, la factura caería en el kit equivocado.
- Se conservan las guardas comunes: pieza ya cubierta en la venta, filtro y orden por fecha, y
  el desempate entre kits distintos (pedido → descripción → `None`), extraído a
  `_elegir_venta_kit`.
- Si el exacto no encuentra nada, VAZLO sigue el camino general **sólo sobre las relaciones sin
  proveedor** (Excel de kits de Gaby). Las del portal nunca se comparan por substring.
- Si el XML real trae otro código, el concepto queda **pendiente** (visible), nunca mal
  cruzado. Con el primer XML de VAZLO que entre al portal hay que verificar `NoIdentificacion`
  y si trae el número de venta de ML (el PDF lo imprime en "Orden Compra").

## Fotos de VAZLO: mínimo 800 px

Las fotos de AutoAzur miden 800×800. Decisión de Mario (2026-12-15): el perfil VAZLO baja a
`minimo_pixeles_imagenes=800`, para piezas y kits. Los demás proveedores siguen en 1200.

## Cifras (master unificado, 2026-12-15)

| | |
|---|---|
| Kits | 12,063 (4,166 por revisar) |
| Publicaciones | 27,454 en Publicaciones · 3,032 títulos por corregir · 9,542 en Kits por revisar · 23 duplicadas |
| kit_componentes | 29,701 relaciones (proveedor VAZLO) |
| Fotos | 5,482 kits con todas · 252 con algunas · 6,329 sin foto |
| Tiempo y memoria (local) | analizar ~13 s; generar una línea ~14 s; ~385 MB de pico |

## Pendientes

- Que Gaby llene Precio y Existencias en el master (el unificado de dic-2026 los trae vacíos:
  con él no se crea ningún kit).
- Verificar con el primer XML de VAZLO el código facturado y si trae el número de venta (para
  un cruce directo por número, como CAUPLAS).
- Gaby: decidir qué hacer con los kits por revisar y validar los alias de línea.
