# Integración portal → API de AutoAzur (actualización de stock)

> **Estado:** ⬜ EN TRÁMITE — nada de código construido. Documento creado el 2026-12-08.

## Objetivo

Que el portal mande la actualización de stock **directo a la API de AutoAzur**, y que
AutoAzur la refleje en Mercado Libre. Hoy el flujo es manual: `/actualizacion-stock` genera
un Excel que Gaby importa a mano en AutoAzur (ver `docs/actualizacion-stock.md`).

## IPs fijas de salida (Railway) — registradas en AutoAzur

AutoAzur sólo acepta llamadas desde IPs aprobadas por ticket. El backend de Railway
(servicio `reluvsa-dropshipping`, entorno `production`) tiene activado **Static Outbound
IPs** (plan Pro, activado el 2026-12-08). Railway asigna **3 IPs**, y el tráfico puede salir
por cualquiera de ellas, así que **AutoAzur debe aprobar las 3**:

| IP | Tipo en Railway |
|---|---|
| `162.220.234.242` | Shared |
| `152.55.180.241` | Shared |
| `152.55.180.242` | Shared |

- 🔴 Son **compartidas** con otros clientes de Railway: otro cliente de Railway podría salir
  desde la misma IP. Si AutoAzur exige exclusividad, la alternativa es un proxy con IP propia.
- 🔴 **Cambian si el servicio se mueve de región.** Si se cambia la región en Railway, hay que
  volver a registrarlas en AutoAzur.
- Sólo sirven para tráfico de **salida**. Los webhooks de ML siguen entrando por el dominio
  público de siempre.
- Activarlas requiere un **redeploy** para que el tráfico empiece a usarlas.

## Pendientes

1. ⬜ Hacer el redeploy en Railway para que las IPs entren en vigor.
2. ⬜ Ticket a AutoAzur con las 3 IPs, pidiendo además:
   - La documentación de la API (actualizar stock por SKU y por bodega, si hay envío en lote).
   - Las credenciales y cómo se renuevan.
   - Los límites de llamadas.
   - Si tienen un ambiente de pruebas.
3. ⬜ Las credenciales van **sólo** como variables de entorno en Railway, nunca en el repo ni
   en el chat.
4. ⬜ **Decisión de Mario:** esto hace que el portal **cambie el stock en ML a través de
   AutoAzur**, lo cual rompe en la práctica el principio de "sólo lectura" del proyecto.
   No viola técnicamente las 4 reglas de API, que aplican a `api.mercadolibre.com`, y
   `ml_client.py` no se toca. Construirlo con candados: al inicio, que Gaby revise y apruebe
   cada envío, con límites por corrida, un registro de todo lo enviado y un cliente HTTP
   propio separado de `ml_client`.
