# Flujo de datos de Devoluciones desde la API de Mercado Libre

> Verificado el 2026-12-04 contra el código de `main` (`3c650e1`) y la BD de producción, en
> modo **sólo lectura** (`?mode=ro`) y **sin llamadas nuevas a ML**. Las cifras son una foto
> de ese día. El contrato funcional (filtros, estados) está en
> `docs/albaranes-logistica-devoluciones.md`; este documento describe **qué llega de ML y cómo**.

> ⭐ **Corrección 2026-12-31:** las acciones del claim **sí** traen `due_date` cuando el reclamo está
> **cerrado** con la pieza por revisar (`return_review_ok` / `return_review_unified_ok`, 69 de 976
> reclamos guardados; `/detail` lo repite: "Devolución para revisar hasta el…"). Se guarda en
> `revision_fecha_limite`. Donde abajo diga que `due_date` viene vacío o que ningún cerrado tiene
> fecha, vale sólo para lo observado antes. Ver `docs/devoluciones.md` §5c.

## 1. Diagrama

```
                    ┌─ Webhook post_purchase (routers/webhooks.py:60) ─────────────┐
 Mercado Libre ─────┤                                                              │
 (2 cuentas)        ├─ Reconciliación cada 6 h  (sync_devoluciones.reconciliar:220) ├─► ml_notificaciones
                    │   GET /post-purchase/v1/claims/search                        │   topic='post_purchase'
                    └─ Refresco logístico c/6 h (encolar_refresco_logistico:274) ──┘   procesada=0
                                                                                           │
                          worker cada 60 s: procesar_pendientes (:189), 30 reclamos/ciclo │
                                                                                           ▼
                          procesar_reclamo (:95)  ── 6 GET por reclamo vía ml_client ──► ml_devoluciones
                                                                                       ml_postventa_sin_devolucion
                                                                                           │
                          GET /api/devoluciones (routers/devoluciones.py) ── normalizar_devolucion ──► Devoluciones.jsx
```

Todos los avisos terminan en la **misma cola**. El aviso se marca `procesada=1` **sólo
después** de guardar el caso. Si falla, se reintenta con espera creciente de 1 min, 2,
4… hasta un máximo de **1 h**. Esa espera vive **en memoria** (`_retry_at`), así que se
reinicia en cada redeploy.

## 2. Las tres entradas

| Entrada | Frecuencia | Qué hace |
|---|---|---|
| **Webhook** `post_purchase` | En tiempo real | ML avisa `resource=/post-purchase/v1/claims/{id}`. Se guarda en `ml_notificaciones` con `raw_body`. Se descarta (`procesada=1`) si el topic no está suscrito o si el `user_id` no es el seller de esa cuenta. |
| **Reconciliación** | Cada 6 h por cuenta (15 min tras un error) | `claims/search` con `players.user_id=<seller>&players.role=respondent`, en 3 búsquedas: `status=opened`; `type=returns&range=last_updated:after:<inicio>,before:<ahora>`; y `status=closed&type=returns`, **una sola vez** (`devoluciones_cerrados_revisados=1`). Encola sólo los reclamos con `last_updated` distinto del guardado. |
| **Refresco logístico** | Cada 6 h | Re-encola los casos con retorno en preparación, en camino o incidencia, aunque ML no haya avisado nada. |

Configuración por cuenta: principal en `ml_config` y secundaria en `ml_config_cuentas`.
Claves: `devoluciones_inicio` (= 2026-10-15 en ambas), `devoluciones_cerrados_revisados`
y `devoluciones_ultima_reconciliacion` (la última fue hoy a las 12:56 UTC en ambas).

## 3. Qué se pide por cada reclamo (`procesar_reclamo`)

Todo es GET por `ml_client`. `get` lanza `MLError` si la respuesta no es 200/206.
`get_opcional` devuelve `None` **sólo ante 404**.

