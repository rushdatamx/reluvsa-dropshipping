# Devoluciones — guía interna (leer antes de cambiar la sección)

> Punto de entrada para cualquier cambio en Devoluciones. Explica **cómo funciona la
> sección de punta a punta** y **qué no se puede romper**. El detalle va en otros dos
> documentos:
> - `docs/flujo-datos-api-devoluciones.md`: qué llega de ML campo por campo, cifras reales
>   de producción y hallazgos H1–H6.
> - `docs/albaranes-logistica-devoluciones.md`: contrato de estados logísticos y filtros.
>
> Última revisión: 2027-01-02 (**check «Incidencia»**, §5l).
> Antes: 2026-12-31 (**la pestaña principal es «Mediaciones nuestras»**, §5k; **Fecha de vencimiento = plazo de ML para revisar la pieza**, §5c).
> Antes: 2026-12-24 (**botón «Mediación» y mediaciones nuestras**, §5j).
> Antes: 2026-12-22 (**fecha de revisión**: filtro, tarjeta y columnas del Excel, §5i).
> Antes: 2026-12-16 (**conteo del periodo y filtro Revisión**, §5h; subsección «Con fotos», §5g; comentario y estado Completa,
> §5f; mediación reabierta por RELUVSA/NEREUS, §5e). Antes:
> 2026-12-08 (casos "No entregado" sin reclamo, H7; "Sin devolución física" oculta por
> default, §5b; **Fecha de vencimiento**, §5c).

## 1. Qué es

- Es una sección **sólo admin** (`/devoluciones`); Gaby y Michelle tienen el mismo acceso.
- Sirve para dar seguimiento a los paquetes que regresan, en las dos cuentas (principal y
  secundaria). Hay **dos tipos de caso** (columna y filtro **Tipo**):
  - **Reclamo** (`origen='reclamo'`): reclamos de ML que traen devolución.
  - **No entregado** (`origen='envio'`, desde 2026-12-08): la paquetería no entregó (o la
    venta se canceló en tránsito) y ML regresa el paquete **sin abrir reclamo**. Ver §3b.
- Está separada de **Incidencias**, que es manual.
- No escribe nada en ML: todo lo que viene de ML se lee por GET. Lo único que el usuario
  modifica es interno: las marcas **Revisado**, **Mediación** e **Incidencia**, el **comentario** y las **evidencias**
  (subir, anular, restaurar). Con las tres juntas el caso queda **Completo** (§5f).

## 2. Mapa de archivos

| Capa | Archivo | Qué hace |
|---|---|---|
| Entrada | `backend/routers/webhooks.py` | Recibe `post_purchase` (y otros topics) → `ml_notificaciones` |
| Worker | `backend/services/sync_devoluciones.py` | Hilo cada 60 s: reconciliación, refresco logístico, cola → `procesar_reclamo` |
| Cliente ML | `backend/services/ml_client.py` | Único punto de red. GET + `POST /oauth/token`. Reintentos 429/red. 401 de permiso → `MLRecursoNoAutorizado` |
| Lógica pura | `backend/services/logistica_devoluciones.py` | `normalizar_devolucion(raw_return)` → estado logístico + tramos sin direcciones |
| API interna | `backend/routers/devoluciones.py` | `/api/devoluciones` (listar, detalle, revisado, evidencias) |
| Esquema | `backend/database.py` | Tablas `ml_devoluciones`, `ml_postventa_sin_devolucion`, `ml_devolucion_archivos` y sus migraciones idempotentes |
| Arranque | `backend/main.py` | `sync_devoluciones.iniciar_scheduler()` |
| Pantalla | `frontend/src/pages/Devoluciones.jsx` | Lista con tabla y filtros, en dos vistas (prop `vista`): `/devoluciones` = Mediaciones nuestras y `/devoluciones/todas` = lista completa (§5k) |
| Pantalla | `frontend/src/pages/DevolucionesConFotos.jsx` | Subsección «Con fotos» (§5g): miniaturas, filtros, Excel |
| Componentes | `frontend/src/components/devoluciones/` | `DetalleDevolucion.jsx` (panel de detalle y evidencias, compartido), `formato.jsx` (etiquetas y helpers), `PestanasDevoluciones.jsx`, `useArrastreTabla.js` |
| Cliente HTTP | `frontend/src/services/api.js` | `listarDevoluciones`, `detalleDevolucion`, `actualizarDevolucion`, `subirEvidenciaDevolucion`, `descargarEvidenciaDevolucion` |
| No entregados | `backend/services/envios_no_entregados.py` | Escáner de ventas canceladas: `GET /shipments/{id}` (+ una vez `/orders/{id}`) → casos `origen='envio'`; `normalizar_envio_no_entregado` |
| CLI | `backend/scripts/reprocesar_devoluciones.py` | Reprocesa casos guardados (`--cuenta`, `--solo-historial`, `--reaperturas`) |

## 3. Cómo entra la información (resumen)

```
webhook post_purchase ─┐
reconciliar (6 h) ─────┼─► ml_notificaciones (topic post_purchase, procesada=0)
refresco logístico (6 h)┘            │
                     procesar_pendientes (60 s, 30 reclamos/ciclo, backoff ≤1 h en memoria)
                                     │
                     procesar_reclamo: GET claim → [returns] → detail → reason → order → status_history
                                     │
              ml_devoluciones  ó  ml_postventa_sin_devolucion   → aviso procesada=1
```

- **El aviso se marca procesado sólo después de guardar el caso.** Si cualquier GET falla
  con `MLError`, el aviso sigue pendiente y se reintenta.
- Si el reclamo **no tiene devolución** y su tipo no es `return`/`returns` (por ejemplo
  `cancel_sale` o una mediación sin retorno), va a `ml_postventa_sin_devolucion` y no se
  muestra en la sección. Si después aparece una devolución, se mueve a `ml_devoluciones`.
