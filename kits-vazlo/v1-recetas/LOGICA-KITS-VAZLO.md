# Kits automáticos VAZLO — lógica

> Generado el 2026-12-07. Script: `generar_kits_vazlo.py` (esta carpeta). No toca el portal,
> la BD ni la API de Mercado Libre: es un proceso Excel → Excel.

## Archivos de esta carpeta

| Archivo | Qué es |
|---|---|
| `MASTER VAZLO UNIFICADO.xlsx` | Insumo: las 4 pestañas originales (SOPORTE, SUSPENSION, AMORTIGUADORES, CUBREPOLVO) pegadas en SOPORTE. 146,581 filas, 13,725 SKU. |
| `MASTER VAZLO CON KITS.xlsx` | Salida: el master unificado intacto + 4 pestañas nuevas (`KITS`, `KITS_COMPONENTES`, `KITS_REVISION`, `KITS_RESUMEN`). |
| `KITS COMPONENTES VAZLO.xlsx` | La misma relación kit → componentes en un archivo de **una sola hoja**, listo para el uploader de kits del Módulo 1 (que lee sólo la primera hoja). |
| `KITS VAZLO - REVISION GABY.xlsx` | Versión para que Gaby revise: LEEME, MUESTRA POR TIPO (5 kits por tipo, de autos comunes en México de 2005 en adelante), TODOS LOS KITS (una fila por kit: qué incluye, a qué autos le queda, columnas ¿Correcto? y Comentarios) y DUDAS (POR DECIDIR). Se genera con `preparar_revision_gaby.py`. |
| `generar_kits_vazlo.py` | El generador. Reproducible: correrlo dos veces da el mismo archivo y los mismos códigos KVZ. |

Cómo correrlo (desde la raíz del repo):

```bash
backend/.venv/bin/python -I kits-vazlo/generar_kits_vazlo.py \
  "kits-vazlo/MASTER VAZLO UNIFICADO.xlsx" "kits-vazlo/MASTER VAZLO CON KITS.xlsx"
```

Tarda unos 40 segundos.

## Idea central

Un kit es una **receta**, es decir, qué LINEAs y qué posiciones van juntas, **llenada para
un vehículo**: MARCA + MODELO + CILINDRAJE + año, más una variante (AUT/STD,
GASOLINA/DIESEL, 2WD/4WD). Cada lugar de la receta tiene que resolverse con **un solo SKU**.
Si hay dos opciones que el archivo no permite distinguir, el caso va a `KITS_REVISION`:
**nunca se adivina**. Un kit con una pieza equivocada es peor que no publicarlo.

## Decisiones de Mario (2026-12-07)

1. Kits para **todas** las familias de producto (las que antes eran pestañas separadas).
2. La pestaña `KITS` usa **las mismas columnas que SOPORTE**, para que el flujo VAZLO del portal pueda publicarla.
3. SKU del kit: consecutivo **`KVZ-00001`**. El mismo juego de piezas en varios vehículos es **un solo** KVZ.
4. Ante un gemelo `-MX` se usa **el `-MX`**.

## Recetas

