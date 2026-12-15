# Kits automáticos VAZLO — lógica (v2: igual que el buscador de VAZLO)

> 2026-12-07. Script: `generar_kits_vazlo.py`. No toca el portal, la BD ni la API de ML:
> es un proceso Excel → Excel. La versión anterior (v1, recetas que combinaban líneas)
> quedó en `v1-recetas/` sólo como referencia; **la vigente es ésta**.
> Historia completa de la sesión (decisiones, errores, dónde tocar el script):
> `SESION-2026-12-07.md`.

## Archivos

| Archivo | Qué es |
|---|---|
| `MASTER VAZLO UNIFICADO.xlsx` | Insumo: las 4 pestañas del master (SOPORTE, SUSPENSION, AMORTIGUADORES, CUBREPOLVO) pegadas en SOPORTE. |
| **`KITS VAZLO.xlsx`** | Resultado. |
| `generar_kits_vazlo.py` | Generador (~45 s). Correrlo dos veces da el mismo archivo y los mismos códigos. |
| `imagenes-vazlo.xlsx` | Opcional: export de fotos de AutoAzur (NOMBRE, URL). Ver "Fotos". |
| `KITS VAZLO (aprobado 2026-12-07).xlsx` | Respaldo del Excel que **RELUVSA aprobó** (sin fotos). |

```bash
backend/.venv/bin/python -I kits-vazlo/generar_kits_vazlo.py \
  "kits-vazlo/MASTER VAZLO UNIFICADO.xlsx" "kits-vazlo/KITS VAZLO.xlsx" \
  "kits-vazlo/imagenes-vazlo.xlsx"
```

Sin el 3er argumento sale idéntico al Excel aprobado (verificado celda por celda).

> ✅ **2026-12-11: RELUVSA aprobó este Excel.** La regla de los kits no se cuestiona ni se
> rediseña; los cambios posteriores sólo **agregan** columnas o pestañas.

## La regla

El buscador de vazloautoparts.com **no tiene lógica de kits**: es un filtro. Revisado en la
pestaña Network el 2026-12-07, la búsqueda es:

```
busqueda.php?tipoBsq2=catalogo&ceMarca=6&ceModelo=300&ceAnio=2024&ceCilind=5 / 4&ceLinea=1
```

Filtra **sólo** por marca, modelo, año, cilindraje y línea, y muestra todas las piezas que
cumplen. No filtra por posición ni por versión. El servidor devuelve la página ya armada,
sin ningún campo de "kit".

Por eso:

> **Kit = MARCA + MODELO + AÑO + CILINDRAJE + LÍNEA → todas las piezas que salen.**

Ejemplo comprobado contra la página: CHEVROLET CAVALIER 2024, L3 1.3, SOPORTE DE MOTOR →
8476H (DER.) + 8607 (TRAS., AUT.) = `KVZ-09357`, igual que en la web.

### Ajustes sobre la búsqueda de la página (decisiones de Mario)

1. **Opción A: separar por versión.** Si hay piezas que sólo van en AUT/STD, GASOLINA/DIESEL o
   2WD/4WD (según la nota H), salen kits distintos por versión, para que nadie reciba una pieza
   que no le queda. Si el archivo sólo trae una versión, el kit dice para cuál es (el del
   Cavalier dice `AUT.`). Si todas las versiones dan el mismo kit, no se etiqueta.
   - AUT / AUTOMATIC → `AUT.`; STD / MANUAL → `STD.`
   - GASOLINA / GAS → `GASOLINA`; DIESEL / TDI → `DIESEL`
   - 2WD / RWD / FWD / 4X2 → `2WD`; 4WD / AWD / 4X4 → `4WD`
2. **La misma pieza en los dos lados es un par** (cantidad 2). Ej. Sentra: 2 × rótula 60-086.
3. **Gemelos -MX:** 467 SKU vienen como `X` y `X-MX` con las mismas compatibilidades. Es la
   misma pieza, así que se usa la **-MX**.

## Cantidades

- Cada posición distinta es una pieza.
- En las líneas que van **una por rueda**, una posición **sin lado** (`DEL.`, `TRAS.`, `INT.`,
  `RUEDA`, `DEL. EXT.`) significa izquierda + derecha = **2**. Esas líneas son: AMORTIGUADORES Y
  STRUTS, AMORTIGUADORES QUINTA PUERTA, BASE DE AMORTIGUADOR, CUBRE POLVO, TERMINAL DIRECCIÓN,
  RÓTULA, HORQUILLA, TORNILLO ESTABILIZADOR, GOMAS BARRA ESTABILIZADORA, JUNTAS HOMOCINETICAS,
  BUJE DE HORQUILLA.
- En el resto (soportes, brazo pitman, cople, topes que ya vienen en juego, etc.), una
  posición = 1 pieza.
- Si la búsqueda da **una sola pieza** (cantidad 1), **no es kit** y no sale.

## Cuándo un kit se marca "¿REVISAR? = Sí"

Cuando, después de separar por versión, una misma posición sigue teniendo **2 o más piezas
distintas**. Pasa cuando la diferencia está en notas que no son de versión: generación (`A4` /
`A5`), carrocería (`SEDAN` / `WAGON`), con o sin balero, medidas. La página de VAZLO también
las muestra juntas. El kit se genera igual, pero con la columna **DETALLE A REVISAR** que dice
qué opciones hay, para que Gaby decida si se publica así, se parte o se descarta.

Excepción: en los bujes, CHICO / GRANDE / PUNTA en la misma posición **se complementan**, no
son opciones, así que no se marcan.

## Otros detalles