- `cancel_sale` (el vendedor cancela la venta; `resource=shipment`) **nunca pide
  `/returns`**: ML responde 401 a esa consulta (hallazgo H1, corregido el 2026-12-04).

Tabla endpoint → columna: `docs/flujo-datos-api-devoluciones.md` §3.

## 3b. Casos "No entregado" (sin reclamo, H7)

```
ventas_ml estado='Cancelada' ─ENVIO_CUBRE_VENTA─► envios_colecta (uno por paquete)
        │  revisar_envios_no_entregados: cada 30 min; cada envío a lo más cada 6 h
        ▼
GET /shipments/{id} ──► sin date_shipped o delivered ─► caché final (no se vuelve a pedir)
                    ──► not_delivered (o date_returned) y date_not_delivered >= 2026-11-12
                        ─► [1a vez: GET /orders/{id} → motivo (cancel_detail) y productos]
                        ─► ml_devoluciones origen='envio', claim_id='envio-<shipment_id>'
```

- **La señal es el envío**, no el motivo de cancelación. Subestado → estado logístico:
  `returned` → entregado; `returned_to_hub`/`returning_to_sender`/… → en camino;
  `damaged`/`lost`/`stolen`/`destroyed`/`return_failed`/`pending_recovery` → incidencia;
  FULL: `returned_to_warehouse` → entregado y `returning_to_warehouse` → en camino;
  otro → desconocido. Los motivos en inglés se traducen al servir (`traducir_motivo`).
- Destino: `seller_address` en COLECTA y `warehouse` en FULL (FULL no cuenta como
  "Entregado al vendedor").
- Se dejan de consultar al llegar a `entregado` o 45 días después del no-entregado.
- No se crea si ya hay un caso **Reclamo** con el mismo `order_id` en la cuenta.
- Sin reclamo no hay mediación, acción ni plazo: la pantalla dice "No aplica" y el filtro
  Vencimiento los excluye.
- El corte vive en `envios_no_entregados.CORTE`; los descartados en
  `ml_envios_cancelados_consultados`.
- 🔴 **Fallos (auditoría `api-guardian`):** un error de la cuenta (token inválido, sin
  conexión) **corta el lote** al primer envío, igual que 3 errores seguidos. Sin ese corte,
  cada envío repetiría el intento de refresh del token. Un envío que falla queda en la caché
  con `intentos_fallidos` y espera 6 h. Tras 5 fallos, o con un 404 o un permiso negado, se
  abandona (`final=1`). El reloj de 30 min avanza **antes** de escanear.

## 4. Datos guardados (`ml_devoluciones`, PK `cuenta_ml + claim_id`)

| Origen | Columnas |
|---|---|
| Claim (crudo) | `raw_claim` |
| Claim (extraído) | `estado_ml`, `unidades_reclamadas`, `reason_id`, `creado_ml`, `actualizado_ml`, `order_id`, `pack_id`, `mediacion` |
| Devolución (cruda) | `raw_return` |
| Devolución (extraído) | `return_id`, `estado_devolucion` |
| Detail + acciones | `accion_pendiente`, `fecha_limite`, `detalle` |
| Motivo | `motivo` |
| Orden | `productos_json` (SKU, título, unidades, store_id) |
| Historial | `mediacion_iniciada_por` (`reluvsa`/`cliente`/`mercado_libre`/`no_identificado`), `mediacion_fecha_apertura`, `mediacion_historial_consultado_en` |
| Reapertura (`actions-history`, sólo `stage=recontact`) | `mediacion_reabierta_por` (`reluvsa`/`cliente`/`no_identificado`), `mediacion_fecha_reapertura`, `mediacion_motivo_reapertura` (código de ML, p. ej. `SRF2`; no se muestra) |
| Vencimiento | `vencimiento_responsable` (`reluvsa`/`comprador`/`mediador`/`no_identificado`), `raw_detail` (allowlist del `/detail`: `due_date, action_responsible, title, problem`), `retorno_entregado_en` (llegada del retorno al vendedor), `revision_fecha_limite`, `revision_atendida_en` (§5c) |
| Interno | `logistica_consultada_en`, `revisado`, `seguimiento_usuario`, `seguimiento_fecha`, `comentario`, `comentario_usuario`, `comentario_fecha`, `mediacion_marcada`, `mediacion_marcada_usuario`, `mediacion_marcada_fecha` (§5j), `incidencia_marcada`, `incidencia_marcada_usuario`, `incidencia_marcada_fecha` (§5l) |
| Origen | `origen` (`reclamo` por defecto / `envio`), `shipment_id`, `raw_envio` (allowlist del envío, sin direcciones) |

**Internas, sobreviven a la resincronización:** `revisado`, `seguimiento_*`, `comentario*`, `mediacion_marcada*`, `incidencia_marcada*`
y las evidencias (`ml_devolucion_archivos`, archivos en `/data/uploads/devoluciones`; columnas
`anulada_en/por/motivo` para las anuladas).

## 5. Qué se calcula al servir (`routers/devoluciones.py::_caso`)

Nada de esto se guarda; se recalcula en cada request:

- **Venta:** `order_id` contra `ventas_ml.num_venta_origen`, **dentro de la misma cuenta**.
  Se muestra el `pack_id` si existe; si no hay venta → `sin_cruce`.
- **SKU:** de las ventas cruzadas; si no hay cruce, de `productos_json`.
- **Almacén:** `deposito` de la venta. Si falta, `store_id` → `ml_stores` (principal) o
  `ml_deposito_proveedor` (secundaria). Si tampoco, "No informado por ML".
- **Albarán:** el de la venta cruzada.
- **Mediación:** `stage` en `dispute` **o `recontact`** (reapertura), o la acción
  `send_message_to_mediator` como respaldo. Regla única: `logistica_devoluciones.hay_mediacion`
  (la usan el worker y el router).