| ID | Familia | Nombre (LINEA del kit) | Piezas |
|---|---|---|---|
| R01 | Soportes | KIT SOPORTES MOTOR | Todos los SOPORTE DE MOTOR del vehículo + SOPORTE DE TORSION (opcional: entra si existe y es único) |
| R02 | Soportes | KIT SOPORTES MOTOR Y CAJA | Todos los SOPORTE DE MOTOR + todos los SOPORTE DE TRANSMISION |
| R03 | Amortiguadores | PAR AMORTIGUADORES DEL | AMORTIGUADORES Y STRUTS `DEL.` / `DEL. DER.` / `DEL. IZQ.` |
| R04 | Amortiguadores | PAR AMORTIGUADORES TRAS | Ídem traseros |
| R05 | Amortiguadores | KIT 4 AMORTIGUADORES | R03 + R04 |
| R06 | Amortiguadores | KIT AMORTIGUADOR BASE Y TOPE | Amortiguador delantero + BASE DE AMORTIGUADOR delantera + TOPES DE REBOTE `DEL.` |
| R07 | Amortiguadores | PAR PISTONES QUINTA PUERTA | AMORTIGUADORES QUINTA PUERTA |
| R08 | Suspensión | KIT SUSPENSION DELANTERA | RÓTULA `DEL. INF.` + TERMINAL DIRECCIÓN `EXT.` + TORNILLO ESTABILIZADOR `DEL.` |
| R09 | Suspensión | KIT SUSPENSION DELANTERA COMPLETA | R08 + HORQUILLA `DEL. INF.` |
| R10 | Suspensión | KIT TERMINALES DIRECCION | TERMINAL DIRECCIÓN `EXT.` + `INT.` |
| R11 | Suspensión | KIT BUJES HORQUILLA | BUJE DE HORQUILLA `DEL. INF.` (chico + grande + punta) |
| R12 | Suspensión | KIT TORNILLOS Y GOMAS ESTABILIZADORA | TORNILLO ESTABILIZADOR `DEL.` + GOMAS BARRA ESTABILIZADORA `DEL.` |
| R13 | Cubrepolvo | KIT CUBREPOLVOS FLECHA DEL | CUBRE POLVO `DEL. EXT.` + `DEL. INT.` |
| R14 | Cubrepolvo | KIT HOMOCINETICA Y CUBREPOLVO | JUNTAS HOMOCINETICAS `RUEDA` + CUBRE POLVO `DEL. EXT.` |

Los nombres son cortos a propósito: el título del portal es `LINEA para MARCA MODELO MOTOR AÑOS`
y tiene que caber en 60 caracteres. Por eso se usa "CAJA" en lugar de "TRANSMISION" y
"PISTONES" para la quinta puerta, como se dice en mostrador.

### Por qué así (criterio de autopartes)

- **Los TOPES de VAZLO (VKS…) ya son un kit**: su nota dice *"venta por kit: incluye 2
  cubrepolvos y 2 topes"*. Van con cantidad 1 y **nunca** se les agrega CUBRE POLVO, o el
  cliente recibiría cubrepolvos de más.
- **La línea CUBRE POLVO son cubrepolvos de flecha (homocinética)**, no de amortiguador: sus
  posiciones son EXT/INT (lado rueda / lado caja) y sus notas hablan de FWD/AWD. Por eso se
  combinan con JUNTAS HOMOCINETICAS y no con amortiguadores.
- **En BUJE DE HORQUILLA, CHICO / GRANDE / PUNTA no son opciones, son complementos**: una
  horquilla lleva los dos o tres. La receta R11 los separa por tamaño y los incluye todos.
- **No hay kit "horquilla + bujes"**: la horquilla suele venir con sus bujes puestos.
- `AMORTIGUADORES Y STRUTS` en posición `DEL. DIRECC.` es un amortiguador de dirección: queda
  fuera de los kits de amortiguadores.
- La rótula `DEL. INF. INT.` (8 filas, otra pieza) queda fuera de R08 y R09.

## Normalización antes de armar

1. **Años**: sólo `AAAA-AAAA`. Las 14 filas `TODOS-TODOS` / `---` (universales y herramientas) se descartan.
2. **SKU**: el número de Excel pasa a texto (`5050`, no `5050.0`).
3. **LINEA en plural o singular** se unifica (`GOMA BARRA…` → `GOMAS BARRA…`, `SOPORTE DIFERENCIAL` → `SOPORTE DE DIFERENCIAL`, `BUJES DE MANGO` → `BUJE DE MANGO`, etc.).
   ⚠️ `BUJES DE HORQUILLA` **no** se une a `BUJE DE HORQUILLA`: tiene SKU propios y parece un juego, no la misma pieza.
