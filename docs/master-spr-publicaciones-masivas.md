# Master SPR — Publicaciones masivas (`master_spr`)

> Leer completo antes de tocar `_leer_master_spr`, `_hojas_spr`, `_costo_spr`, `_anios_spr`,
> `_motor_spr`, `_titulo_spr`, `_describir_spr`, `ALIAS_PRODUCTO_SPR`, `ALIAS_POSICION_SPR`
> o la rama `master_spr` de `generar_filas_con_reporte`.
> Regresión: `backend/scripts/test_publicaciones_spr.py` (50/50).

## Pedido de Gaby (2026-12-14)

> *"así me mandó la información el proveedor con varias pestañas, quería ver si podíamos
> trabajar de esta forma con las 4 pestañas o si es necesario unificarlo […] La primera creo
> que va por el tema de las medidas, pieza y está muy bien para la descripción, en la segunda
> están las equivalencias […] la tercera es para las conversiones con otras marcas […] y la
> cuarta pestaña son las compatibilidades. […] También vienen piezas y precio"*

**Respuesta: no hace falta unificar.** El portal lee `MASIVO SPR.xlsx` tal cual. Las 4
pestañas se unen por `PRODUCTO` (= SKU).

## Decisiones de Mario (2026-12-14)

| # | Decisión |
|---|---|
| 1 | **Marca de ML = `EMPRESA` de cada SKU** (Partech, Rodatech o Shark). El campo Marca de la pantalla queda bloqueado para SPR. |
| 2 | `Precio` (PROPIEDADES) = **costo sin IVA en MXN** → `calcular_precio` (fórmula común). |
| 3 | Bodega nueva **`SPR`**: columna 39 de la plantilla, **al final**, sin mover las anteriores. |
| 4 | **Fotos vacías por ahora** (el master no trae). Imagen1–10 quedan para captura manual; no se declaran dominios. |
| 5 | ~~Años como VAZLO (sólo rango)~~ → **cambiado el 2026-12-15 (pedido de Gaby: "de spr no se desglosa por años")**: como KIMS, **una publicación por cada año del tramo + otra con el rango completo** (`1999`, `2000`, `1999/2000`; un año suelto → sólo `2007`). Sin bloques de años con espacios y sin partir el rango. |

## Las 4 pestañas

Se ubican por nombre (`APLICACIONES`, `PROPIEDADES`, `OEMS`, `CONVERSIONES`) y, si se
renombran, por la huella de sus encabezados (CONVERSIONES = MARCA + CÓDIGO **sin** MODELO, para
no confundirla con APLICACIONES).

| Pestaña | Encabezados | Uso | Obligatoria |
|---|---|---|---|
| APLICACIONES | EMPRESA, LÍNEA, PRODUCTO, DESTACADO, MARCA, MODELO, AÑOS, BODYSTYLE, MOTOR, … , POSICIÓN, NOTAS (25) | **Una publicación por compatibilidad** | ✅ |
| PROPIEDADES | EMPRESA, LÍNEA, PRODUCTO, NOMBRE, VALOR, Precio, Existencias | "Especificaciones" + **costo y stock por SKU** | ✅ |
| OEMS | EMPRESA, LÍNEA, PRODUCTO, ENSAMBLADORA, CÓDIGO | "Números OEM" agrupados por armadora | opcional |
| CONVERSIONES | EMPRESA, LÍNEA, PRODUCTO, MARCA, CÓDIGO | "Equivalencias con otras marcas" | opcional |

Si falta APLICACIONES o PROPIEDADES → 400 con mensaje claro. Si se sube el master SPR con otro
proveedor elegido → 400 "parece ser el master de SPR".

## Reglas de lectura

- **SKU** = PRODUCTO tal cual (`CM-968`, `RT-131107`, `BA-602`).
- **Costo:** número o texto `$1,051.13`. `#N/A`, `-` o vacío → **sin precio** (celda vacía,
  nunca 0), se reporta y el SKU se publica igual. Costos distintos dentro del SKU → sin precio.
- **Stock:** `Existencias` con la validación común (`_stock_entero`). `#N/A` o inválido →
  **el SKU se excluye**, reportado **una vez por SKU** (PROPIEDADES repite el dato en cada
  propiedad). Un SKU con aplicaciones pero sin PROPIEDADES también se excluye.