- **Estado logístico** y tramos: `normalizar_devolucion(raw_return)`; en casos `origen='envio'`,
  `normalizar_envio_no_entregado(raw_envio)` (más `fechas_envio`), y las ventas se buscan por
  `order_id` **y** por `pack_id = pack_id` (el envío es del carrito completo).

## 5a. Tabla de la pantalla (2026-12-08)

- **Almacén, Unidades reclamadas y Motivo NO van en la tabla** (pedido de la usuaria: no
  cabía la información). Sólo se quitaron de la vista de la tabla: siguen en la API, en el
  **panel de detalle** y el filtro **Almacén** sigue funcionando.
- Clic en el título de cada columna = orden ascendente/descendente (en el React).
- La tabla tiene altura propia (`max-h-[75vh]`) con encabezados fijos, y se desplaza
  **arrastrándola con el mouse**. Un arrastre de más de 5 px anula el clic que lo cierra
  (no abre el detalle ni reordena).

## 5b. Sin devolución física (oculta por default, 2026-12-08)

Pedido de la junta: *"hay casos que aparecen como devoluciones pero no son devoluciones"*.
ML crea el trámite de retorno aunque la pieza nunca regrese. `_caso` agrega
`devolucion_fisica` y `sin_devolucion_motivo` con
`logistica_devoluciones.clasificar_devolucion_fisica` (calculado al servir; no hay columna).

| No es devolución física | Señal | Prod 2026-12-08 |
|---|---|---|
| Retorno vencido (el comprador no envió la pieza) | `raw_return.status = expired` | 100 |
| Retorno cancelado (se la quedó, se arregló con el vendedor, reclamo por error, ML resolvió sin retorno…) | estado logístico `cancelado`; el motivo sale de `claim.resolution.reason` | 25 |
| Reclamo **cerrado** sin datos de retorno (los de 2022) | `raw_return` NULL y claim `closed` | 65 |
| ML reembolsó sin pedir la pieza / retorno fallido | estado `desconocido` con status `closed`/`failed` | 2 |
| No entregado perdido, dañado, robado, destruido, regreso fallido | `raw_envio.substatus` | 21 |

Siguen siendo devolución: etiqueta generada (el comprador aún no envía; si vence, cambia
sola de grupo), en camino, entregado, incidencia del retorno de un reclamo, `pending_recovery`
y `delayed` de un no entregado, y **un reclamo abierto sin retorno todavía**.
Simulado contra los 899 casos de prod: 213 ocultos y 0 en camino, entregados o en preparación.

## 5c. Fecha de vencimiento = plazo de ML para NOSOTROS (2026-12-31)

Pedido de Gaby/Michelle: filtrar lo que está **por vencer** (3 días hábiles). El filtro anterior
(24/48/72 h) daba 0 casos: sólo usaba fechas de reclamos abiertos, casi todas del comprador.

- **El plazo de revisión SÍ lo manda ML:** `due_date` de la acción `return_review_ok` /
  `return_review_unified_ok` del vendedor, **con el reclamo ya cerrado** y la pieza entregada en
  su dirección. Equivale a 3 días hábiles desde la llegada, con los feriados de ML (no cuenta 24,
  25 y 31-dic ni 1-ene). ⚠️ El diagnóstico del 2026-12-08 decía que no existía: el caso de muestra
  ya no traía la acción y el código descartaba todo `due_date` de reclamos cerrados.
- `logistica_devoluciones.limite_revision(claim)` la lee; `procesar_reclamo` la guarda en
  `revision_fecha_limite`. **Nunca se calcula una fecha.**
- **ML retira la acción al atenderse o al vencerse.** La fecha se conserva. Es
  **atendida** (`revision_atendida_en`, "Plazo atendido en Mercado Libre") sólo con prueba: la acción
  ya no está y el límite sigue vigente, o `last_updated` avanzó desde lo guardado y es anterior al
  límite. Si no → **Vencido** (un atendido falso escondería el caso). Un límite nuevo reinicia la marca.
- **Vencimiento** (`calcular_vencimiento`) = ese plazo o, en un reclamo abierto, el de respuesta
  **sólo si el turno es del vendedor**. El del comprador o ML va en `plazo_otro` /
  `plazo_otro_responsable` (detalle y Excel; en la tabla sólo "Turno del comprador").
- **Filtro** `vencimiento`: `hoy` (día de Monterrey, aún vigente) · `por_vencer` (todos los
  vigentes, incluye hoy) · `vencido`. Sólo casos **sin revisar**. La pantalla pasa Estado
  logístico a «Todos» al usarlo.
- Un **Revisado** conserva su fecha a la vista, sin alarma: marcarlo en el portal **no** responde en ML.
- **Orden** (`clave_urgencia`): vencidos → por vencer → abiertos en turno ajeno → revisados,
  cerrados sin plazo y No entregado.
- **Frescura:** todo reclamo `opened` se re-encola cada 6 h; también los cerrados que aún traen la
  acción, hasta 7 días después del límite (`SEGUIMIENTO_REVISION`) y al menos una vez pasado el límite.
- **Sin plazo es correcto** si la pieza regresó al depósito de ML (`warehouse`).
- `/detail` se pide a todo reclamo **salvo Claims v1** (responde 401). `retorno_entregado_en`
  (llegada de la pieza, un GET por caso) es informativo.
- Límite conocido: 18 piezas entregadas antes del cambio ya no traían la fecha y no se recupera.
  Los plazos de `recontact` y de "Devolución no entregada" existen, pero no se usan.

## 5d. Borrón y cuenta nueva: corte del 7-dic-2026 (2026-12-08)

Pedido de RELUVSA: sólo se muestran los casos **iniciados desde el 7 de diciembre de 2026**
(medianoche de Monterrey, `INICIO_VISIBLE` en `routers/devoluciones.py`). Reclamo = fecha
de solicitud; No entregado = fecha de no-entrega (ambas en `creado_ml`).

