# Código diario de autorización de envíos → portal RELUVSA (vía correo + n8n)

> **Estado:** ⬜ PENDIENTE — sólo diseño. Nada construido todavía (ni endpoint, ni tabla, ni
> workflow). Documento escrito el 2026-12-08 para retomarlo en una sesión en vivo.
> Pensado para pegarse completo en un chat de Claude y construir ahí el workflow de n8n.

---

## 1. La problemática

Mercado Libre genera **todos los días un código de 8 caracteres** (ej. `XXXXXXXX`, letras y
números) por cada cuenta de vendedor. En el panel de ML está en:

> Preferencias de venta → Información de mis envíos → **"Código para autorizar envíos y
> cuentas vinculadas"** → *"Código para envíos de hoy y para escanear paquetes de Flex"*

Se usa en la operación de **colecta**: el transportista o chofer lo pide para recibir y
entregar paquetes, y para escanear paquetes de Flex. Hoy alguien tiene que entrar al panel de
ML de cada cuenta para consultarlo. **Queremos verlo directamente en el portal.**

RELUVSA tiene **2 cuentas de ML conectadas** al portal (`principal` y `secundaria`), y cada
una tiene su propio código diario.

## 2. Lo que ya se descartó: la API de ML NO lo trae

Verificado el 2026-12-08 con consultas GET (sólo lectura) en **ambas cuentas**:

| Consulta | Resultado |
|---|---|
| `/users/{uid}/shipping_preferences` | 200, sin el código |
| `/users/{uid}/shipping/schedule/cross_docking` | 200, sin el código (trae carrier/vehicle/driver por día) |
| `/shipments/{id}` (x-format-new), `/shipments/{id}/history`, `/orders/{id}/shipments` | 200, sin el código |
| `/shipping/flex/sites/MLM/users/{uid}/subscriptions/v1`, `/users/{uid}/shipping/schedule/self_service` | 404 |
| 8 rutas probables (`authorization_code`, `linked_accounts`, `codes`, …) | 404 |

Se buscaron campos con nombre `code`/`authorization`/`token` y cualquier valor con formato de
8 caracteres hexadecimales: nada. La documentación oficial tampoco lo menciona.
**No repetir esta búsqueda.** El código sólo vive en el front interno de ML.

## 3. La solución: ML lo manda por correo todos los días

ML envía un **correo diario** con el código. La idea es leer ese correo automáticamente y
mandar el código al portal:

```
Correo diario de ML ──► n8n ──► POST al portal ──► BD del portal ──► tarjeta "Código de hoy"
   (1 por cuenta)      (lee y extrae)  (con clave secreta)   (por cuenta+fecha)   (sólo admin)
```

**Por qué con n8n y no con el portal leyendo el buzón:** el portal no necesita la contraseña
del correo; sólo recibe el código ya extraído. Si ML cambia el formato del correo, se ajusta
en n8n sin redesplegar el portal. Plan B sin n8n: el backend revisa el buzón por IMAP cada X
minutos (requiere credenciales del correo en Railway).

## 4. Diseño del workflow de n8n (para construir en vivo)

1. **Trigger:** nodo *Gmail Trigger* (o *Email Trigger (IMAP)*) con filtro por remitente de ML
   y asunto del correo del código. Revisar cada 5–15 minutos.
2. **Identificar la cuenta:** decidir si el correo es de `principal` o `secundaria`. Puede ser
   por el buzón destinatario, el nickname de la cuenta en el cuerpo o el asunto. **Depende del
   correo real** (ver §7).
3. **Extraer el código:** nodo *Code* o *Set* con una expresión regular sobre el cuerpo (texto
   o HTML). Punto de partida: `\b[0-9A-Z]{8}\b` cerca de la frase del código. Ajustar con el
   correo real para no capturar otro token de 8 caracteres (IDs, folios).
4. **Validar:** si no hay exactamente un código válido, se manda alerta (correo o Slack a
   Mario) y **no** se envía nada al portal.
5. **Enviar al portal:** nodo *HTTP Request*:
   ```
   POST https://reluvsa-dropshipping-production.up.railway.app/api/codigos-envio
   Header:  X-Codigo-Envio-Secret: <secreto compartido, guardado como credencial de n8n>
   Body JSON:
   {
     "cuenta_ml": "principal",          // o "secundaria"
     "codigo": "XXXXXXXX",
     "fecha": "2026-12-09",             // fecha a la que aplica el código (hora de México)
     "recibido_en": "2026-12-09T06:02:00-06:00",
     "message_id": "<id del correo>"    // para idempotencia y trazabilidad
   }
   ```