- **LÍNEA = EMPRESA** (repuestos/accesorios: `BA-630 GASKET`, `MEDIDOR DE BANDA`) → fila excluida.
- **AÑOS:** `1999-2000`, `2007` o varios tramos `2000-2003, 2007-2008` (cada tramo es una
  compatibilidad). Si algún tramo es inválido se reporta la fila completa.
- **MOTOR:** se quita `(1618CC)`. Varios motores (`L4 2.0L / L4 2.5L`) se conservan; `-` → vacío.
- **Duplicados:** misma (marca, modelo, motor, posición, años) en el SKU = una publicación; sus
  notas se juntan.
- **Atributos** (COMBUSTIBLE, TRACCIÓN, TRANSMISIÓN, ASPIRADO, VELOCIDADES, VÁLVULAS, …) y
  NOTAS distintos de `-` van a la compatibilidad **en la descripción**, nunca al título.
- **DESTACADO** se ignora.

## Título (máximo 60, nunca se recorta)

Cascada de `_titulo_spr`:
1. `LÍNEA POS para MARCA MODELO MOTOR AÑOS`
2. sin MARCA
3. con `ALIAS_PRODUCTO_SPR` (`Zapatas para Freno de Tambor` → `Zapatas Freno Tambor`)

**Desglose de años (`_variantes_spr`, 2026-12-15):** cada tramo `inicio-fin` da una etiqueta por
año (`2000`, `2001`, …) más el rango completo `inicio/fin` al final; un tramo de un solo año da una
sola etiqueta. Cada etiqueta pasa por la cascada **por separado**: si el rango no cabe en 60, los
años sueltos (5 caracteres más cortos) sí pueden publicarse, y sólo lo que no cabe va a Títulos por
corregir. Los tramos de `2000-2003, 2007-2008` no se cruzan: 2004–2006 no se publican. La columna de
años de cada fila (`FilaPublicacion.aplicacion`) lleva la etiqueta de la variante. La descripción
sigue listando cada compatibilidad con su rango.

Posición por `ALIAS_POSICION_SPR` (`DEL` → `Del.`, `TRAS-IZQ` → `Tras. Izq.`, `DEL-TRAS` →
`Del. y Tras.`). Un valor fuera del mapa (`DÁMPER`, `TOPE`) no va al título pero sí a la
descripción. Lo que no cabe va a **Títulos por corregir** con la fila completa (casi siempre
compatibilidades con varios motores).

⬜ Los alias de línea y posición son una propuesta técnica: **falta que Gaby los valide**.

## Descripción

```
Bomba de Clutch

Marca: Partech
Número de parte: CM-968

Especificaciones:            <- PROPIEDADES "Nombre: Valor"
Diámetro del cilindro: 18.2

Números OEM:                 <- OEMS por ensambladora
GM: 15049053, 15727261

Equivalencias con otras marcas:   <- CONVERSIONES por marca
LUK: LMC349

Compatibilidades:
CHEVROLET C2500 V8 6.5L 1999-2000 — DIESEL, ESTÁNDAR, 18.12MM
…y N compatibilidades más    <- sólo si excede 32,000
<descripción base de Gaby>
```

## Línea base medida (`MASIVO SPR.xlsx`, 2026-12-15)

| | |
|---|---|
| Filas APLICACIONES | 40,309 |
| SKU en APLICACIONES | 5,758 |
| SKU utilizables | **5,467** |
| Excluidos por Existencias `#N/A` | 243 SKU |
| Sin fila en PROPIEDADES | 48 SKU |
| Filas con LÍNEA = EMPRESA | 24 |
| Años inválidos | 1 fila |
| SKU sin precio (se publican) | 1 |
| Compatibilidades válidas | 40,562 |
| **Publicaciones** (desde 2026-12-15, cada año + rango) | **226,082** (Rodatech 120,711 · Partech 74,456 · Shark 30,915) |
| Títulos por corregir | 6,676 |
| Tiempo local | ~43 s todo (lectura + generación + xlsx); **~2.0 GB de pico**; xlsx de 24.5 MB |
| Antes (sólo rango, hasta 2026-12-15) | 37,394 publicaciones · 2,036 por corregir · ~460 MB |

## Pendientes

- Gaby valida alias de línea y posición.
- Fotos SPR (Mario define la fuente).
- Costo de envío por línea (pendiente común del módulo).
- 🔴 Vigilar memoria en Railway: generar TODO el archivo pica ~2 GB desde el desglose por año
  (openpyxl en modo normal). Si tumba el servicio, generar por línea (la UI ya lo avisa) o pasar
  `escribir_xlsx` a `write_only`.