- Se aplica en `listar` **antes que cualquier filtro**: listado, contadores, almacenes y
  Excel usan el mismo universo. El detalle por URL de un caso anterior sigue funcionando.
- **Excepción (2026-12-24):** un caso anterior se muestra si **nuestra mediación** es del
  7-dic o posterior (§5j).
- Los anteriores **NO se borran ni se dejan de sincronizar**: sólo se ocultan. Para volver
  a verlos basta mover la constante.
- Un caso sin `creado_ml` se muestra (ante la duda). En prod no hay ninguno.
- Al aplicarlo (2026-12-08): 24 visibles (13 reclamos abiertos, 2 cerrados, 9 No
  entregado); se ocultaron 875, **entre ellos 49 reclamos todavía abiertos**.
- Las demás suites fijan `INICIO_VISIBLE` en el año 2000 porque sus casos son de oct–nov;
  el corte tiene su propia prueba en `test_devoluciones_vencimiento.py`.

## 5e. Mediación abierta / reabierta por RELUVSA o NEREUS (2026-12-16)

Pedido de Gaby: ver cuándo la mediación la abrimos **nosotros**, no sólo el cliente. Caso
real: reclamo 5630101349 (venta 2000019572218192). Hay **dos mediaciones distintas**:

1. **Apertura** (`open_dispute`, etapa `dispute`) → `mediacion_iniciada_por`, desde
   `status_history` (sin cambios desde 2026-11-12).
2. **Reapertura** (etapa `recontact`): tras cerrarse la mediación, el vendedor revisa la pieza
   devuelta, la reporta (`return_review_fail`, motivo `SRF2`) y escribe al mediador.
   `status_history` sólo registra el cierre (por ML); **quién reabrió sólo lo dice
   `GET /post-purchase/v1/claims/{id}/actions-history`**.

- `actions-history` se pide **sólo si `claim.stage == recontact`** (~2% de los reclamos).
- `_reapertura` (`sync_devoluciones.py`): primera acción de una **parte** (no del mediador) en
  `recontact`; si no hay, el `return_review_fail`. Rol → `players` (`seller`→`reluvsa`,
  `buyer`→`cliente`). Sólo mediador, roles empatados, rol desconocido o fecha inválida →
  `no_identificado`. **No se deduce.**
- 404 o permiso negado → `no_identificado`; otro error se propaga antes del UPDATE (se conserva
  lo previo y el aviso queda pendiente). El upsert de `procesar_reclamo` no toca estas columnas.
- Las columnas de reapertura **sólo se escriben mientras el reclamo está en `recontact`**: si ML
  lo saca de esa etapa, se conserva quién lo reabrió (observación de `api-guardian`).
- **Etiqueta por cuenta:** el valor interno `reluvsa` = el vendedor de la cuenta → **RELUVSA**
  (principal) / **NEREUS** (secundaria), en tabla, detalle y Excel.
- Pantalla: columna **"Reabierta por"** y selector **Mediación** con Abierta por el cliente ·
  Abierta o reabierta por RELUVSA/NEREUS · Abierta por Mercado Libre (`mediacion_por`).
- Histórico: `scripts/reprocesar_devoluciones.py --reaperturas` (síncrono, ~2 GET por reclamo
  en `recontact`; seguro por `railway ssh`).
- Al diagnosticar (2026-12-16): 20 reclamos en `recontact`, ninguno atribuido; sólo 5 casos
  con apertura del vendedor en toda la historia.

## 5f. Comentario y estado Completa (2026-12-16)

Pedido de Mario: saber qué devoluciones quedaron atendidas.

- **COMPLETA = Revisado ✓ + al menos una foto activa + comentario no vacío.**
  `routers/devoluciones.py::estado_completa` → `completa` (bool) y `faltantes`
  (`revisado`/`foto`/`comentario`). Se calcula al servir, **no hay columna**: quitar el check,
  anular la foto o vaciar el comentario la deja incompleta sola. Aplica también a No entregado.
- **Foto** = evidencia `image/jpeg` o `image/png` con `anulada_en IS NULL` (subquery
  `fotos_validas` en la misma consulta de `_caso`). Un PDF se puede subir, pero no cuenta.
- **Comentario:** uno por caso, editable por PATCH (`comentario`, máx. 2,000, se recorta;
  vacío → NULL). Guarda quién y cuándo lo editó por última vez.
- **Nada se borra.** Una evidencia subida por error se **anula** con motivo obligatorio
  (≤300): sigue en la lista, tachada, y se puede descargar; no cuenta como foto ni ocupa cupo.
  Se puede **restaurar** si hay cupo. El cupo de 10 cuenta sólo activas, en el router y en BD
  (triggers `trg_ml_devolucion_max_archivos` y `..._restaurar`, recreados en cada arranque por
  `_migrar_comentario_y_anulacion_devoluciones`; no van en el SCHEMA porque dependen de
  `anulada_en`).
- Pantalla: columna **Completa** (con lo que falta), filtro Completas/Incompletas, contador
  "N completas", checklist + comentario en el detalle, botones Anular/Restaurar. Excel:
  columnas "Comentario" y "Completa".

## 5g. Subsección «Con fotos» (2026-12-16)

Pedido de Mario: ver juntas las devoluciones que ya tienen foto, con # de mediación,
unidades, SKU e incidencia, y con filtros.

- **Entra sola** con al menos una **foto activa** (JPG/PNG no anulada; misma regla que
  «Completa») **subida desde `FOTOS_DESDE`** = 16-dic-2026, medianoche de Monterrey
  (`routers/devoluciones.py`). Al anular su última foto sale; al restaurarla vuelve.
- **Universo propio:** NO aplica el corte de casos del 7-dic (`INICIO_VISIBLE`) ni los
  defaults de la lista principal (En camino / con devolución física). Una pieza fotografiada
  casi siempre ya llegó y la lista principal la escondería. Un caso viejo con foto nueva sí entra.
