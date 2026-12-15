# Master VAZLO — Publicaciones masivas (`master_vazlo`)

> Leer completo antes de tocar `_leer_master_vazlo`, `_motor_vazlo`, `_titulo_vazlo`,
> `_describir_vazlo`, `ALIAS_PRODUCTO_VAZLO` o la rama `master_vazlo` de
> `generar_filas_con_reporte`. Regresión: `backend/scripts/test_publicaciones_vazlo.py`.

## Pedido de Gaby (2026-12-03)

> *"la pestaña que se usará es la de soporte (primera) el SKU es el columna G PRODUCTO, el
> titulo lo que quiero es la F, E y lo mismo de siempre que es marca modelo cilindraje y
> años. lo que quiero que vaya en descripción es todo eso pero aparte lo de la columna H
> especificaciones de la columna I. quedaría pendiente por el momento solo el precio (por
> lo pronto yo se lo agrego manualmente pero me gustaría que estuviera programado […]) y
> fotografías quedaría pendiente"*

## Decisiones de Mario

| # | Decisión |
|---|---|
| 1 | Se lee **sólo la primera pestaña**. Gaby consolida ahí todos los productos. Las demás se ignoran. |
| 2 | SKU = **columna G tal cual** (`5050`, `30-578`, `7708H-MX`). Sin prefijo `VAZLO-`. |
| 3 | ~~Años como KG (rango + bloques)~~ → **sólo el rango `inicio/fin`** (cambio 2026-12-07): una publicación por compatibilidad, sin bloques ni años sueltos. Un solo año → `1997`. |
| 4 | Stock **opcional**: si la columna está vacía en todo el archivo, `Cantidad` y la bodega VAZLO quedan vacías. Si trae algún dato, se valida igual que KG. |
| 5 | Marca = `VAZLO` por default (editable en la UI). |
| 6 | Columna K = **costo sin IVA en MXN** → `calcular_precio`. Vacía → Precio y Envío Gratis vacíos. |
| 7 | Una descripción mayor a 32,000 caracteres se recorta por compatibilidades **completas** y se agrega "…y N compatibilidades más". |
| 8 | ~~Fotos pendientes~~ → **archivo de fotos VAZLO opcional** (2026-12-11, ver sección Fotos). La columna J sigue ignorada (viene vacía). |
| 9 | **Gaby consolida TODAS las pestañas (SUSPENSION, AMORTIGUADORES, CUBREPOLVO) en la primera** (2026-12-11). El lector no cambia: sigue leyendo sólo la primera. |

## Columnas (primera pestaña, ubicadas por encabezado)

| Col | Encabezado | Uso | Obligatoria |
|---|---|---|---|
| A | MARCA | Armadora (título y descripción) | ✅ |
| B | MODELO | Título y descripción | ✅ |
| C | CILINDRAJE | Motor normalizado (ver abajo) | ✅ |
| D | AÑOS | `AAAA-AAAA`; cualquier otro valor excluye la fila | ✅ |
| E | POSICIÓN | Título; `-` o vacío se omite | ✅ |
| F | LINEA | Producto: título, filtro y envío por línea | ✅ |
| G | PRODUCTO | **SKU** (`5050.0` → `5050`) | ✅ |
| H | DESCRIPCION | Nota por compatibilidad en la descripción | opcional |
| I | Notas Esp | "Especificaciones:" del SKU (únicas) | opcional |
| J | Link imagen | **Ignorada** (viene vacía; las fotos van en archivo aparte) | — |
| K | Precio | Costo sin IVA MXN | opcional |
| L | Existencias | Stock | opcional |

Si falta algún encabezado obligatorio → 400 con la lista. Si se elige otro proveedor y se sube
este master → 400 "parece ser el master de VAZLO".

## Normalización

- **CILINDRAJE** (`_motor_vazlo`): `L4 2` → `L4 2.0L`; `V6 3.5` → `V6 3.5L`; `- -` → omitido;
  `V6 -` → `V6`; `- 2.5` → `2.5L`; `- ELECTRIC…` → `Eléctrico`. Cualquier otro valor
  (`R2 1.3` → `R2 1.3L`, `L 249CC-CID`) pasa sin inventar datos.
- **Duplicados**: misma (marca, modelo, motor, posición, línea, años) en el mismo SKU = una sola
  publicación. Si sólo cambia H (`AUT.` / `STD.`), las notas se juntan en la descripción.
- Un SKU puede tener varias LINEA (11 en SOPORTE). La línea del título y del filtro sale de
  **cada compatibilidad**, igual que en CAUPLAS.

## Título (máximo 60, nunca se recorta)

Cascada de `_titulo_vazlo`:
1. `LINEA POSICIÓN para MARCA MODELO MOTOR AÑOS`
2. sin MARCA
3. con `ALIAS_PRODUCTO_VAZLO` (p. ej. `SOPORTE DE FLECHA CARDAN` → `Soporte Cardan`)

Nunca se cortan posición, modelo, motor ni años. Lo que no cabe va a la hoja
**Títulos por corregir** con la fila completa. Años: `_variantes_vazlo` — **sólo el rango**
(`1998/2002`), sin bloques. 🔴 Si el rango no cabe, **no se parte en bloques**: va completo a
"Títulos por corregir" (decisión de Mario 2026-12-07). KG sigue con `_variantes_master` (bloques).