6. **Manejo de errores:** si el portal responde ≠ 200, reintentar 3 veces y después alertar.
   Opcional: marcar el correo como procesado (etiqueta en Gmail).

## 5. Lo que hay que construir en el portal (sesión de Claude Code)

> El workflow depende de esto: el endpoint debe existir antes de activar n8n.

- **Tabla** `codigos_envio_ml (cuenta_ml, fecha, codigo, recibido_en, message_id, creado_en)`
  con PK `(cuenta_ml, fecha)`. Se crea idempotente en `database.py::init_database()`, igual
  que las demás.
- **Endpoint receptor** `POST /api/codigos-envio`:
  - Autenticado con el header `X-Codigo-Envio-Secret` comparado contra la variable de entorno
    `CODIGO_ENVIO_SECRET` (Railway), con `hmac.compare_digest`. Sin JWT, porque lo llama n8n.
  - Valida `cuenta_ml ∈ {principal, secundaria}`, `codigo` con `^[0-9A-Z]{8}$` y la fecha ISO.
  - Upsert por `(cuenta_ml, fecha)`: si n8n reenvía el mismo correo, no se duplica.
  - **Nunca** escribir el código en logs ni en los mensajes de error.
- **Endpoint de lectura** `GET /api/codigos-envio/hoy` con `require_admin`: devuelve el código
  del día por cuenta y la hora en que llegó.
- **UI:** tarjeta "Código de hoy" por cuenta, con botón de copiar y la hora de recepción. Si a
  cierta hora no ha llegado el del día: "⚠️ Aún no llega el código de hoy". **Sólo admin**:
  los proveedores no lo ven.
- **Retención:** conservar sólo unos días (p. ej. 7). Un código vencido no sirve y no hay por
  qué acumularlo.
- **Test** de regresión: secreto incorrecto → 401, código mal formado → 422, upsert
  idempotente, un proveedor no puede leerlo.

**Esto NO toca la API de Mercado Libre.** Es un dato que entra a nuestro propio portal, así
que no choca con las 4 reglas de API (sólo GET a ML). No pasa por `ml_client.py`.

## 6. Seguridad

El código **autoriza entregar paquetes al transportista**, así que se trata como dato sensible:

- Sólo rol `admin` lo ve (Gaby, Michelle). Nunca los proveedores.
- No aparece en logs, ni en los mensajes de error, ni en la ejecución guardada de n8n si se
  puede evitar (configurar n8n para no guardar datos de ejecuciones exitosas, o depurarlas).
- El secreto compartido vive sólo en Railway (variable de entorno) y en las credenciales de
  n8n. Nunca en el repo ni en el chat.
- El endpoint receptor rechaza todo lo que no sea exactamente el formato esperado.

## 7. Pendientes antes de construir (traerlos a la sesión)

1. **Un correo de ejemplo de cada cuenta**, reenviado o en captura completa: remitente,
   asunto y cuerpo. Sin esto no se puede escribir la expresión regular ni distinguir las
   cuentas.
2. **A qué buzón llegan:** ¿Gmail o Google Workspace? ¿Un buzón para ambas cuentas o uno por
   cuenta?
3. **A qué hora llega** el correo (para fijar la hora del aviso "aún no llega").
4. **¿El código aplica al día en que llega el correo** o al siguiente? Confirmarlo comparando
   contra el panel de ML.
5. **Dónde mostrarlo en el portal:** ¿Dashboard, Ventas u otra pantalla?
6. **Dónde corre n8n** (cloud o self-hosted) y si ya tiene credencial de Gmail.

## 8. Orden sugerido para el día de la sesión

1. Revisar el correo de ejemplo y fijar la regla de extracción (§7.1).
2. Construir el lado del portal (§5) en Claude Code, desplegar y crear el secreto en Railway.
3. Construir el workflow en n8n (§4) en el chat de Claude, apuntando al endpoint.
4. Prueba punta a punta con el correo de ese día y comparar contra el panel de ML.
5. Documentar el cierre en `docs/bitacora-sesiones.md` y actualizar el tablero de `CLAUDE.md`.