- **Motivo = `motivo`** del reclamo (se llamaba «Incidencia» hasta el 2027-01-02; se renombró
  para no confundirlo con el check de §5l); en No entregado, el motivo de
  cancelación. **# de mediación = `claim_id`**; en No entregado, el envío (`shipment_id`).
  **Unidades** = `unidades_reclamadas` o, si falta, la suma de `productos[].unidades_vendidas`.
- `GET /api/devoluciones/con-fotos` arma el universo con `_fotos_por_caso` (una consulta) y
  `_caso` (reutilizado) más `fotos`, `num_fotos`, `ultima_foto_en/por`, `unidades`, `titulo`
  y `numero_mediacion`. Orden: la foto más reciente primero. Excel en
  `/con-fotos/export.xlsx` (mismos filtros y orden; RELUVSA/NEREUS). 🔴 Ambas rutas van
  **antes** de `/{cuenta}/{claim_id}` o la del Excel caería en el detalle.
- Pantalla: pestañas «Todas las devoluciones» / «Con fotos» y subelemento «Con fotos» en el
  menú (`/devoluciones/con-fotos`). Miniaturas (hasta 3 + «+N») bajadas como blob porque la
  descarga pide sesión. El panel de detalle es el mismo componente en las dos vistas; subir o
  anular una foto recarga la lista que lo abrió.
- Al implementarlo (2026-12-16) prod tenía 1 foto en todo el sistema, subida ese día.

## 5h. Conteo del periodo y filtro Revisión (2026-12-16)

Pedido de Mario: saber el NÚMERO de casos (en mediación, revisados, con incidencia…) según el
rango de fechas, y que el filtro de revisión incluya "completado".

- **Tarjetas** (`listar` → `resumen`, `_resumen`): Total · En mediación · Revisadas (con
  "N completadas") · Sin revisar · Completadas · Incidencia logística (`estado_logistico =
  incidencia`: perdido, dañado o regreso fallido).
- 🔴 **Universo de las tarjetas = corte del 7-dic + rango de fechas de solicitud + cuenta +
  devolución física.** Ignora a propósito los demás filtros (estado logístico, tipo, almacén,
  mediación, revisión, vencimiento): con el default «En camino» saldrían casi en cero. El
  selector Devolución física sí cuenta (con «Sí», los casos sin devolución física no entran).
- Clic en una tarjeta = limpia los demás filtros de la tabla, pone Estado logístico en
  «Todos» y aplica el filtro de la tarjeta; la tarjeta activa se resalta. Fechas y cuenta se
  movieron junto a las tarjetas (de ellas dependen los números).
- **Filtro único «Revisión»** (`revision`), en orden de avance: `sin_revisar` · `revisado`
  (todos, incluye completados) · `revisado_incompleto` (falta foto o comentario) ·
  `completado` (= Completa, §5f). Sustituye en la pantalla a los selectores Revisado y
  Completa; los parámetros `revisado` y `completa` siguen aceptándose en la API.
- «Con fotos» (§5g) no cambió: conserva sus filtros Revisado y Completa.

## 5i. Fecha de revisión: «exportar lo que revisé hoy» (2026-12-22)

Pedido de Gaby: exportar sólo los casos que revisó **hoy**. La única fecha filtrable era la de
solicitud, que casi nunca coincide con el día de revisión (en prod, 0 de 16 casos recientes).

- **Fecha de revisión = `seguimiento_fecha`**: el momento en que se marcó Revisado en el portal
  (la guarda el PATCH en UTC). Si se desmarca y se vuelve a marcar, cuenta el **último cambio**
  (decisión de Mario). Sin columna nueva.
- El **día se decide en hora de Monterrey** (`_fecha_revision_local`, reusa `_fecha_local`).
- Filtro `revisado_desde` / `revisado_hasta` (inclusivos, se puede usar sólo uno) en `listar`
  y en el Excel. Con rango exige **Revisado ✓**: un caso desmarcado conserva la fecha del
  desmarcado y no entra; un revisado sin fecha tampoco. Se combina con los demás filtros.
- 🔴 La **pantalla** pone Estado logístico en «Todos» al poner una fecha de revisión (lo
  revisado casi siempre ya llegó). El backend no cambia el default `en_camino`.
- **Tarjeta «Revisadas hoy»** (`resumen.revisadas_rango` + `revisadas_rango_desde/hasta`):
  mismo universo de las tarjetas de §5h + rango de revisión; sin rango usa **hoy en Monterrey**
  (`_hoy_monterrey`). Clic = filtra la tabla con ese rango. Las otras 6 tarjetas no se mueven
  con este filtro (regla 17 intacta).
- Pantalla: campos «Revisado desde / hasta», botón **Hoy** y «×» para limpiar. Las demás
  tarjetas limpian el rango de revisión al hacer clic.
- Excel: columnas **«Fecha de revisión»** (hora de Monterrey) y **«Revisado por»** (correo)
  junto a «Revisión»; vacías si el caso no está revisado. Quedaron 26 columnas (28 desde §5j).

## 5j. Botón «Mediación» y mediaciones nuestras (2026-12-24)

Pedido de Gaby: *"le falta el botón de «Mediación», para saber los casos que yo abro y estar al
pendiente de ellos"*. Hubo un botón manual hasta el 16-oct (88f292c). La detección de §5e ya
existía, pero dentro de un selector y tapada por el default «En camino».

- **Mediación nuestra = ML dice que RELUVSA/NEREUS la abrió o reabrió, O el equipo la marcó**
  (`routers/devoluciones.py::mediacion_nuestra`, calculado al servir). Expone
  `mediacion_nuestra`, `mediacion_nuestra_origen` (`ml`/`manual`/`ambas`) y
  `mediacion_nuestra_fecha` (la más reciente de ML; si no hay, la de la marca).