4. **Gemelos -MX**: hay 467 pares `X` / `X-MX` (o `XMX`) con las mismas compatibilidades (461 idénticos). Se usa el `-MX`.
5. **Motor comodín**: `- -` o `-` significa que la pieza sirve para cualquier motor del modelo (casi toda la antigua pestaña SUSPENSION). Si **ninguna** pieza del kit exige motor, el kit sale con CILINDRAJE `- -` y aplica a todos los motores. Si alguna lo exige, sale con el motor concreto. Lo que ya cubre la fila `- -` no se repite con motor concreto.
6. **Variantes por la columna H** (tres ejes independientes):
   - AUT / AUTOMATIC → `AUT.`; STD / MANUAL → `STD.`
   - GASOLINA / GAS → `GASOLINA`; DIESEL / TDI → `DIESEL`
   - 2WD / RWD / FWD / 4X2 → `2WD`; 4WD / AWD / 4X4 → `4WD`

   Una pieza sin esos tokens sirve a todas las variantes. Si un vehículo tiene variantes, se
   intenta armar un kit por variante. Si todas dan el mismo kit, no se etiqueta; si dan kits
   distintos, la variante sale en la columna DESCRIPCION.

## Cómo se llena cada lugar de la receta

- **Exactamente 1 SKU** en la posición: ok.
- **Cantidad**: un SKU suma 1 por cada posición que cubre. Si la posición **no tiene lado**
  (`DEL.`, `TRAS.`, `QUINTA PUERTA`, `DEL. EXT.`) en una pieza de rueda, cuenta **2** (izquierda
  y derecha). Los soportes, los topes y la homocinética cuentan 1 por posición.
- **0 SKU** en un lugar obligatorio: la receta no aplica a ese vehículo (no se reporta).
- **Más de 1 SKU** en la misma posición, sin forma de distinguirlos por variante: el caso va a
  `KITS_REVISION` con las opciones y la nota H de cada una.
- **Posiciones mezcladas** (`DEL.` y `DEL. DER.` con piezas distintas para el mismo vehículo): revisión.
- Un kit de **una sola pieza** se descarta (no es kit).
- **Años**: por (kit, marca, modelo, motor, variante) los años consecutivos se juntan en un rango.

## Formato de salida

### `KITS` (mismas columnas A–L que SOPORTE)

| Col | Contenido |
|---|---|
| MARCA, MODELO | Del vehículo |
| CILINDRAJE | Motor original (`L4 1.8`) o `- -` si el kit sirve a todos |
| AÑOS | Rango `AAAA-AAAA` |
| POSICIÓN | `-` (el nombre del kit ya dice delantero o trasero; el portal la omite) |
| LINEA | Nombre del kit (tabla de recetas) |
| PRODUCTO | `KVZ-#####` |
| DESCRIPCION | Variante (`AUT.`, `DIESEL 4WD`…) si aplica |
| Notas Esp | Componentes: `60-086 RÓTULA DEL. INF. DER./DEL. INF. IZQ. x2; 60-153 TERMINAL DIRECCIÓN EXT. DER. x1; …` |
| Link imagen, Precio, Existencias | Vacíos |

### `KITS_COMPONENTES`
`Paquete -> Tag | Componente -> Tag | Cantidad`: es el formato que ya acepta el uploader de kits
del Módulo 1 (`backend/services/parser_kits.py`). **Hay que subirlo** cuando se publiquen los
kits; si no, la factura de VAZLO (que trae las piezas sueltas) no cruza contra la venta-kit y
la venta queda "Pendiente". Para subirlo se usa `KITS COMPONENTES VAZLO.xlsx`, porque el
uploader lee sólo la primera hoja.

### `KITS_REVISION`
Una fila por receta, vehículo, rango de años y pieza conflictiva, con las opciones y su nota H.
Es la lista de trabajo para Gaby: decidir cuál pieza va.

### `KITS_RESUMEN`
Por receta: vehículo-año con las piezas, armados, a revisión, % armado, KVZ distintos y filas.

## Resultado (corrida 2026-12-07)

