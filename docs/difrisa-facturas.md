# Integración de facturas DIFIRSA

> Documentación técnica del flujo agregado en octubre de 2026. Describe la versión
> vigente del código; los nombres de funciones y rutas permiten localizar cada regla.

## Resumen

DIFIRSA es un proveedor de dropshipping identificado por el RFC `MEMC860920K4A` y el
código de bodega `DIFIRSA`. Su CFDI no permite relacionar cada concepto directamente
con una venta: la referencia del pedido aparece en el PDF y el SKU de la factura no
siempre coincide automáticamente con el SKU de Mercado Libre. Por eso el sistema:

1. Lee los datos fiscales y conceptos del XML.
2. Lee localmente el PDF, extrae el UUID y propone referencias de venta.
3. Busca las ventas correspondientes exclusivamente en la cuenta secundaria.
4. Sugiere el reparto de unidades por concepto cuando los datos lo permiten.
5. Requiere revisión y confirmación administrativa antes de guardar el cruce.

El OCR y la conciliación no hacen llamadas a servicios externos. El cruce no se
confirma en automático, aunque la sugerencia sea inequívoca.

## Particularidades de los archivos DIFIRSA

- El emisor fiscal registrado es `MEMC860920K4A`; el nombre comercial mostrado es
  DIFIRSA.
- El XML CFDI aporta UUID, serie, folio, fecha, emisor, receptor, total y conceptos.
  La carga valida que el RFC emisor coincida con el proveedor del usuario y rechaza
  UUID duplicados.
- El XML no se usa para inferir el número de venta en DIFIRSA. Los conceptos quedan
  pendientes de cruce al registrarse.
- El folio que muestra el portal se forma con `Serie + Folio` del XML, igual que el
  formato genérico de `services/folio_factura.py`.
- El PDF incluye referencias de venta sin el prefijo inicial `20000`. El OCR admite
  la referencia de 11 dígitos que empieza con `18` y también la forma completa de 16
  dígitos. La normalización restaura `20000` para compararla con el `order.id` de ML.
- El código `NoIdentificacion` del concepto se conserva como `codigo_prov`. Se
  contrasta con el SKU de la venta secundaria durante la revisión.

## Flujo de carga

### 1. Autorización y archivos

El proveedor carga XML y PDF desde Facturas (`POST /api/facturas/upload` o
`POST /api/facturas/upload-multiple`). El backend determina si el usuario pertenece
a DIFIRSA consultando `proveedores.codigo_bodega`.

Para PDF DIFIRSA, `services/ocr_difrisa.py::leer_pdf_difrisa` usa extracción de texto
con `pdfplumber` y, cuando la página no tiene texto suficiente, Tesseract local. El
procesamiento está limitado a PDF de hasta 20 MB, cinco páginas y páginas de hasta
1440 puntos por lado; el OCR tiene timeout. Si no se puede leer, la factura puede
registrarse con estado OCR de error o sin referencias y el admin puede corregirlas.

El PDF se asocia con su XML por UUID detectado en el PDF. Si no se pudo leer el UUID,
se intenta por nombre base de archivo; si se carga exactamente un XML y un PDF, se
acepta esa pareja única. Los PDF no emparejados se reportan y descartan.

### 2. Registro fiscal y conceptos

`routers/facturas.py::_registrar_factura` valida el RFC, rechaza duplicados por UUID,
guarda factura y conceptos, y crea un registro `factura_ocr`. Para DIFIRSA omite el
matcher automático general. Así se evita asociar una pieza a una venta equivocada
usando sólo descripción o similitud de códigos.

Las referencias OCR se guardan en `factura_referencias` con fuente `ocr`, el número
original y su confianza cuando Tesseract pudo proporcionarla. El hash SHA-256 del PDF
se guarda en `factura_ocr` para identificar el archivo analizado. El OCR es una
propuesta, no evidencia confirmada.

## Cómo se resuelven las referencias contra ventas

La conciliación DIFIRSA (`GET /api/facturas/{id}/difirsa`) consulta ventas de
`ventas_ml` donde `cuenta_ml='secundaria'`:

1. Busca primero coincidencia exacta de la referencia restaurada contra
   `num_venta_origen` (el `order.id` original de ML).
2. Sólo si no hay ninguna venta con ese `order.id`, usa la referencia como búsqueda
   de `pack_id`. No busca ambos identificadores a la vez.
3. Filtra las ventas por compatibilidad de proveedor: depósito de la venta igual a
   DIFIRSA, o envío de la cuenta secundaria asignado al proveedor DIFIRSA. Para el
   segundo caso admite coincidencia directa de venta o por `pack_id`.
4. Excluye ventas posteriores a la fecha de la factura. Si falta la fecha de venta o
   de factura, esa condición no las excluye.

La columna `ventas_ml.num_venta` es la llave interna que utiliza el portal; la
referencia original de ML queda en `num_venta_origen`. Así se preserva la separación
entre ventas de la cuenta principal y la secundaria, incluso si sus números coinciden.

## Relación entre concepto, SKU y venta

Una referencia del PDF puede recuperar una o varias ventas. Para cada concepto del
XML, la interfaz considera una venta candidata si:

- `codigo_prov` y SKU de ML son iguales, ignorando mayúsculas y espacios; o
- existe una equivalencia guardada en `proveedor_sku_equivalencias`; o
- el código de factura figura como componente del kit vendido.