- **Botón «Mediación»** junto a Revisado: marca interna con usuario y fecha. No abre nada en
  ML, no cuenta para «Completa», no cambia «Con mediación» y no aplica a No entregado.
- **Tarjeta «Mediaciones nuestras»** (`resumen.mediacion_nuestra`), con el universo de §5h.
  Clic = Estado logístico «Todos» + filtro. Columna «Mediación nuestra» con fecha, origen y
  último movimiento del reclamo (`actualizado_ml`).
- 🔴 No sirve filtrar por reclamo abierto: los 26 casos nuestros de toda la historia estaban
  `closed` al diagnosticar.
- **Corte:** los anteriores al 7-dic con mediación nuestra desde esa fecha SÍ se muestran
  (decisión de Mario; al implementarlo, 5626173153 y 5623454758). Con «Solicitud desde»
  puesto no salen: ese filtro es por la fecha del reclamo.

## 5k. Pestaña principal: sólo mediaciones nuestras (2026-12-31)

Pedido de Gaby y Michelle: que en Devoluciones aparezcan **solamente las mediaciones creadas por
RELUVSA / NEREUS**. Mario decidió dejar el resto en otra pestaña, "por si acaso".

- `/devoluciones` = **Mediaciones nuestras** (`vista=nuestras`); `/devoluciones/todas` = la lista de
  siempre; «Con fotos» no cambió.
- **Regla = `mediacion_nuestra` (§5j), sin criterio nuevo:** ML dice que la abrió **o reabrió** el
  vendedor, o el equipo la marcó. Las abiertas por el cliente no entran, aunque hayamos escrito al
  mediador. 🔴 No quitar las reaperturas: al implementarlo los 6 casos nuestros eran reaperturas y
  la lista quedaría en 0.
- `vista=nuestras` recorta el **universo**, antes de tarjetas, almacenes y filtros: tabla, tarjetas
  y Excel (`mediaciones_nuestras_<fecha>.xlsx`) cuentan lo mismo. El default de la API es `todas`.
- La pantalla abre esta vista con Estado logístico y Devolución física en «Todos/Todas» (los
  casos nuestros ya están entregados; «En camino» la dejaría vacía) y oculta los filtros
  Mediación y Tipo.
- **Aviso** `otras_por_atender` (`por_vencer`, `vencidos`): casos **fuera** de la vista, sin revisar
  y con devolución física. Enlaza a `/devoluciones/todas?vencimiento=…`. Existe porque la pieza se
  revisa **antes** de reabrir la mediación: sin aviso, el plazo se vencería sin que se vea.
- **ML no filtra por quién abrió** (GET 2026-12-31): `claims/search` ignora `opened_by`, y
  `players.role` devuelve lo mismo con `complainant` y `respondent`. `stage=recontact` sí filtra.
  El dato sale del historial de cada caso.

## 5l. Check «Incidencia» (2027-01-02)

Pedido de Gaby y Michelle: un botón de incidencias por caso, "solamente de check", con la
explicación en los comentarios. Antes había que leer los comentarios uno por uno para saber qué
piezas llegaron con problema (casi todos dicen "Llegó en buenas condiciones").

- Botón **«Incidencia»** junto a Revisado y Mediación, en todas las pestañas. Guarda quién y cuándo,
  se puede desmarcar y **sí aplica a No entregado**.
- La explicación es el **comentario de siempre** (§5f). Sin comentario sólo se avisa
  (`incidencia_sin_comentario`, calculado al servir); no bloquea. Desmarcar no borra el comentario.
- No cambia Completa, Revisado ni Mediación. **No crea registros en el módulo Incidencias**
  (decisión de Mario: ese módulo lo ven los proveedores).
- Tres cosas distintas: **«Con incidencia»** = esta marca · **«Incidencia logística»** =
  `estado_logistico='incidencia'`, lo dice ML · **módulo Incidencias** = registro por proveedor.
  En `resumen`, `incidencia_marcada` es la marca e `incidencia` es la logística.
- Tarjeta «Con incidencia» con el universo de §5h; columna y filtro en la lista y en «Con fotos»;
  columna «Incidencia» (Sí/No) en los dos Excel. Filtrar pone Estado logístico en «Todos».
- Los casos anteriores no se marcaron solos: los marca el equipo.

## 6. API interna (`/api/devoluciones`, `require_admin` en todo el router)