| # | Endpoint | Tipo | Qué se toma → dónde queda |
|---|---|---|---|
| 1 | `/post-purchase/v1/claims/{id}` | `get` | **El claim completo** → `raw_claim`. Extraídos: `status`→`estado_ml`, `claimed_quantity`→`unidades_reclamadas`, `reason_id`, `date_created`→`creado_ml`, `last_updated`→`actualizado_ml`, `order_id`/`resource_id`→`order_id`, `pack_id`, `stage`→`mediacion`, y `players[].available_actions` para la acción pendiente. |
| 2 | `/post-purchase/v2/claims/{id}/returns` | `get_opcional` | **La devolución completa** → `raw_return`. `id`→`return_id`, `status`→`estado_devolucion`. `shipments[]` alimenta el estado logístico. Si viene 404 y ya había un `raw_return` previo, se aborta para no borrarlo. |
| — | *(si no hay devolución y `type` ∉ {return, returns})* | — | Va a `ml_postventa_sin_devolucion` y termina ahí (no se piden los pasos 3–6). |
| 3 | `/post-purchase/v1/claims/{id}/detail` | `get_opcional` | Se **omite sólo en Claims v1** (`type=returns` sin `claim_version` ≥ 2; responde 401). Desde 2026-12-08 los returns v2 sí lo piden. `due_date` → `fecha_limite` (aunque el turno no sea del vendedor), `action_responsible` → `vencimiento_responsable`; allowlist en `raw_detail`; `description` va a `detalle`. |
| 3b | `/shipments/{return_shipment_id}` | `get_opcional` | Una vez por caso, si el retorno fue entregado a `seller_address` y se movió desde 2026-11-12: `status_history.date_delivered` → `retorno_entregado_en`. |
| 4 | `/post-purchase/v1/claims/reasons/{reason_id}` | `get_opcional` | `detail`/`name` → `motivo`. |
| 5 | `/orders/{order_id}` | `get_opcional` | Sólo `order_items[]` → `productos_json` (`seller_sku`/`seller_custom_field`, título, cantidad, `stock.store_id`). **La orden no se guarda cruda.** |
| 6 | `/post-purchase/v1/claims/{id}/status_history` (y `status-history` si da 404) | `get_opcional` | Último evento `stage=dispute, status=opened` → `mediacion_iniciada_por` (`change_by` cruzado contra `players`) y `mediacion_fecha_apertura`. |
| 6b | `/post-purchase/v1/claims/{id}/actions-history` (desde 2026-12-16) | `get_opcional` | **Sólo si `claim.stage == recontact`.** Lista de acciones (`action_name`, `player_role`, `claim_stage`, `action_reason_id`, `date_created`). Primera acción de una parte en `recontact` (o `return_review_fail`) → `mediacion_reabierta_por`, `mediacion_fecha_reapertura`, `mediacion_motivo_reapertura`. Ver `docs/devoluciones.md` §5e. |

**Acción y fecha límite** (`_accion_vendedor`, `:30`): sólo para reclamos `opened`. Toma
la acción obligatoria (o cualquiera) del player `respondent/seller` con el `due_date` más
próximo. Si ese `due_date` falta, usa `detail.due_date`. Si el seller no tiene acciones,
recurre a `detail.action_responsible` + `detail.due_date`.

**Lo que se calcula al servir, no al recibir:** el cruce con `ventas_ml` (por
`order_id = num_venta_origen` dentro de la cuenta), el almacén (venta → `store_id` →
`ml_stores`/`ml_deposito_proveedor`), el albarán y el `estado_logistico`
(`logistica_devoluciones.normalizar_devolucion` sobre `raw_return`).

## 4. El cliente (`services/ml_client.py`)

- `_assert_permitido` (`:128`): sólo GET al host de ML, más `POST /oauth/token`.
- 429: hasta **5** reintentos con espera exponencial y jitter (tope 60 s). Error de red:
  **2** reintentos, sólo en GET.