- **Motor:** las piezas con cilindraje `- -` (casi toda la antigua pestaña SUSPENSION) sirven
  para cualquier motor. Si ninguna pieza del kit exige motor, el kit sale con cilindraje
  **"Todos"**.
- **Años:** los años seguidos en que aplica el mismo kit se juntan en un rango (`2022-2024`).
- **Mismo kit, varios autos:** el mismo juego de piezas es **un solo** código KVZ y se le listan
  todos los autos.
- Las 14 filas con años `TODOS-TODOS` / `---` (universales y herramienta) se descartan.
- Líneas en plural y singular se unifican (`GOMA BARRA…` → `GOMAS BARRA…`, etc.).
  `BUJES DE HORQUILLA` **no** se une con `BUJE DE HORQUILLA`: son productos distintos.

## El Excel `KITS VAZLO.xlsx`

| Pestaña | Contenido |
|---|---|
| **KITS** | Una fila por kit: **KIT** (KVZ-#####), **PRODUCTOS QUE COMPONEN EL KIT** (`1 × 8476H (DER.)`…), NOMBRE DEL KIT, LÍNEA, PIEZAS TOTALES, N.º DE AUTOS, AUTOS A LOS QUE LE QUEDA, ¿REVISAR?, DETALLE A REVISAR. Con filtros. |
| **APLICACIONES** | Una fila por kit × auto: marca, modelo, cilindraje, años, versión. Sirve para buscar "¿qué kits hay para el Versa 2015?" con los filtros de Excel. |
| **COMPONENTES (MÓDULO 1)** | `Paquete -> Tag / Componente -> Tag / Cantidad`: el formato del uploader de kits del portal. Hay que subirlo (en un archivo de una sola hoja) antes de vender kits, o las facturas de VAZLO no cruzan con esas ventas. |
| **RESUMEN** | Kits y kits a revisar por línea. |

Nombre del kit: `PAR <LÍNEA>` si es una pieza × 2, `JUEGO <LÍNEA>` si es una pieza en más
cantidad y `KIT <LÍNEA>` si son piezas distintas.

## Fotos (2026-12-11, pedido de Gaby)

Un `KVZ` no tiene foto propia: sus fotos son **las de sus piezas**.

- El cruce reusa `backend/services/imagenes_vazlo.py::leer_imagenes_vazlo`, la misma regla del
  portal: sólo la carpeta `/VAZLO/`, nombre del archivo = SKU = foto 1 y `SKU (n)` = foto n+1.
  🔴 No se usa la regla `SKU-2`, porque los SKU de VAZLO llevan guion.
- Si una pieza no tiene foto con su nombre, se usa la de su **gemelo** (con o sin `-MX`):
  es la misma pieza. Así se recuperan 29.
- **Galería del kit:** primero la foto principal de cada pieza, en el orden de "PRODUCTOS
  QUE COMPONEN EL KIT"; luego las adicionales por ronda, sin repetir y con un máximo de 10.
- **KITS** suma al final las columnas **FOTOS** (`Todas` / `Algunas` / `Ninguna`) e
  **Imagen1…Imagen10**.
- La pestaña nueva **FOTOS POR PIEZA** lista cada pieza usada en kits, con o sin foto, para
  pedir las que faltan.
- **RESUMEN** suma las columnas "KITS CON TODAS LAS FOTOS" y "KITS SIN FOTO".

Corrida 2026-12-11: **6,199 de 11,910 piezas con foto**. Hoy cada pieza trae **una sola**
foto (el archivo no tiene copias `(n)` en la carpeta VAZLO). Kits: **5,482 con todas las
fotos**, 252 con algunas y 6,329 sin ninguna; faltan sobre todo amortiguadores, soportes de
motor y topes. Las 246 fotos de la carpeta VAZLO que no cruzan son de SKU que no están en
el master. Las fotos miden **800×800**, y el mínimo de 1200 del portal sigue pendiente con
Gaby. Las URLs se copian tal cual, sin validar resolución.

## Resultado (corrida 2026-12-07)

- **12,063 kits**, de los cuales **4,166 están marcados para revisar**.
- 40,051 aplicaciones (kit × auto × rango de años) y 29,701 filas de componentes.
- 9,313 `KIT`, 2,707 `PAR` y 43 `JUEGO`.

## Verificaciones

1. El script comprueba que cada pieza exista en el master para ese auto y cada año del rango; si falla, aborta.
2. Correrlo dos veces da el mismo archivo.
3. Casos de control:
   - CAVALIER 2024 L3 1.3, soporte de motor: 8476H + 8607 (AUT.), igual que la web.
   - VERSA 1.6 2012-2019, amortiguadores: kit STD (645296 + 645295) separado del kit AUT (+ 2 × 645297 traseros).
   - JETTA 2005, rótulas: marcado para revisar (40-057 / 40-382 A4).

## Pendientes

- Gaby: validar la regla y decidir qué hacer con los 4,166 kits marcados.
- Precio y stock del kit: hoy no se pueden calcular porque el master no trae Precio ni
  Existencias. Regla propuesta: precio = suma de las piezas × cantidad; stock = mínimo de
  (stock de la pieza ÷ cantidad).
- ✅ 2026-12-15: **ya se publican desde el portal** (Publicaciones masivas → VAZLO → "Kits
  VAZLO"), con códigos KVZ permanentes y carga automática a `kit_componentes`. Este script
  queda como referencia. Ver `docs/kits-vazlo-portal.md`.
- ✅ 2026-12-15: VAZLO factura la versión -MX (factura FMX0092818: `7872-MX`). Falta verlo en
  un XML.