| Método | Ruta | Uso |
|---|---|---|
| GET | `/api/devoluciones` | Lista. Filtros: `cuenta`, `almacen`, `mediacion`, `revisado`, `estado_logistico` (default `en_camino`; también `entregado_al_vendedor`, `todos`, `preparacion`, `entregado`, `incidencia`, `cancelado`, `desconocido`), `fecha_desde`/`fecha_hasta` (de solicitud, inclusivas; en No entregado = fecha de no-entrega), `tipo` (`reclamo`/`no_entregado`), `vencimiento` (`hoy`/`por_vencer`/`vencido`, sólo sin revisar, §5c), `devolucion_fisica` (`si` default / `no` / `todas`, §5b), `mediacion_por` (`cliente`/`mercado_libre` = quién abrió; `vendedor` = mediación nuestra: RELUVSA/NEREUS abrió **o reabrió**, o marcada, §5j), `completa` (`si`/`no`, §5f), `revision` (`sin_revisar`/`revisado`/`revisado_incompleto`/`completado`, §5h), `revisado_desde`/`revisado_hasta` (fecha en que se marcó Revisado, Monterrey, §5i), `vista` (`todas` default / `nuestras`, §5k), `incidencia_marcada` (bool, §5l). Devuelve `otras_por_atender` (sólo con `vista=nuestras`), `total`, `resumen` (tarjetas del periodo, §5h, más `revisadas_rango`, §5i), `completas`, `ocultos_sin_devolucion` (los que pasan los demás filtros pero quedan fuera por `devolucion_fisica=si`), `almacenes`, `sin_revisar`, `sin_mediacion`, `logistica_consultada_en` e `items` |
| GET | `/api/devoluciones/export.xlsx` | Excel con los **mismos filtros y el mismo orden** que el listado (reusa `listar`); 30 columnas (incluye "Incidencia", "Plazo del comprador / ML", "Mediación nuestra", "Fecha mediación nuestra", "Mediación reabierta por", "Fecha de revisión", "Revisado por", "Comentario" y "Completa"), sin datos del comprador; fechas en hora de Monterrey. Es `def` (no `async`) |
| GET | `/api/devoluciones/con-fotos` | Subsección «Con fotos» (§5g). Filtros: `cuenta`, `almacen`, `tipo`, `motivo`, `mediacion`, `mediacion_por`, `revisado`, `completa`, `incidencia_marcada`, `foto_desde`/`foto_hasta` (fecha de la última foto, Monterrey), `q` (reclamo, envío, venta, pack o SKU). Devuelve `total`, `total_fotos`, `sin_revisar`, `completas`, `almacenes`, `motivos` e `items` |
| GET | `/api/devoluciones/con-fotos/export.xlsx` | Excel de la subsección (22 columnas), mismos filtros y orden. `def` |
| GET | `/api/devoluciones/{cuenta}/{claim_id}` | Detalle más la lista de evidencias |
| PATCH | `/api/devoluciones/{cuenta}/{claim_id}` | `{"revisado": bool}`, `{"comentario": str}` `{"mediacion_marcada": bool}` (400 en No entregado, §5j) y/o `{"incidencia_marcada": bool}` (§5l); cualquier otro campo → 422; ninguno → 400 |
| POST | `/api/devoluciones/{cuenta}/{claim_id}/evidencias` | JPG/PNG/PDF validados por firma; máx. 10 MB y 10 **activas** por caso (también hay trigger en BD) |
| PATCH | `/api/devoluciones/{cuenta}/{claim_id}/evidencias/{id}` | `{"anulada": true, "motivo": "…"}` anula (motivo obligatorio) · `{"anulada": false}` restaura (400 si ya hay 10 activas). Devuelve el detalle |
| GET | `/api/devoluciones/{cuenta}/{claim_id}/evidencias/{id}` | Descarga |

⚠️ El listado **carga todos los casos y filtra en Python** (unos 770 hoy). Si un cambio
agrega filtros, aplícalos dentro de `listar` para que listado y contadores usen el mismo
universo. No los filtres sólo en el React.

## 7. Reglas que no se pueden romper

1. **Sólo GET a ML, sin excepciones** (las 4 reglas de Mario, §8.API de `CLAUDE.md`). Toda
   llamada pasa por `ml_client`. Cualquier cambio en `ml_client`/`sync_devoluciones` lo
   tiene que auditar **`api-guardian`** antes del commit.
2. **Un 401 de permiso no refresca el token** (`_es_permiso_negado`). Sólo el 401 de token
   inválido justifica un `POST /oauth/token`. No metas otra rama que refresque.
3. **El aviso se confirma después de persistir.** No marques `procesada=1` antes.
4. **Un `raw_return` previo nunca se borra.** Si ML deja de devolverlo, se reintenta.
5. **Reclamo, devolución y logística son tres estados independientes.** Un reclamo
   cerrado puede tener un retorno en camino.
6. **`warehouse` es el depósito de ML, no prueba de que el proveedor recibió la pieza.**
7. **Cero direcciones ni datos del comprador** en `normalizar_devolucion`, en la API, en
   docs o en el chat.
8. **Las marcas internas sobreviven a la resincronización.** El upsert de
   `procesar_reclamo` no toca `revisado`/`seguimiento_*`.
9. **El cruce con la venta es dentro de la cuenta.** El mismo `order_id` puede existir en
   las dos.
10. **La cola de reclamos ignora `origen='envio'`.** `encolar_refresco_logistico` y
    `reprocesar_existentes` filtran `origen='reclamo'`; sin eso encolarían
    `/claims/envio-…`, que `CLAIM_RE` nunca procesa, y el aviso quedaría atorado.
11. **No entregado: la señal es el envío** y sin `date_shipped` no es devolución.
12. **Sin devolución física se OCULTA, no se borra, y ante la duda se MUESTRA.** Un status
    de retorno o un subestado que no conocemos deja el caso visible; un reclamo abierto sin
    retorno también. Esconder una devolución real es peor que mostrar una que sobra.
    Fijado en `test_devoluciones_sin_retorno.py`.
13. **El vencimiento es sólo el plazo nuestro y siempre la fecha de ML** (§5c): no se calcula,
    no se borra cuando ML retira la acción y el del comprador va aparte. Fijado en
    `test_devoluciones_vencimiento.py`.
14. **La reapertura no se deduce** (§5e): `actions-history` sólo para `stage=recontact`;
    sin acción de una parte identificable → `no_identificado`. El valor interno `reluvsa` se
    muestra RELUVSA o NEREUS según la cuenta. Fijado en `test_devoluciones_reapertura.py`.
15. **Completa se calcula, no se guarda, y nada se borra** (§5f): sólo JPG/PNG activas
    cuentan como foto; una evidencia equivocada se anula con motivo, nunca se elimina. Fijado
    en `test_devoluciones_completa.py`.
16. **«Con fotos» entra sólo por foto activa JPG/PNG subida desde `FOTOS_DESDE`** (§5g), sin
    el corte del 7-dic ni los defaults logísticos de la lista principal, y sin columna guardada.
    Fijado en `test_devoluciones_con_fotos.py`.
17. **Las tarjetas de conteo cuentan el periodo, no la tabla** (§5h): sólo fechas, cuenta,
    devolución física y el corte del 7-dic; ningún otro filtro las mueve. Fijado en
    `test_devoluciones_conteo.py`.