- **401: `get`/`get_opcional` llaman a `_refrescar` y reintentan una vez** (`:361`, `:378`).
  Como el token que falló es el vigente, el doble chequeo de `_refrescar` **no** lo frena:
  **cada 401 provoca un refresh real del token** (ver hallazgo H1).
- Cada intento queda en `ml_api_log` (`metodo, path, status, ms, error, ts`). **No tiene
  columna de cuenta**: no se puede separar principal de secundaria en el log.

## 5. Forma real de los datos (producción, 2026-12-04)

**Casos:** 771 en total (principal 553, secundaria 218); 85 abiertos (44 principal y
41 secundaria) y 686 cerrados. Los reclamos sin devolución son 451 (principal 424,
secundaria 27).

**Claim (`raw_claim`)**: las 18 llaves están en el 100% de los casos: `id, resource_id,
status, type, stage, parent_id, resource, reason_id, fulfilled, quantity_type,
claimed_quantity, claim_version, players, resolution, site_id, date_created, last_updated,
related_entities`.
- `type`/`claim_version`: `mediations` v2 = 493 · `returns` v2 = 213 · `returns` v1 = 65.
- `stage`: `dispute` 450 · `claim` 304 · `recontact` 17.
- En los 85 abiertos, `players`: comprador `complainant`, `mediator/internal` y
  `respondent/seller`. El seller **no tiene ninguna acción en 36** de los 85.
- `available_actions` trae `action, mandatory, due_date`, pero **en las 101 acciones
  observadas `mandatory=false` y `due_date` viene vacío**.

**Devolución (`raw_return`)**: 706 casos con estas llaves: `id, last_updated, shipments,
refund_at, date_closed, resource_type, date_created, claim_id, status_money, resource_id,
orders, subtype, status, related_entities, intermediate_check`.
- `shipments` es lista en 701 y `null` en 5. **Ningún caso usa el formato legacy
  `shipping`.**
- Sin `raw_return`: 65, que son exactamente los `returns` v1 (Claims 1.0) cerrados; `/v2/.../returns` no
  los tiene.
- `status`: delivered 492 · expired 96 · label_generated 48 · shipped 31 · cancelled 21 ·
  not_delivered 12 · failed 5 · closed 1.
- Envíos por caso: 1 → 677 · 0 → 70 · 2 → 24. Tipo: `return` 700 · `return_from_triage` 25.
  Estado: delivered 518 · cancelled 117 · ready_to_ship 53 · shipped 25 · not_delivered 12.
  Destino: `seller_address` 457 · `warehouse` 268.

**Estado logístico calculado** (es la misma función que usa la API):

| | Entregado | Cancelado | Desconocido | Preparación | En camino | Incidencia |
|---|---|---|---|---|---|---|
| Principal | 323 | 95 | 68 | 37 | 21 | 9 |
| Secundaria | 171 | 22 | 2 | 16 | 4 | 3 |

Los 70 desconocidos son los casos sin envíos (65 de Claims 1.0 y 5 con `shipments=null`).

**Cobertura:** sin `order_id` 0 · sin motivo 0 · productos vacíos 0 · historial sin consultar 0 ·
`logistica_consultada_en` nula 0 · activos con logística de más de 7 h 0 · revisados 51 ·
evidencias subidas 0.

## 6. Tráfico real (`ml_api_log`, últimas 48 h, rutas de devoluciones)

| Endpoint | 200 | Otros |
|---|---|---|
| `claims/{id}` | 1,737 | — |
| `v2/claims/{id}/returns` | 857 | **401 × 1,512** · **429 × 1,315** · 404 × 110 · 500 × 1 |
| `orders/{id}` | 857 | — |
| `claims/{id}/status_history` | 857 | — |
| `claims/{id}/detail` | 645 | 206 × 1 |
| `claims/reasons/{id}` | 857 (11 motivos distintos) | 429 × 1 |
| `claims/search` | 56 | — |
| `POST /oauth/token` | **764** | — |