| Receta | Vehículo-año con piezas | Armados | % | KVZ | Filas KITS |
|---|---|---|---|---|---|
| R01 Soportes motor | 26,080 | 19,042 | 73% | 1,349 | 4,254 |
| R02 Soportes motor y caja | 19,981 | 13,411 | 67% | 1,531 | 3,621 |
| R03 Par amortiguadores del. | 17,800 | 16,883 | 95% | 563 | 3,720 |
| R04 Par amortiguadores tras. | 18,340 | 17,240 | 94% | 538 | 3,621 |
| R05 4 amortiguadores | 14,332 | 12,716 | 89% | 621 | 2,895 |
| R06 Amortiguador + base + tope | 4,135 | 2,795 | 68% | 303 | 709 |
| R07 Pistones quinta puerta | 1,966 | 1,738 | 88% | 121 | 442 |
| R08 Suspensión delantera | 13,439 | 9,620 | 72% | 455 | 984 |
| R09 Suspensión del. completa | 9,675 | 6,394 | 66% | 356 | 674 |
| R10 Terminales dirección | 20,048 | 16,012 | 80% | 530 | 1,460 |
| R11 Bujes horquilla | 14,634 | 12,279 | 84% | 417 | 1,255 |
| R12 Tornillos + gomas estab. | 10,695 | 5,255 | 49% | 303 | 542 |
| R13 Cubrepolvos flecha | 5,262 | 4,086 | 78% | 430 | 1,384 |
| R14 Homocinética + cubrepolvo | 2,734 | 1,540 | 56% | 169 | 493 |
| **Total** | | | | **7,686** | **26,054** |

- `KITS_COMPONENTES`: 19,432 filas. `KITS_REVISION`: 12,426 filas.
- "Vehículo-año" cuenta cada combinación marca-modelo-motor-año: un mismo año con 3 motores cuenta 3.
- Pasando `KITS` por el lector VAZLO del portal (como primera hoja): **0 errores, 7,686 SKU,
  24,471 publicaciones** y 1,557 títulos (6%) que pasan de 60 caracteres y caen en
  "Títulos por corregir", casi siempre por modelos de nombre largo.

## Verificaciones hechas

1. **Compatibilidad**: el script comprueba, para cada fila de KITS y cada año del rango, que cada componente exista en el master para esa marca, modelo y motor (o comodín). Si algo falla, aborta.
2. **Determinismo**: dos corridas dan pestañas idénticas (mismos KVZ).
3. Ningún KVZ de `KITS_COMPONENTES` queda sin filas en `KITS`.
4. **Casos de control**:
   - NISSAN SENTRA (todos los motores) 2007-2012: R08 = `60-086` ×2, `60-153`, `60-154`, `60-652` ×2; R10 añade `60-267` ×2; R11 = `60-329MX` ×2 + `60-330` ×2 (chico + grande).
   - VW JETTA L4 2.0 1999-2005: R02 = `1054H-MX` + `1055-MX`; R05 = `6451922` ×2 + `6451921` ×2.
   - JETTA 2005, suspensión: va a revisión (rótula `40-057` vs `40-382 (A4)`, terminal interior de 330 mm vs 340 mm).
5. El lector del portal (`leer_catalogo_detallado` + `generar_filas_con_reporte`, perfil VAZLO) procesa la pestaña KITS sin errores.

## Pendientes / decisiones abiertas

- **Gaby debe validar**: los nombres de los kits, la regla de cantidades (sobre todo que GOMAS BARRA ESTABILIZADORA `DEL.` sean 2 piezas) y el uso del `-MX`.
- **KITS_REVISION**: 12,426 casos donde ella tiene que decir qué pieza va. Mucha de la ambigüedad viene de notas de generación o carrocería (`A4`, `SEDAN` / `WAGON`, medidas) que no se pueden resolver de forma automática sin inventar.
- **Precio del kit**: hoy vacío porque el master no trae Precio (K). Regla propuesta: suma de (costo del componente × cantidad), y después el `calcular_precio` normal.
- **Stock del kit**: regla propuesta: el mínimo de (stock del componente ÷ cantidad).
- **Fotos**: pendientes, igual que las piezas sueltas.
- **Publicarlos desde el portal**: hoy el portal lee sólo la primera hoja. Opciones: poner `KITS` como primera hoja en un archivo aparte, o agregar al portal la opción "Kits VAZLO" como en AG. Es una decisión por tomar.
- **Módulo 1**: subir `KITS COMPONENTES VAZLO.xlsx` antes de que se vendan los primeros kits.
