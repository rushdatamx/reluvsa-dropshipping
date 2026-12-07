# "Total (MXN)" calculado con la API de facturación de ML

> 2026-12-07. Reemplaza la fuente anterior (`net_received_amount` de `/collections`,
> 2026-08-10). Código: `backend/services/neto_ml.py`. Regresión:
> `backend/scripts/test_total_neto_billing.py` (32/32).

## 1. El problema que reportó Gaby

| Venta (pack) | Portal | Lo que ML muestra |
|---|---|---|
| 2000016376128717 | 326.05 | **270.05** |
| 2000016261885023 | 156.26 | **235.26** |

## 2. Lo que se verificó (sólo GET, producción)

**ML no manda ese número en ningún campo.** Se buscó el valor exacto en:
- `/orders/{id}`, `/packs/{id}`, `/orders/{id}/shipments`, `/orders/{id}/discounts`;
- `/collections/{id}`, `/collections/search`;
- `/shipments/{id}`, `/shipments/{id}/costs`, `/shipments/{id}/payments`;
- la API de facturación.

El Total de ML es una **suma de movimientos**. `net_received_amount` no sirve porque es
inconsistente:
- en la venta 1 **no** restaba el cargo de envío (56.00);
- en la venta 2 **sí** lo restaba (146.60), pero no sumaba los $79 que el comprador pagó
  de envío, que ML devuelve en un pago aparte, ligado al envío y no a la orden.

## 3. La fórmula

```
total_neto = total_amount − reembolsos                              (ingresos por productos)
           − Σ CHARGE   de facturación (CV = venta, CXD = envío, …)
           + Σ BONUS    de facturación (BV, BXD = anulación de cargos)
           − Σ retenciones ISR/IVA   (payment_info[].tax_details: original − refunded,
                                      SÓLO de pagos no rechazados)
           − Σ cupones COBRADOS al vendedor (coupon_fee de /collections de los pagos aprobados;
                                      se consulta si la orden trae order_has_discount)
           + Σ pagos de envío del comprador (/shipments/{id}/payments, aprobados, del seller)
```

Dos ajustes salieron de la simulación de diciembre en producción:
- **Intentos de pago rechazados:** facturación repite las retenciones por cada intento.
  Se cuentan sólo las del pago que entró. Ej. 2000019919486214: 328.08, no 282.38.
- **Cupones del vendedor:** no vienen restados en `total_amount` ni en facturación, pero ML
  los descuenta del pago **cuando se los cobra**. El único dato confiable es el
  **`coupon_fee` de la collection**. Ej. 2000019924594504: `coupon_fee=20`, así que
  688.61 − 20 = 668.61. En los carritos el pago trae `coupon_amount=0` aunque ML sí lo
  cobró (2000019928371780: `coupon_fee=20`).
  🔴 **No usar `/orders/{id}/discounts`:** lista cupones que ML no le cobró al vendedor.
  Ej. 2000019916371306: cupón de $20 listado, pero `coupon_amount=0` y Total = 838.47; con
  `/discounts` la simulación restaba −20 de más en decenas de ventas. Las ofertas de precio
  (`type='discount'`) tampoco se restan, porque ya están en `total_amount` (venta 1 de Gaby:
  26.70).
- La re-consulta diaria pide la orden completa (sólo de las ventas con movimientos de
  facturación), para no perder reembolsos ni cupones.
- Las ventas canceladas y reembolsadas dan **0.00**: ML devolvió el dinero.

| Concepto | Venta 1 | Venta 2 |
|---|---|---|
| Ingresos | 418.30 | 404.10 |
| CV | −54.38 | −64.66 |
| CXD | −56.00 | −146.60 |
| ISR + IVA | −37.87 | −36.58 |
| Envío del comprador | 0 | +79.00 |
| **Total** | **270.05 ✅** | **235.26 ✅** |

Venta sin comisión ni retenciones (2000019697541238): facturación no la devuelve y el Total
es igual a los ingresos (1,209.52). Gaby lo confirmó.

## 4. Endpoints

| Endpoint | Uso | Notas |
|---|---|---|
| `GET /billing/integration/group/ML/order/details?order_ids=a,b,…` | Cargos, bonificaciones, retenciones y `receiver_shipping_cost` | Lotes de 50. **Sólo devuelve órdenes con movimientos.** Su límite interno llega como **400** con `[ML_DETAILS_BY_ORDER][429]` en el mensaje → `ml_client.MLLimiteInterno`, que se reintenta con esperas de 3, 6, 9 y 12 s. Responde con el token de las dos cuentas. |
| `GET /shipments/{id}/payments` | Envío pagado por el comprador | Sólo se pide si facturación reporta `receiver_shipping_cost > 0` en una orden **con CXD**. |
| `GET /collections/{id}` | Valor **provisional** | Sólo si la orden tiene `sale_fee > 0` pero facturación aún no publica nada. |

## 5. Reglas que no se pueden romper

1. **Carrito:** el CXD aparece en **una sola** orden del pack (verificado con 3 carritos
   reales de 2 órdenes). El envío del comprador se suma sólo en la orden que lleva el CXD;
   si no, se contaría N veces.
2. **Si no hay dato, no se escribe.** Si facturación falla, el neto se queda como estaba
   (`COALESCE`), nunca se pone 0.0 y la venta y el envío se guardan igual.
3. **Provisional ≠ final.** `total_neto_fuente='provisional'` marca un valor tomado de
   `/collections` que se vuelve a consultar.
4. **El CXD llega tarde.** ML lo publica horas después de la venta y eso no siempre cambia
   la orden. Por eso `sync_ml._revisar_netos_recientes` vuelve a consultar facturación una
   vez al día para los últimos 10 días: sólo actualiza las ventas con movimientos
   publicados, refresca el heartbeat por lote y nunca tumba la corrida.
5. Ya no se calcula "a mano con la Orders API" (esa regla sigue siendo correcta: la Orders
   API no trae impuestos). Ahora las retenciones vienen de facturación.

## 6. Columnas

- `ventas_ml.total_neto`: el Total.
- `ventas_ml.total_neto_fuente`: `billing` | `provisional` | NULL (legacy).
- `ventas_ml.total_neto_revisado_en`: última vez que se calculó (UTC).

## 7. Recálculo del histórico

Decisión de Mario: **sólo desde el 2026-12-01**.

```bash
# 1) simulación (no escribe)
railway ssh --service reluvsa-dropshipping \
  "cd /app && /opt/venv/bin/python -u scripts/recalcular_total_neto.py --desde 2026-12-01"
# 2) apagar sync automática → --aplicar → volver a encenderla (Trampa 5)
```

El script pide `/orders/{id}` por venta (para reembolsos y comisión) y facturación en lotes
de 50. Al final imprime las dos ventas de Gaby con ✅/❌.

**✅ Aplicado el 2026-12-07 en ambas cuentas** (`--cuenta todas --aplicar`, sync automática
apagada durante la corrida y encendida al terminar): principal 1,279 revisadas / 67
corregidas, secundaria 244 / 1, cero errores. Las dos ventas de Gaby (25 y 30 de noviembre)
quedan fuera del rango y conservan 326.05 y 156.26.