Latencias promedio: de 40 ms (motivos) a 280 ms (detail).

## 7. Hallazgos (sin corregir; Mario decide)

**H1 — ✅ CORREGIDO 2026-12-04 (ver al final de H1). 12 reclamos atorados que quemaban un refresh de token en cada reintento.**
- Desde el **2026-11-13 17:45 UTC**, 12 reclamos de la cuenta **principal** responden
  **401** en `/v2/claims/{id}/returns`. Tienen 30 avisos `procesada=0`, recibidos entre
  el 13 y el 28 de noviembre.
- Ninguno está guardado: ni en `ml_devoluciones` ni en `ml_postventa_sin_devolucion`.
- Cada intento hace GET (401) → **refresh del token** → GET (401) → `MLError` → espera de
  hasta 1 h → otra vez. De ahí salen 1,512 respuestas 401 y **764 refreshes en 48 h**.
- Los `POST /oauth/token` pasaron de **8 al día** (hasta el 12 de noviembre) a unos **300
  al día** desde el 28 de noviembre. Cada redeploy borra la espera en memoria y provoca una
  ráfaga: hoy a las 14 h UTC hubo 214 respuestas 401.
- **Riesgo:** el refresh token es de un solo uso. Cientos de rotaciones al día multiplican
  la probabilidad de perder una respuesta y dejar la cuenta desconectada, y con ella la
  sync de ventas.
- ✅ **Causa CONFIRMADA (2026-12-04 16:00 UTC, un solo GET autorizado por Mario):**
  `GET /post-purchase/v2/claims/5611880446/returns` → `401 {"error":
  "unauthorized_request_error", "message": "You are not authorized to obtain claim
  5611880446"}`. **No es un token vencido**: ML le niega a esta cuenta el permiso sobre esa
  devolución, y renovar el token no lo arregla nunca. El GET se hizo con
  `ml_client._request` directo y el token guardado, **sin pasar por la rama de refresh**, y
  el log confirma **cero POST** a partir de esa llamada.
- **Patrón (12 GET a `/v1/claims/{id}`, también autorizados):** los 12 son `type=cancel_sale`,
  `claim_version=1.0`, `resource=shipment`, players `sender`/`receiver`, `stage=none` y
  cerrados en segundos. Todos son de MATRIZ (cross_docking) en la principal; 8 de ellos son
  el SKU `96144735-G`. **No son devoluciones**: son ventas que canceló el vendedor. En
  `ventas_ml` 11 siguen como "Pagado" (pendiente de revisar con Gaby).
- **Corrección:** `sync_devoluciones.TIPOS_SIN_DEVOLUCION = {"cancel_sale"}` ya no pide
  `/returns`. `ml_client._es_permiso_negado` lanza `MLRecursoNoAutorizado` **sin
  refrescar** el token; el resto de los 401 conserva el refresh. En `sync_devoluciones`,
  un permiso negado en `/returns` cuenta como devolución ausente, pero un `raw_return`
  previo sigue protegido. Las regresiones están en `test_devoluciones_e2e.py` y
  `test_ml_client_solo_lectura.py`.

**H2 — ✅ CORREGIDO 2026-12-08 (ver `docs/devoluciones.md` §5c). La fecha límite casi nunca llega.**
Causas confirmadas con 11 GET autorizados: (a) `/detail` no se pedía a returns v2
(5624797550 trae 16-dic); (b) el `due_date` se tiraba si el turno era del comprador o del
mediador (5629418473); (c) mediaciones cerradas se quedaban "opened" (5621738121);
(d) el plazo de revisión de la pieza devuelta **no existe en la API** (sólo la entrega del
retorno). Texto original: Sólo **19 de 85** abiertos tienen
`fecha_limite`; ningún cerrado la tiene. Las acciones del claim traen `due_date` vacío,
y de los 51 abiertos de tipo `mediations`, 35 no tienen ni acción ni fecha. Por eso el
filtro **Vencimiento** cubre pocos casos. La fecha que sí llega viene de `/detail`, que
no se guarda crudo, así que hoy no se puede auditar qué trae.