18. **La fecha de revisión es el último cambio de Revisado, en hora de Monterrey, y exige
    Revisado ✓** (§5i). La tarjeta «Revisadas hoy» usa el universo de las tarjetas más ese
    rango; las otras tarjetas no se mueven. Fijado en `test_devoluciones_fecha_revision.py`.
19. **La marca «Mediación» no toca los datos de ML ni al revés** (§5j): se guarda en
    `mediacion_marcada`, nunca en `mediacion` (la sync la reescribe). Desmarcar no quita lo que
    ML detectó. Fijado en `test_devoluciones_mediacion_nuestra.py`.
20. **`vista=nuestras` recorta el universo en el backend y conserva el aviso de plazos** (§5k):
    no filtrar sólo en el React, no quitar las reaperturas ni el aviso. Fijado en
    `test_devoluciones_mediacion_nuestra.py`.
21. **El check «Incidencia» es sólo una marca** (§5l): se guarda en `incidencia_marcada`, no crea
    filas en `incidencias`, no cuenta para Completa y no se mezcla con la incidencia logística de
    ML. Fijado en `test_devoluciones_incidencia.py`.
22. **Cambios de esquema:** migración idempotente en `init_database()`, siguiendo
    `_migrar_columna_logistica_devoluciones` y `_migrar_columnas_mediacion`.

## 8. Pruebas (correr con `backend/.venv/bin/python`)

| Suite | Cubre |
|---|---|
| `scripts/test_devoluciones_e2e.py` | Cola, reintentos, sin devolución, cruce, filtros, marcas, evidencias, permisos, historial, **H1** |
| `scripts/test_envios_no_entregados.py` | No entregados: subestados, privacidad, carrito, caché, corte, deduplicación, cola de reclamos, filtros Tipo/Entregado al vendedor, marcas |
| `scripts/test_devoluciones_sin_retorno.py` | Sin devolución física: clasificador por grupo, "ante la duda se muestra", selector `si`/`no`/`todas`, contador de ocultos, nada se borra |
| `scripts/test_devoluciones_vencimiento.py` | Fecha de vencimiento (§5c): plazo de `return_review_ok` en cerrados, atendida o vencida, límite nuevo, turno del comprador aparte, filtro hoy/por vencer/vencido, refresco y su tope, migración, `/detail`, orden, Excel |
| `scripts/test_devoluciones_reapertura.py` | Mediación reabierta (§5e): caso real 5630101349, `actions-history` sólo en recontact, errores, filtro `mediacion_por`, Excel RELUVSA/NEREUS, migración |
| `scripts/test_devoluciones_completa.py` | Completa (§5f): las 3 condiciones, PDF no cuenta, comentario editable, anular/restaurar, cupo de activas, No entregado, filtro, Excel, migración |
| `scripts/test_devoluciones_con_fotos.py` | «Con fotos» (§5g): entra por foto activa desde el corte, PDF/anulada/anterior no, caso viejo sí, sin defaults logísticos, No entregado, filtros, orden, Excel, lista principal intacta |
| `scripts/test_devoluciones_conteo.py` | Conteo del periodo y filtro Revisión (§5h): las tarjetas ignoran los demás filtros, dependen de fechas/cuenta/devolución física, tarjeta = filtro, los 4 valores de Revisión, compatibilidad con `revisado`/`completa`, Excel |
| `scripts/test_devoluciones_fecha_revision.py` | Fecha de revisión (§5i): día en hora de Monterrey (cruce de medianoche), exige Revisado, desmarcado/sin fecha fuera, último cambio, tarjeta con y sin rango, otras tarjetas intactas, Excel (columnas, filtro, vacías) |
| `scripts/test_devoluciones_mediacion_nuestra.py` | Mediación nuestra (§5j): detección, marca, corte, supervivencia a la sync, tarjeta = filtro, Excel, migración; pestaña `vista=nuestras` y aviso de plazos (§5k) |
| `scripts/test_devoluciones_incidencia.py` | Check «Incidencia» (§5l): marcar/desmarcar, No entregado, aviso sin comentario, no altera nada más, tarjeta = filtro, «Con fotos», Excel, supervivencia a la sync, migración |
| `scripts/test_logistica_devoluciones.py` | Normalización, privacidad, migración, refresco, filtros logísticos |
| `scripts/test_ml_client_solo_lectura.py` | Allowlist, refresh, **401 de permiso sin refresh**, log sin secretos |
| `scripts/test_sync_ml_e2e.py`, `test_sync_automatica.py`, `test_poda_notificaciones.py` | La cola compartida y el cliente |
| Frontend | `cd frontend && npm run build` |

## 9. Diagnóstico en producción (sólo lectura)

- BD: `railway ssh --service reluvsa-dropshipping` + `/opt/venv/bin/python` +
  `sqlite3.connect("file:/data/dropshipping.db?mode=ro", uri=True)`.
- **Avisos atorados:** `ml_notificaciones` con `topic='post_purchase' AND procesada=0`.
- **Errores de la API:** `ml_api_log` filtrado por `path LIKE '%post-purchase%'`. No tiene
  columna de cuenta ni guarda el cuerpo del error.
- **Señal de alarma:** que el conteo diario de `POST /oauth/token` en `ml_api_log` suba a
  decenas o cientos. Lo normal es unos 8 al día.
- **Un GET de diagnóstico a ML requiere autorización de Mario.** Hazlo con
  `ml_client._request("GET", ...)` y el token guardado, **sin la rama de refresh**. Si el
  token está vencido, aborta. Imprime sólo el estado y los valores categóricos.

## 10. Al cambiar la sección

1. Lee este documento y el contrato correspondiente.
2. Actualiza las tres capas: este documento (si cambia cómo funciona), la bitácora y
   `CLAUDE.md` (sólo el tablero y la regla nueva).
3. Corre las pruebas, pasa `api-guardian` si tocaste red o cola, y haz commit a `main` +
   push. Ése es el despliegue normal.