⬜ Los alias son una propuesta técnica: **falta que Gaby los valide**.

## Descripción

```
LINEA(s)
Número de parte: SKU
Especificaciones:            <- columna I, únicas
Compatibilidades:
HONDA ACCORD L4 2.3L 1998-2002 DER. — AUT. / STD.   <- H al final
…y N compatibilidades más    <- sólo si excede 32,000
<descripción base de Gaby>
```

## Precio y stock

- K se interpreta como costo sin IVA: `precio = costo × 1.16 × (1+utilidad) / (1−13%)` más el
  envío por línea cuando exista. Envío Gratis se deriva del precio (regla común ≥ $299).
- K vacía en todo el archivo → sin errores, Precio vacío. Si K trae datos, un SKU con precio
  vacío, inválido o distinto entre filas **se publica sin precio** y se reporta.
- L vacía en todo el archivo → `stock=None` (Cantidad y VAZLO vacías, otras bodegas en 0).
  Si L trae datos → validación estricta KG: vacío/texto/negativo/decimal/inconsistente excluye el SKU.

## Fotos (2026-12-11)

Archivo **opcional** `imagenes-vazlo.xlsx`: export del almacenamiento de AutoAzur con
`NOMBRE`, `URL` (`ULTIMA MODIFICACION` y `CALIDAD` se ignoran). Lector:
`services/imagenes_vazlo.py`. Sin el archivo, Imagen1–10 quedan vacías como antes.

- 🔴 **Sólo la carpeta `/VAZLO/`** (segmento inmediato al archivo) del host exacto
  `stoautoazurprod.blob.core.windows.net`. El contenedor es compartido (ESAEVER, GONHER,
  MICHELLE, LLANTAS…): sin este filtro, focos ESAEVER `1157.png` cruzaban con SKU de SOPORTE.
- 🔴 **Nombre completo = SKU = Imagen1.** NO se usa la regla `SKU-2` de CAUPLAS/AG: los SKU
  llevan guion (`20-039` se leería como SKU `20` foto 39). `SKU (n)` = Imagen n+1.
- La misma galería va a todas las publicaciones del SKU (y a "Títulos por corregir").
- Después pasa por `validacion_imagenes.filtrar_imagenes` con
  `perfil.minimo_pixeles_imagenes`.
- ✅ **Resolución:** las fotos de VAZLO miden **800×800** (muestra de 25 + 160, 2026-12-11).
  Con el mínimo común de 1200 se eliminaban todas. Desde 2026-12-15 el perfil VAZLO usa
  **800** (decisión de Mario; los demás proveedores siguen en 1200) y escribe Imagen1–10.
  Kits VAZLO: ver `docs/kits-vazlo-portal.md`.

Medición con el archivo real (7,249 URL): 6,718 de la carpeta VAZLO; con los SKU de las 4
pestañas, **6,471 SKU con foto** (97% de SUSPENSION; SOPORTE, AMORTIGUADORES y CUBREPOLVO
0). 532 URL de otras carpetas descartadas, 246 sin SKU. Validar las 6,471 URL: ~131 s
estimado (límite 240 s). Con el master actual (sólo SOPORTE) el cruce da 0.

## Cruce con Publicaciones ML

Exacto `SKU + título normalizado`, como KG (sin metadato de compatibilidad → lookup O(1)).
Las publicaciones vivas de VAZLO usan `VAZLO-30-578&30-578`; al partir por `&` la parte
`30-578` coincide con la columna G.

## Línea base (archivo real `MASTER VAZLO.xlsx`, pestaña SOPORTE; sólo rangos desde 2026-12-07)

| | |
|---|---|
| Filas | 37,131 |
| SKU | 5,089 |
| Compatibilidades válidas | 35,636 (1,495 duplicadas que sólo cambian H) |
| Publicaciones | **30,815** (antes 128,433 con bloques de años) |
| Títulos por corregir | 4,665 (antes 8,281) |
| Descripción más larga | 21,196 caracteres |
| Generar el xlsx completo | ~6 s, **~340 MB de memoria pico**, 4 MB (antes ~25 s, ~1.05 GB, 15 MB) |

## ⚠️ Riesgos conocidos

- **Volumen/memoria:** con sólo rangos el libro completo pide ~340 MB (antes ~1 GB). Generar
  **por línea** sigue siendo la opción más ligera (el filtro de Producto ya existe). Si Railway
  se queda corto, el paso siguiente es pasar `escribir_xlsx` a `write_only` (afecta a todos los
  proveedores, va en un cambio aparte).
- **SKU sin prefijo:** en el Módulo 1, el paso 1 del matcher acepta coincidencias parciales del
  código. Un SKU corto (`5050`) publicado sin `VAZLO-` podría cruzar con la factura equivocada.
  Decisión de Mario: publicar tal cual; vigilarlo.
- **Gaby SÍ las va a consolidar (2026-12-11):** AMORTIGUADORES, SUSPENSION y CUBREPOLVO
  suben el total a ~370k publicaciones y hay SKU con descripciones de hasta 195k caracteres
  (se recortan con "…y N más").