**H3 — 94 casos sin cruce local con `ventas_ml`.** La mayoría son anteriores a la
cobertura de ventas, que empieza el 2025-07-31 en principal y el 2026-07-01 en
secundaria. Pero **24 de secundaria son de 2026**: la secundaria sólo tuvo backfill de
5 días, así que esos casos muestran SKU y almacén sólo desde `productos_json`.

**H4 — 70 casos sin envíos se muestran como "Desconocido".** Son 65 de Claims 1.0
cerrados, sin `/v2/returns`, y 5 con `shipments=null` (4 en `failed` y 1 en `closed`).
Es correcto según el contrato, pero aparecen en el filtro "Desconocido".

**H5 — 429 recurrentes en `/returns`** (1,315 en 48 h, sobre 149 reclamos distintos).
`ml_client` los absorbe con sus reintentos, pero la ráfaga del refresco logístico y de los
reintentos de H1 los alimenta.

**H6 — `ml_api_log` no registra la cuenta ni el cuerpo del error**, lo que limita el
diagnóstico de H1 y H5.

**H7 — ✅ CORREGIDO 2026-12-08. Paquetes no entregados que regresan SIN reclamo.**
- Reporte de RELUVSA en junta: ventas que vuelven porque no se pudieron entregar o se
  cancelaron en tránsito **no aparecían** en Devoluciones.
- **Causa:** ML no abre reclamo; cancela la orden él mismo y regresa el paquete por
  logística. La sección sólo leía `/post-purchase`.
- **Verificado (28 GET autorizados por Mario, 10 ventas de ejemplo + 3 de contraste):**
  - `GET /shipments/{id}`: `status=not_delivered`, `substatus=returned`; `status_history`
    con `date_shipped`, `date_not_delivered` y `date_returned`.
  - `GET /orders/{id}`: `status=cancelled`, tag `not_delivered`, sin `mediations`;
    `cancel_detail={group: shipment, code: shipment_not_delivered, requested_by: meli}`.
  - Contraste: `returned_to_hub` = viene de regreso; `damaged` = incidencia. Una
    cancelación del comprador (`buyer_cancel_express`, con mediación `cancel_purchase`)
    también trae `returned_to_hub` → **la señal es el envío, no el motivo**.
  - Las 10 estaban en `ventas_ml` como `Cancelada`, COLECTA, con envío en
    `envios_colecta` y nada en `ml_devoluciones`. Volumen: 30–40 canceladas COLECTA al mes
    (no todas salieron: sin `date_shipped` no hay devolución física).
- **Corrección:** `services/envios_no_entregados.py` (escáner cada 30 min dentro del hilo
  de Devoluciones; cada envío a lo más cada 6 h). Casos en `ml_devoluciones` con
  `origen='envio'`, `claim_id='envio-<shipment_id>'`; caché de descartados en
  `ml_envios_cancelados_consultados`. Corte: `date_not_delivered >= 2026-11-12` (Monterrey).
  Incluye FULL (destino `warehouse`, no cuenta como "Entregado al vendedor").
  Regresiones en `test_envios_no_entregados.py`.

## 8. Cómo repetir esta verificación

Hay que hacer las consultas `SELECT` en modo `file:/data/dropshipping.db?mode=ro` con
`railway ssh --service reluvsa-dropshipping` y `/opt/venv/bin/python`, importando
`services.logistica_devoluciones.normalizar_devolucion` para el estado logístico. Para
la forma de los JSON, imprimir sólo **nombres de llaves y valores categóricos**, nunca
direcciones ni datos del comprador. No se llama a ML.