Las candidatas tienen que cumplir también las reglas de cuenta, depósito/envío y
fecha anteriores. El admin puede asignar manualmente una venta que aparezca entre las
referenciadas. Si el código no coincide directamente ni como componente de kit, debe
declarar una equivalencia al confirmar. La equivalencia se guarda sólo tras esa
confirmación explícita.

### Sugerencias de reparto

`POST /api/facturas/{id}/difirsa/proponer` sugiere asignaciones únicamente cuando el
reparto puede determinarse sin ambigüedad:

- una venta compatible tiene unidades suficientes para cubrir el concepto; o
- varias ventas disponibles suman exactamente la cantidad facturada.

El algoritmo acumula la capacidad ya propuesta para no asignar más unidades de las
disponibles. En casos ambiguos o incompletos deja el concepto sin propuesta para que
el admin lo resuelva.

## Confirmación y representación de las relaciones

En Facturas, la sección **Revisión DIFIRSA** permite corregir referencias, generar
sugerencias, elegir ventas y repartir las unidades de cada concepto. La confirmación
se realiza con `POST /api/facturas/{id}/difirsa/confirmar` y valida que:

- cada asignación apunte a un concepto y una venta que proviene de las referencias
  guardadas;
- el concepto quede asignado por completo;
- no se excedan las unidades disponibles de la venta;
- la venta no esté ya confirmada contra otra factura;
- cada asignación tenga SKU directo, equivalencia existente/nueva o compatibilidad
  como componente de kit.

Las asignaciones se guardan en `factura_asignaciones` con estado `confirmada`, cantidad,
usuario y fecha de confirmación. Para DIFIRSA no se llena `factura_conceptos.num_venta_match`:
un concepto puede cubrir varias ventas y una venta puede cubrir varios conceptos. La
vista SQL `factura_concepto_ventas` unifica relaciones legacy y asignaciones confirmadas;
las pantallas de ventas/facturas la usan para mostrar los cruces y cantidades.

## Preparación operativa de la cuenta secundaria

Antes de conciliar facturas DIFIRSA:

1. La cuenta secundaria de ML debe estar conectada y sus ventas sincronizadas.
2. En Mercado Libre → cuentas, asignar el depósito DIFIRSA al proveedor DIFIRSA.
3. Sincronizar la cuenta para que las ventas y envíos tengan los datos de proveedor.
4. Cargar XML y PDF de la factura.
5. Revisar referencias OCR o corregirlas manualmente, revisar SKU y unidades, y
   confirmar los cruces.

La búsqueda por `num_venta_origen` funciona aunque el depósito de la venta no esté
informado, pero la venta sólo se ofrece si el envío secundario está asignado a DIFIRSA.
Asignar el depósito mejora además la identificación del proveedor en las ventas.

## Alta del proveedor en el sistema

`database.py::SEED_PROVEEDORES` registra DIFIRSA con RFC `MEMC860920K4A` y código de
bodega `DIFIRSA`. `init_database()` incorpora ese proveedor idempotentemente también
en bases existentes. `services/parser_colecta.py::LUGAR_A_BODEGA` mapea la etiqueta
de depósito `DIFIRSA` al mismo código, para que los envíos puedan quedar asociados
al proveedor.

El usuario portal del proveedor se aprovisiona con el mecanismo existente
`PROVEEDOR_BOOTSTRAP` de Railway; no se agrega un mecanismo de autenticación especial
para DIFIRSA. La línea identifica el código de bodega y una contraseña; el bootstrap
busca el proveedor sembrado y crea un usuario de rol proveedor de forma idempotente.
Las credenciales se mantienen como configuración de Railway y no se guardan en este
documento ni en el repositorio.

## Tablas implicadas

| Tabla / vista | Uso en DIFIRSA |
|---|---|
| `proveedores` | RFC `MEMC860920K4A`, código de bodega `DIFIRSA` |
| `facturas` | Encabezado fiscal, UUID y rutas de archivos |
| `factura_conceptos` | Códigos, cantidades e importes del XML; el match legacy queda vacío |
| `factura_ocr` | Texto leído, estado, UUID detectado, hash del PDF y motor |
| `factura_referencias` | Referencias OCR o corregidas, normalizadas al `order.id` original |
| `ventas_ml` | Venta secundaria, número original, SKU, unidades y depósito |
| `envios_colecta` | Relación de la venta/paquete con el proveedor DIFIRSA |
| `proveedor_sku_equivalencias` | Equivalencias confirmadas entre código DIFIRSA y SKU de ML |
| `factura_asignaciones` | Reparto confirmado de unidades por concepto y venta |
| `factura_concepto_ventas` | Vista unificada de relaciones para consumo de la aplicación |

## Código y validación

- OCR y normalización de referencias: `backend/services/ocr_difrisa.py`.
- Parser CFDI compartido: `backend/services/parser_cfdi.py`.
- Carga, conciliación, sugerencias y confirmación: `backend/routers/facturas.py`.
- Esquema, restricciones de exclusividad y vista de relaciones: `backend/database.py`.
- Interfaz de revisión: `frontend/src/pages/Facturas.jsx`.
- Prueba de conciliación: `backend/scripts/test_difrisa_conciliacion.py`.

Ejecutar la prueba aislada con:

```bash
backend/.venv/bin/python backend/scripts/test_difrisa_conciliacion.py
```

