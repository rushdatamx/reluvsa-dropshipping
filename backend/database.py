"""
Conexión SQLite + schema para portal dropshipping RELUVSA.
"""
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

DATABASE_PATH = os.getenv(
    "DATABASE_PATH",
    str(Path(__file__).parent.parent / "data" / "dropshipping.db"),
)

# Directorio raíz de archivos subidos (PDF/XML de facturas, etc.). DEBE vivir en
# almacenamiento persistente: en Railway solo el volumen (donde está la BD) sobrevive
# a un redeploy; si los uploads se guardan en el filesystem de la app se pierden en
# cada deploy. Por eso, por defecto, lo colgamos JUNTO a la BD (misma carpeta padre →
# mismo volumen). Se puede forzar otra ruta con la env var UPLOADS_DIR.
UPLOADS_DIR = Path(
    os.getenv("UPLOADS_DIR", str(Path(DATABASE_PATH).parent / "uploads"))
)


def get_connection():
    Path(DATABASE_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DATABASE_PATH, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_db():
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


SCHEMA = """
CREATE TABLE IF NOT EXISTS proveedores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre TEXT NOT NULL,
    rfc TEXT UNIQUE NOT NULL,
    codigo_bodega TEXT UNIQUE NOT NULL,
    contacto_email TEXT,
    contacto_nombre TEXT,
    activo INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS usuarios (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    rol TEXT NOT NULL CHECK(rol IN ('admin', 'proveedor')),
    proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE CASCADE,
    activo INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS ventas_ml (
    num_venta TEXT PRIMARY KEY,
    sku TEXT,
    deposito TEXT,
    fecha_venta TIMESTAMP,
    -- Fecha original de creación de la orden en ML. Es sólo de auditoría:
    -- la fecha efectiva visible y usada por el negocio sigue siendo fecha_venta
    -- (= date_closed, con date_created como fallback mientras no cierre).
    fecha_creacion_ml TIMESTAMP,
    estado TEXT,
    titulo TEXT,
    unidades INTEGER,
    total REAL,
    comprador TEXT,
    comprador_estado TEXT,
    forma_entrega TEXT,
    -- albaran: # de albarán que aporta Gaby en un Excel aparte (uploader propio),
    -- cruzado por num_venta. NO viene en el reporte de Ventas ML ni de colecta.
    albaran TEXT,
    fecha_albaran TEXT,
    -- pack_id: el número que Mercado Libre le muestra a Gaby EN SU PROPIO PORTAL
    -- (el "# de venta" que ella ve y con el que trabaja a diario). NO es el mismo
    -- que num_venta (= order.id, nuestra llave primaria y la de la API).
    -- Ejemplo real: order.id 2000017689165588 ↔ pack_id 2000014293955049.
    -- Sólo lo traen las ventas de carrito (~la mitad); en el resto ML muestra el
    -- propio order.id, por eso la UI cae a num_venta cuando esto es NULL.
    pack_id TEXT,
    -- total_neto: el "Total (MXN)" que Gaby ve en el portal de ML = lo que RELUVSA
    -- recibe realmente, ya descontados cargos por venta, envíos e impuestos.
    -- ML NO lo manda en ningún campo: se calcula en services/neto_ml.py con los
    -- MOVIMIENTOS de la API de facturación (cargos, bonificaciones, retenciones)
    -- + el pago de envío del comprador (2026-12-07). 🔴 Ya NO es
    -- `net_received_amount` de /collections: es inconsistente con el cargo de envío
    -- (326.05 vs 270.05 real). `total` (= total_amount) se conserva al lado.
    total_neto REAL,
    -- 'billing' = calculado con facturación · 'provisional' = facturación aún no
    -- publicaba la comisión y se tomó /collections; se vuelve a consultar.
    total_neto_fuente TEXT,
    total_neto_revisado_en TEXT,
    fecha_subida TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    factura_adjunta_ml TEXT,
    devolucion_unidades INTEGER DEFAULT 0,
    reclamo_abierto INTEGER DEFAULT 0,
    reclamo_cerrado INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS envios_colecta (
    num_envio TEXT PRIMARY KEY,
    -- num_venta NO es FK a ventas_ml a propósito: los reportes de colecta y de
    -- ventas ML llegan en cortes de fecha distintos, así que un envío puede
    -- existir antes de que su venta esté cargada (~88% de los casos en datos
    -- reales). El cruce se resuelve por JOIN cuando ambas filas existan.
    num_venta TEXT,
    -- num_venta_ml: el # de venta del reporte de Ventas ML, resuelto al parsear.
    -- ML asigna a veces 2 folios distintos a la misma venta (uno en el reporte de
    -- ventas, otro en el de colecta), así que num_venta NO cruza de forma fiable.
    -- Regla de Gaby: cruzar por fecha + título. Resolvemos ese cruce una sola vez
    -- aquí y guardamos el num_venta canónico de ML para que los JOIN sean por
    -- igualdad de columna indexada (rápidos), no fuzzy en cada query.
    num_venta_ml TEXT,
    -- Confianza del cruce envío->venta: 1.0 = num_venta directo, <1 = fecha+título
    -- fuzzy, NULL = sin cruce. Sirve para que Gaby revise los cruces dudosos.
    match_cruce_confianza REAL,
    fecha_venta TIMESTAMP,
    titulo TEXT,
    tiempo_max_envio TEXT,
    tiempo_real_envio TEXT,
    lugar_indicado TEXT,
    lugar_real TEXT,
    lugar_override TEXT,
    proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE SET NULL,
    -- logistic_type: cómo despachó ML el envío, tal cual lo manda la API
    -- (GET /orders/{id}/shipments). Distingue FULL de COLECTA, que es la
    -- diferencia de negocio clave: en 'fulfillment' (FULL) la mercancía ya está
    -- en la bodega de ML, NO la surte el proveedor, y por eso ML manda
    -- origin=null → esos envíos NUNCA tendrán bodega y es correcto que así sea.
    -- Solo 'cross_docking' (COLECTA) es dropshipping real y debe traer bodega.
    logistic_type TEXT,
    cumplio_sla INTEGER,
    excluido_analisis INTEGER DEFAULT 0,
    fecha_subida TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS facturas (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE CASCADE,
    uuid_cfdi TEXT UNIQUE,
    serie TEXT,
    folio TEXT,
    rfc_emisor TEXT,
    rfc_receptor TEXT,
    fecha_factura TIMESTAMP,
    total REAL,
    moneda TEXT,
    pdf_path TEXT,
    xml_path TEXT,
    fecha_subida TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    subido_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS factura_conceptos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    factura_id INTEGER REFERENCES facturas(id) ON DELETE CASCADE,
    codigo_prov TEXT,
    num_venta_proveedor TEXT,
    cruce_numero_estado TEXT,
    conflicto_factura TEXT,
    descripcion TEXT,
    cantidad REAL,
    precio_unitario REAL,
    importe REAL,
    num_venta_match TEXT REFERENCES ventas_ml(num_venta) ON DELETE SET NULL,
    match_method TEXT,
    match_confidence REAL
);

CREATE TABLE IF NOT EXISTS factura_referencias (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    factura_id INTEGER NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    orden INTEGER NOT NULL,
    valor_original TEXT NOT NULL,
    num_venta_origen TEXT,
    fuente TEXT NOT NULL DEFAULT 'ocr',
    confianza REAL,
    UNIQUE(factura_id, orden)
);

CREATE TABLE IF NOT EXISTS factura_ocr (
    factura_id INTEGER PRIMARY KEY REFERENCES facturas(id) ON DELETE CASCADE,
    texto TEXT,
    estado TEXT NOT NULL,
    uuid_detectado TEXT,
    pdf_sha256 TEXT,
    motor TEXT NOT NULL DEFAULT 'tesseract',
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS factura_asignaciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    factura_id INTEGER NOT NULL REFERENCES facturas(id) ON DELETE CASCADE,
    concepto_id INTEGER NOT NULL REFERENCES factura_conceptos(id) ON DELETE CASCADE,
    num_venta_match TEXT NOT NULL REFERENCES ventas_ml(num_venta) ON DELETE CASCADE,
    cantidad REAL NOT NULL CHECK(cantidad > 0),
    estado TEXT NOT NULL DEFAULT 'propuesta' CHECK(estado IN ('propuesta','confirmada')),
    confirmado_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    confirmado_en TIMESTAMP,
    UNIQUE(concepto_id, num_venta_match)
);

CREATE TABLE IF NOT EXISTS proveedor_sku_equivalencias (
    proveedor_id INTEGER NOT NULL REFERENCES proveedores(id) ON DELETE CASCADE,
    codigo_prov TEXT NOT NULL,
    sku_ml TEXT NOT NULL,
    creado_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(proveedor_id, codigo_prov, sku_ml)
);

CREATE VIEW IF NOT EXISTS factura_concepto_ventas AS
    SELECT fc.factura_id, fc.id AS concepto_id, fc.num_venta_match,
           fc.cantidad AS cantidad_asignada, 'legacy' AS origen
      FROM factura_conceptos fc
     WHERE fc.num_venta_match IS NOT NULL
       AND NOT EXISTS (SELECT 1 FROM factura_asignaciones fa
                        WHERE fa.concepto_id=fc.id AND fa.estado='confirmada')
    UNION ALL
    SELECT fa.factura_id, fa.concepto_id, fa.num_venta_match,
           fa.cantidad AS cantidad_asignada, 'difirsa' AS origen
      FROM factura_asignaciones fa
     WHERE fa.estado='confirmada';

CREATE TABLE IF NOT EXISTS incidencias (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    num_venta TEXT REFERENCES ventas_ml(num_venta) ON DELETE CASCADE,
    proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE SET NULL,
    tipo TEXT NOT NULL CHECK(tipo IN ('devolucion', 'producto_equivocado', 'no_entregado', 'factura_tardia', 'factura_incorrecta', 'otro')),
    descripcion TEXT,
    estado TEXT DEFAULT 'abierta' CHECK(estado IN ('abierta', 'en_revision', 'resuelta')),
    creada_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    resolved_at TIMESTAMP
);

CREATE TABLE IF NOT EXISTS catalogos_proveedor (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE CASCADE,
    nombre_archivo TEXT,
    fecha_subida TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    subido_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS catalogo_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    catalogo_id INTEGER REFERENCES catalogos_proveedor(id) ON DELETE CASCADE,
    sku_proveedor TEXT NOT NULL,
    descripcion TEXT,
    codigo_barras TEXT,
    precio_mayoreo REAL,
    precio_publico REAL,
    extra_json TEXT
);

CREATE TABLE IF NOT EXISTS publicaciones_ml (
    id_ml TEXT PRIMARY KEY,
    titulo TEXT,
    sku_seller TEXT,
    att_seller_sku TEXT,
    marca TEXT,
    proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE SET NULL,
    status TEXT,
    precio REAL,
    cantidad INTEGER,
    stock_matriz INTEGER,
    fecha_subida TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS plantillas_ml (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE CASCADE,
    nombre TEXT NOT NULL,
    campos_fijos_json TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS kits_vazlo_codigos (
    -- 🔴 Códigos KVZ PERMANENTES de los kits VAZLO (docs/kits-vazlo-portal.md).
    -- firma = LÍNEA|sku×cant,... (las piezas del kit). Una firma conserva su código para
    -- siempre y un código nunca se reutiliza: si se renumerara, un KVZ ya publicado en ML
    -- y cargado en kit_componentes pasaría a ser OTRO juego de piezas sin que nadie lo note.
    firma      TEXT PRIMARY KEY,
    codigo     TEXT NOT NULL UNIQUE,
    linea      TEXT,
    creado_en  TEXT
);

CREATE TABLE IF NOT EXISTS kit_componentes (
    -- Tabla puente kit -> componentes. El SKU del kit (ej. 'KIT0337') es un código
    -- sintético de RELUVSA que NO existe en ninguna factura: el proveedor factura los
    -- componentes reales del kit. Gaby sube un Excel (Paquete/Componente/Cantidad) y
    -- el matcher cruza los conceptos de la factura contra estos componentes.
    -- kit_sku se guarda normalizado (UPPER+TRIM). Sin FK a ventas_ml: el kit puede no
    -- haberse vendido aún. Carga incremental (upsert por la PK).
    kit_sku            TEXT NOT NULL,
    componente_codigo  TEXT NOT NULL,
    cantidad           INTEGER NOT NULL DEFAULT 1,
    proveedor_id       INTEGER REFERENCES proveedores(id) ON DELETE CASCADE,
    PRIMARY KEY (kit_sku, componente_codigo, proveedor_id)
);

-- Cada archivo ERP es una foto auditable: sus entradas no se reemplazan cuando
-- llega una carga posterior. El cruce con CFDI se calcula al consultar.
CREATE TABLE IF NOT EXISTS cargas_erp (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    nombre_archivo TEXT NOT NULL,
    archivo_path TEXT,
    fecha_referencia_desde TEXT NOT NULL,
    fecha_referencia_hasta TEXT NOT NULL,
    total_entradas INTEGER NOT NULL DEFAULT 0,
    resumen_json TEXT,
    subido_por INTEGER REFERENCES usuarios(id) ON DELETE SET NULL,
    fecha_subida TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS entradas_erp (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    carga_id INTEGER NOT NULL REFERENCES cargas_erp(id) ON DELETE CASCADE,
    numero_fila INTEGER NOT NULL,
    fila_original_json TEXT NOT NULL,
    proveedor_original TEXT,
    proveedor_codigo TEXT,
    referencia_original TEXT,
    referencia_normalizada TEXT,
    fecha_referencia TEXT,
    fecha_captura TEXT,
    motivo_revision TEXT
);

CREATE TABLE IF NOT EXISTS ml_notificaciones (
    -- Buzón de webhooks de Mercado Libre (topics orders_v2 / shipments / ...).
    -- ML exige responder 200 en <=500 ms o desactiva los tópicos, así que el endpoint
    -- solo INSERTA aquí y contesta; el procesamiento (GET al resource + upsert en
    -- ventas_ml/envios_colecta) lo hará el job de sync leyendo procesada=0.
    -- ML reintenta hasta 8 veces la misma notificación → _id puede repetirse; se
    -- guardan todas (el procesamiento es idempotente por upsert).
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    notif_id     TEXT,              -- _id de la notificación de ML
    topic        TEXT,              -- orders_v2, shipments, stock-location...
    resource     TEXT,              -- ej. /orders/123456789
    user_id      TEXT,              -- seller al que pertenece el evento
    attempts     INTEGER,
    sent         TEXT,              -- timestamp de envío según ML
    raw_body     TEXT,              -- payload completo tal cual llegó
    recibido_en  TEXT NOT NULL,     -- ISO 8601 local de recepción
    procesada    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ml_tokens (
    -- Conexión OAuth de la cuenta ML de RELUVSA: UNA sola fila (id=1).
    -- El refresh token de ML es de UN SOLO USO (rotado en cada refresh): access y
    -- refresh nuevos se escriben JUNTOS en una sola sentencia (upsert ON CONFLICT)
    -- dentro de una transacción, ANTES de usar el access nuevo. Si se pierde el
    -- refresh hay que re-autorizar con el titular de la cuenta.
    -- Estos valores NUNCA se loguean ni se devuelven por ningún endpoint.
    id             INTEGER PRIMARY KEY CHECK (id = 1),
    access_token   TEXT NOT NULL,
    refresh_token  TEXT NOT NULL,
    token_type     TEXT DEFAULT 'Bearer',
    scope          TEXT,
    ml_user_id     TEXT,
    expira_en      TEXT NOT NULL,     -- ISO UTC = ahora + expires_in REAL de la respuesta
    obtenido_en    TEXT NOT NULL,     -- primera autorización
    actualizado_en TEXT NOT NULL      -- último refresh
);

CREATE TABLE IF NOT EXISTS ml_config (
    -- Clave-valor de la integración ML: seller_id, nickname, tags_json
    -- (warehouse_management/multiwarehouse), ultima_sync (ISO del inicio de la
    -- última sync incremental COMPLETADA — no se avanza si la run falla).
    clave          TEXT PRIMARY KEY,
    valor          TEXT,
    actualizado_en TEXT
);

CREATE TABLE IF NOT EXISTS ml_stores (
    -- Catálogo de depósitos del seller (GET /users/{uid}/stores/search?tags=stock_location).
    -- description = lo que el Excel mostraba en la columna "Depósito" (MATRIZ/KIM/...).
    -- codigo_bodega = description pasada por LUGAR_A_BODEGA (NULL = MATRIZ/desconocido,
    -- correcto: no es proveedor dropshipping).
    store_id        TEXT PRIMARY KEY,
    description     TEXT,
    network_node_id TEXT,
    codigo_bodega   TEXT,
    raw_json        TEXT,
    actualizado_en  TEXT
);

CREATE TABLE IF NOT EXISTS ml_oauth_state (
    -- Anti-CSRF del flujo OAuth: un state por "iniciar", TTL corto, un solo uso.
    -- Vive en BD (no en memoria) porque Railway puede redeployar entre que el admin
    -- genera la URL y el titular completa la autorización.
    state     TEXT PRIMARY KEY,
    creado_en TEXT NOT NULL,
    expira_en TEXT NOT NULL,
    usado_en  TEXT
);

CREATE TABLE IF NOT EXISTS ml_sync_runs (
    -- Una fila por corrida de sincronización. estado='en_curso' con heartbeat viejo
    -- (actualizado_en > 10 min atrás) = corrida muerta (deploy/crash a la mitad):
    -- se marca 'abortado' y se permite una nueva. cursor_fecha = checkpoint del
    -- backfill (avanza al cerrar cada ventana de fechas; re-procesar es inocuo
    -- porque todo es upsert).
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    tipo            TEXT NOT NULL CHECK(tipo IN ('backfill','incremental')),
    estado          TEXT NOT NULL DEFAULT 'en_curso'
                    CHECK(estado IN ('en_curso','completado','error','abortado')),
    ventana_desde   TEXT,
    ventana_hasta   TEXT,
    cursor_fecha    TEXT,
    ordenes_vistas  INTEGER DEFAULT 0,
    ventas_upsert   INTEGER DEFAULT 0,
    envios_upsert   INTEGER DEFAULT 0,
    errores         INTEGER DEFAULT 0,
    detalle         TEXT,
    iniciado_en     TEXT NOT NULL,
    actualizado_en  TEXT NOT NULL,
    terminado_en    TEXT
);

CREATE TABLE IF NOT EXISTS ml_api_log (
    -- Auditoría liviana de CADA llamada que sale hacia la API de ML.
    -- path SIN secretos (query filtrada); JAMÁS headers ni tokens. Evidencia de que
    -- de esta app solo salen GET (+ POST /oauth/token) y diagnóstico de 429.
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    metodo TEXT NOT NULL,
    path   TEXT NOT NULL,
    status INTEGER,
    ms     INTEGER,
    error  TEXT,
    ts     TEXT NOT NULL
);

-- Catálogo explícito de cuentas ML. Las credenciales nunca se guardan aquí: viven
-- exclusivamente en variables de entorno y los tokens en ml_tokens_cuentas.
CREATE TABLE IF NOT EXISTS ml_cuentas (
    clave TEXT PRIMARY KEY CHECK(clave IN ('principal', 'secundaria')),
    etiqueta TEXT NOT NULL,
    nickname TEXT,
    seller_id TEXT,
    activo INTEGER NOT NULL DEFAULT 1,
    sync_activo INTEGER NOT NULL DEFAULT 1,
    sync_intervalo_minutos INTEGER NOT NULL DEFAULT 30,
    creado_en TEXT NOT NULL,
    actualizado_en TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ml_tokens_cuentas (
    cuenta_ml TEXT PRIMARY KEY REFERENCES ml_cuentas(clave),
    access_token TEXT NOT NULL,
    refresh_token TEXT NOT NULL,
    token_type TEXT DEFAULT 'Bearer',
    scope TEXT,
    ml_user_id TEXT,
    expira_en TEXT NOT NULL,
    obtenido_en TEXT NOT NULL,
    actualizado_en TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ml_config_cuentas (
    cuenta_ml TEXT NOT NULL REFERENCES ml_cuentas(clave),
    clave TEXT NOT NULL,
    valor TEXT,
    actualizado_en TEXT NOT NULL,
    PRIMARY KEY (cuenta_ml, clave)
);

CREATE TABLE IF NOT EXISTS ml_deposito_proveedor (
    cuenta_ml TEXT NOT NULL REFERENCES ml_cuentas(clave),
    store_id TEXT NOT NULL,
    description TEXT,
    network_node_id TEXT,
    proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE SET NULL,
    actualizado_en TEXT NOT NULL,
    PRIMARY KEY (cuenta_ml, store_id)
);

CREATE TABLE IF NOT EXISTS ml_devoluciones (
    cuenta_ml TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    order_id TEXT,
    pack_id TEXT,
    return_id TEXT,
    estado_ml TEXT,
    estado_devolucion TEXT,
    accion_pendiente TEXT,
    fecha_limite TEXT,
    unidades_reclamadas INTEGER,
    motivo TEXT,
    reason_id TEXT,
    detalle TEXT,
    creado_ml TEXT,
    actualizado_ml TEXT,
    raw_claim TEXT,
    raw_return TEXT,
    logistica_consultada_en TEXT,
    productos_json TEXT,
    mediacion INTEGER NOT NULL DEFAULT 0,
    mediacion_iniciada_por TEXT,
    mediacion_fecha_apertura TEXT,
    mediacion_historial_consultado_en TEXT,
    mediacion_reabierta_por TEXT,
    mediacion_fecha_reapertura TEXT,
    mediacion_motivo_reapertura TEXT,
    revisado INTEGER NOT NULL DEFAULT 0,
    seguimiento_usuario TEXT,
    seguimiento_fecha TEXT,
    comentario TEXT,
    comentario_usuario TEXT,
    comentario_fecha TEXT,
    PRIMARY KEY (cuenta_ml, claim_id)
);
CREATE INDEX IF NOT EXISTS idx_ml_devoluciones_plazo ON ml_devoluciones(fecha_limite);
CREATE TABLE IF NOT EXISTS ml_postventa_sin_devolucion (
    cuenta_ml TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    estado_ml TEXT,
    actualizado_ml TEXT,
    comprobado_en TEXT NOT NULL,
    PRIMARY KEY (cuenta_ml, claim_id)
);
-- Caché de envíos de ventas canceladas ya consultados que NO son devolución física
-- (p. ej. cancelados antes de despacharse). Evita volver a consultarlos en cada
-- ciclo del escáner de services/envios_no_entregados.py. final=1 = no se revisa más.
CREATE TABLE IF NOT EXISTS ml_envios_cancelados_consultados (
    cuenta_ml TEXT NOT NULL,
    shipment_id TEXT NOT NULL,
    status TEXT,
    substatus TEXT,
    final INTEGER NOT NULL DEFAULT 0,
    intentos_fallidos INTEGER NOT NULL DEFAULT 0,
    consultado_en TEXT NOT NULL,
    PRIMARY KEY (cuenta_ml, shipment_id)
);
CREATE TABLE IF NOT EXISTS ml_devolucion_archivos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cuenta_ml TEXT NOT NULL,
    claim_id TEXT NOT NULL,
    nombre_original TEXT NOT NULL,
    nombre_servidor TEXT NOT NULL UNIQUE,
    tipo TEXT NOT NULL,
    tamano INTEGER NOT NULL,
    usuario TEXT NOT NULL,
    creado_en TEXT NOT NULL,
    -- Anulada (2026-12-16): una evidencia subida por error NO se borra; se anula.
    -- Sigue visible y descargable, pero no cuenta como foto ni ocupa cupo.
    anulada_en TEXT,
    anulada_por TEXT,
    anulada_motivo TEXT,
    FOREIGN KEY (cuenta_ml, claim_id) REFERENCES ml_devoluciones(cuenta_ml, claim_id)
);
-- Los triggers del cupo de 10 evidencias ACTIVAS los crea
-- _migrar_comentario_y_anulacion_devoluciones (dependen de anulada_en, que en una BD
-- vieja no existe cuando corre este executescript).

-- Módulo 2: historial de las plantillas generadas en Publicaciones masivas.
-- El .xlsx vive en UPLOADS_DIR/publicaciones (volumen). Retención: 30 días
-- (services/historial_publicaciones.py::purgar_vencidos, perezosa).
-- usuario_id SIN FK a propósito: el historial es accesorio y no debe fallar por
-- un usuario borrado; usuario_email es la copia que se muestra.
CREATE TABLE IF NOT EXISTS reportes_publicaciones (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    creado_en TEXT NOT NULL,
    usuario_id INTEGER,
    usuario_email TEXT,
    codigo_bodega TEXT NOT NULL,
    tipo_ag TEXT,
    nombre_archivo TEXT NOT NULL,
    archivo TEXT NOT NULL UNIQUE,
    bytes INTEGER,
    publicaciones INTEGER,
    titulos_por_corregir INTEGER,
    catalogo_nombre TEXT,
    filtros_json TEXT,
    config_json TEXT,
    descargas INTEGER NOT NULL DEFAULT 0,
    ultima_descarga_en TEXT,
    marketplace TEXT DEFAULT 'ml'
);
CREATE INDEX IF NOT EXISTS idx_reportes_pub_creado ON reportes_publicaciones(creado_en);

CREATE INDEX IF NOT EXISTS idx_ml_deposito_proveedor_node
    ON ml_deposito_proveedor(cuenta_ml, network_node_id);

CREATE INDEX IF NOT EXISTS idx_mlstores_node ON ml_stores(network_node_id);
CREATE INDEX IF NOT EXISTS idx_mlruns_estado ON ml_sync_runs(estado);
CREATE INDEX IF NOT EXISTS idx_mlapilog_ts ON ml_api_log(ts);
CREATE INDEX IF NOT EXISTS idx_mlnotif_procesada ON ml_notificaciones(procesada);
CREATE INDEX IF NOT EXISTS idx_mlnotif_topic ON ml_notificaciones(topic);
CREATE INDEX IF NOT EXISTS idx_kitcomp_componente ON kit_componentes(componente_codigo);
CREATE INDEX IF NOT EXISTS idx_ventas_sku ON ventas_ml(sku);
CREATE INDEX IF NOT EXISTS idx_ventas_fecha ON ventas_ml(fecha_venta);
CREATE INDEX IF NOT EXISTS idx_envios_venta ON envios_colecta(num_venta);
-- idx_envios_venta_ml NO va aquí: en una BD existente la columna num_venta_ml aún
-- no existe cuando corre este SCHEMA (CREATE TABLE IF NOT EXISTS no la agrega), y el
-- índice reventaría todo el executescript antes de la migración. Lo crea
-- _migrar_columnas_cruce() después del ALTER TABLE ADD COLUMN.
CREATE INDEX IF NOT EXISTS idx_envios_proveedor ON envios_colecta(proveedor_id);
CREATE INDEX IF NOT EXISTS idx_facturas_proveedor ON facturas(proveedor_id);
CREATE INDEX IF NOT EXISTS idx_conceptos_factura ON factura_conceptos(factura_id);
CREATE INDEX IF NOT EXISTS idx_conceptos_venta ON factura_conceptos(num_venta_match);
CREATE INDEX IF NOT EXISTS idx_factura_refs_factura ON factura_referencias(factura_id, orden);
CREATE INDEX IF NOT EXISTS idx_factura_asig_venta ON factura_asignaciones(num_venta_match, estado);
CREATE INDEX IF NOT EXISTS idx_factura_asig_factura ON factura_asignaciones(factura_id, estado);
CREATE INDEX IF NOT EXISTS idx_incidencias_proveedor ON incidencias(proveedor_id);
CREATE INDEX IF NOT EXISTS idx_publicaciones_sku ON publicaciones_ml(att_seller_sku);
CREATE INDEX IF NOT EXISTS idx_entradas_erp_carga ON entradas_erp(carga_id);
CREATE INDEX IF NOT EXISTS idx_entradas_erp_cruce ON entradas_erp(carga_id, proveedor_codigo, referencia_normalizada);
CREATE INDEX IF NOT EXISTS idx_cargas_erp_fecha ON cargas_erp(fecha_subida);
"""


SEED_PROVEEDORES = [
    ("QUALITY HOSES", "QHO180116NW0", "CAUPLAS", None, None),
    ("KIMS AUTO CORPORATION", "KAC1601193F6", "KIM", None, None),
    ("ARGENPARTS", "ARG041025AU2", "AG", None, None),
    ("VAZLO COMERCIAL", "VIM990605M8A", "VAZLO", None, None),
    # KeepOnGreen factura a través de SUMINISTRO TRANSAMERICANO DE REFACCIONES
    # (RFC confirmado con su CFDI real el 2026-06-09; antes estaba "PENDIENTE").
    ("KEEPONGREEN", "STR910211DT2", "KG", None, None),
    ("DIFIRSA", "MEMC860920K4A", "DIFIRSA", None, None),
]


def _migrar_alcance_kits(cursor):
    columnas = {r[1] for r in cursor.execute("PRAGMA table_info(kit_componentes)")}
    if "proveedor_id" not in columnas:
        cursor.execute("ALTER TABLE kit_componentes RENAME TO kit_componentes_legacy")
        cursor.execute("""CREATE TABLE kit_componentes (
            kit_sku TEXT NOT NULL, componente_codigo TEXT NOT NULL,
            cantidad INTEGER NOT NULL DEFAULT 1,
            proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE CASCADE,
            PRIMARY KEY (kit_sku, componente_codigo, proveedor_id))""")
        cursor.execute("""INSERT INTO kit_componentes (kit_sku, componente_codigo, cantidad)
            SELECT kit_sku, componente_codigo, cantidad FROM kit_componentes_legacy""")
        cursor.execute("DROP TABLE kit_componentes_legacy")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_kitcomp_componente ON kit_componentes(componente_codigo)")
    cursor.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_kitcomp_global_unique ON kit_componentes(kit_sku, componente_codigo) WHERE proveedor_id IS NULL")


def init_database():
    """Crea tablas y siembra los 6 proveedores conocidos."""
    with get_db() as conn:
        cursor = conn.cursor()
        cursor.executescript(SCHEMA)

        _migrar_alcance_kits(cursor)

        _migrar_asignaciones_factura(cursor)

        _migrar_envios_sin_fk(cursor)
        _migrar_columnas_cruce(cursor)
        _migrar_rfc_keepongreen(cursor)
        _migrar_proveedor_desde_lugar_indicado(cursor)
        _migrar_columna_deposito(cursor)
        _migrar_columna_albaran(cursor)
        _migrar_columnas_mediacion(cursor)
        _migrar_comentario_y_anulacion_devoluciones(cursor)
        _migrar_marca_mediacion_devoluciones(cursor)
        _migrar_marca_incidencia_devoluciones(cursor)
        _migrar_columna_logistica_devoluciones(cursor)
        _migrar_columnas_envio_no_entregado(cursor)
        _migrar_columnas_vencimiento_devoluciones(cursor)
        _migrar_columna_pack_id(cursor)
        _migrar_columna_total_neto(cursor)
        _migrar_columnas_fuente_neto(cursor)
        _migrar_columna_fecha_creacion_ml(cursor)
        _migrar_columna_logistic_type(cursor)
        _migrar_columna_num_venta_pdf(cursor)
        _migrar_columnas_num_venta_cauplas(cursor)
        _migrar_ocupacion_unica_factura(cursor)
        _migrar_envio_pack_id(cursor)
        _migrar_cargas_erp(cursor)
        _migrar_multi_cuenta(cursor)
        _migrar_marketplace_reportes(cursor)
        if "fecha_albaran" not in {r[1] for r in cursor.execute("PRAGMA table_info(ventas_ml)")}:
            cursor.execute("ALTER TABLE ventas_ml ADD COLUMN fecha_albaran TEXT")

        cursor.execute("SELECT COUNT(*) as c FROM proveedores")
        if cursor.fetchone()["c"] == 0:
            cursor.executemany(
                "INSERT INTO proveedores (nombre, rfc, codigo_bodega, contacto_email, contacto_nombre) VALUES (?, ?, ?, ?, ?)",
                SEED_PROVEEDORES,
            )
        else:
            # El seed completo sólo aplica a bases vacías; esta alta idempotente
            # incorpora DIFIRSA también en volúmenes ya existentes.
            existente = cursor.execute(
                "SELECT id FROM proveedores WHERE rfc=? OR codigo_bodega=?",
                ("MEMC860920K4A", "DIFIRSA"),
            ).fetchone()
            if not existente:
                cursor.execute(
                    "INSERT INTO proveedores (nombre, rfc, codigo_bodega) VALUES (?, ?, ?)",
                    ("DIFIRSA", "MEMC860920K4A", "DIFIRSA"),
                )

        _bootstrap_admin(cursor)
        _bootstrap_proveedores(cursor)


def _migrar_asignaciones_factura(cursor):
    """Una venta puede ser cubierta por varios conceptos de una misma factura,
    pero nunca por conceptos de facturas distintas. La guarda incluye cruces legacy.
    """
    cursor.executescript("""
      CREATE TRIGGER IF NOT EXISTS trg_factura_asignacion_unica_insert
      BEFORE INSERT ON factura_asignaciones
      WHEN NEW.estado='confirmada' AND (
        EXISTS (SELECT 1 FROM factura_asignaciones a
                 WHERE a.num_venta_match=NEW.num_venta_match
                   AND a.estado='confirmada' AND a.factura_id!=NEW.factura_id)
        OR EXISTS (SELECT 1 FROM factura_conceptos fc
                    WHERE fc.num_venta_match=NEW.num_venta_match
                      AND fc.factura_id!=NEW.factura_id)
      )
      BEGIN SELECT RAISE(ABORT, 'venta ocupada por otra factura'); END;
      CREATE TRIGGER IF NOT EXISTS trg_factura_asignacion_unica_update
      BEFORE UPDATE OF estado, num_venta_match, factura_id ON factura_asignaciones
      WHEN NEW.estado='confirmada' AND (
        EXISTS (SELECT 1 FROM factura_asignaciones a
                 WHERE a.num_venta_match=NEW.num_venta_match AND a.estado='confirmada'
                   AND a.factura_id!=NEW.factura_id AND a.id!=NEW.id)
        OR EXISTS (SELECT 1 FROM factura_conceptos fc
                    WHERE fc.num_venta_match=NEW.num_venta_match
                      AND fc.factura_id!=NEW.factura_id)
      )
      BEGIN SELECT RAISE(ABORT, 'venta ocupada por otra factura'); END;
    """)


def _migrar_multi_cuenta(cursor):
    """Prepara multi-cuenta sin alterar las llaves legacy usadas por facturas.

    Principal conserva sus claves actuales. Para una cuenta adicional la llave
    interna se namespacéa (``secundaria::123``) y el valor original queda en
    ``num_venta_origen``/``num_envio_origen``; así ningún ID repetido puede
    sobrescribir relaciones históricas mientras se mantiene el folio visible.
    """
    ahora = __import__('datetime').datetime.utcnow().isoformat(timespec="seconds")
    cursor.executemany(
        """INSERT INTO ml_cuentas (clave, etiqueta, creado_en, actualizado_en)
           VALUES (?, ?, ?, ?) ON CONFLICT(clave) DO NOTHING""",
        [("principal", "Principal", ahora, ahora), ("secundaria", "Secundaria", ahora, ahora)],
    )
    # La cuenta secundaria ahora hereda el comportamiento automático de la
    # principal. Se migra una sola vez para no reactivar la opción si un admin
    # la pausa posteriormente desde el portal.
    if not cursor.execute(
        "SELECT 1 FROM ml_config WHERE clave='migracion_sync_auto_cuentas_v1'"
    ).fetchone():
        cursor.execute("UPDATE ml_cuentas SET sync_activo=1 WHERE activo=1")
        cursor.execute(
            "INSERT INTO ml_config (clave, valor, actualizado_en) VALUES (?, ?, ?)",
            ("migracion_sync_auto_cuentas_v1", "1", ahora),
        )
    for tabla, origen, indice in (
        ("ventas_ml", "num_venta_origen", "idx_ventas_cuenta_origen"),
        ("envios_colecta", "num_envio_origen", "idx_envios_cuenta_origen"),
    ):
        cols = {c["name"] for c in cursor.execute(f"PRAGMA table_info({tabla})").fetchall()}
        if "cuenta_ml" not in cols:
            cursor.execute(f"ALTER TABLE {tabla} ADD COLUMN cuenta_ml TEXT NOT NULL DEFAULT 'principal'")
        if origen not in cols:
            cursor.execute(f"ALTER TABLE {tabla} ADD COLUMN {origen} TEXT")
            llave = "num_venta" if tabla == "ventas_ml" else "num_envio"
            cursor.execute(f"UPDATE {tabla} SET {origen} = {llave} WHERE {origen} IS NULL")
        cursor.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {indice} ON {tabla}(cuenta_ml, {origen})")
    # Índices de los JOIN multi-cuenta. Sin ellos, el nuevo guard
    # ``e.cuenta_ml = v.cuenta_ml`` obliga a SQLite a recorrer todos los envíos
    # por cada venta durante la carga del portal.
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_envios_cuenta_venta_ml ON envios_colecta(cuenta_ml, num_venta_ml)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_envios_cuenta_pack ON envios_colecta(cuenta_ml, pack_id)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ventas_cuenta_pack ON ventas_ml(cuenta_ml, pack_id)")
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(ml_sync_runs)").fetchall()}
    if "cuenta_ml" not in cols:
        cursor.execute("ALTER TABLE ml_sync_runs ADD COLUMN cuenta_ml TEXT NOT NULL DEFAULT 'principal'")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mlruns_cuenta_estado ON ml_sync_runs(cuenta_ml, estado)")
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(ml_notificaciones)").fetchall()}
    if "cuenta_ml" not in cols:
        cursor.execute("ALTER TABLE ml_notificaciones ADD COLUMN cuenta_ml TEXT NOT NULL DEFAULT 'principal'")
        cursor.execute("CREATE INDEX IF NOT EXISTS idx_mlnotif_cuenta_procesada ON ml_notificaciones(cuenta_ml, procesada)")



# Dominio interno para usuarios proveedor que entran con username (no email real).
# El login normaliza "cauplas" -> "cauplas@reluvsa.local" antes de buscar.
PROVEEDOR_LOGIN_DOMAIN = "reluvsa.local"


def username_a_email(identificador: str) -> str:
    """Normaliza un identificador de login: si no trae '@', le agrega el dominio
    interno de proveedores. Así un proveedor entra con 'cauplas' (su código en
    minúsculas) en lugar de un correo real."""
    ident = (identificador or "").strip().lower()
    if not ident or "@" in ident:
        return ident
    return f"{ident}@{PROVEEDOR_LOGIN_DOMAIN}"


def _migrar_envios_sin_fk(cursor):
    """Migración idempotente: versiones viejas crearon envios_colecta con una FK
    num_venta -> ventas_ml(num_venta), que rechaza envíos cuya venta aún no está
    cargada (cortes de fecha distintos). Si la tabla todavía tiene esa FK, la
    recreamos sin ella preservando las filas existentes. CREATE TABLE IF NOT
    EXISTS por sí solo no altera una tabla ya creada, por eso hace falta esto.
    """
    fks = cursor.execute("PRAGMA foreign_key_list(envios_colecta)").fetchall()
    tiene_fk_ventas = any(fk["table"] == "ventas_ml" for fk in fks)
    if not tiene_fk_ventas:
        return  # ya está migrada (o es BD nueva con el schema correcto)

    # foreign_keys está ON; hay que apagarlo para el swap de tablas.
    cursor.execute("PRAGMA foreign_keys=OFF")
    cursor.execute("ALTER TABLE envios_colecta RENAME TO envios_colecta_old")
    # Recreamos solo esta tabla (sin la FK a ventas_ml), no todo el SCHEMA.
    cursor.execute(
        """CREATE TABLE envios_colecta (
            num_envio TEXT PRIMARY KEY,
            num_venta TEXT,
            fecha_venta TIMESTAMP,
            titulo TEXT,
            tiempo_max_envio TEXT,
            tiempo_real_envio TEXT,
            lugar_indicado TEXT,
            lugar_real TEXT,
            lugar_override TEXT,
            proveedor_id INTEGER REFERENCES proveedores(id) ON DELETE SET NULL,
            cumplio_sla INTEGER,
            excluido_analisis INTEGER DEFAULT 0,
            fecha_subida TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )"""
    )
    cursor.execute(
        """INSERT INTO envios_colecta
           (num_envio, num_venta, fecha_venta, titulo, tiempo_max_envio, tiempo_real_envio,
            lugar_indicado, lugar_real, lugar_override, proveedor_id, cumplio_sla,
            excluido_analisis, fecha_subida)
           SELECT num_envio, num_venta, fecha_venta, titulo, tiempo_max_envio, tiempo_real_envio,
                  lugar_indicado, lugar_real, lugar_override, proveedor_id, cumplio_sla,
                  excluido_analisis, fecha_subida
           FROM envios_colecta_old"""
    )
    cursor.execute("DROP TABLE envios_colecta_old")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_envios_venta ON envios_colecta(num_venta)")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_envios_proveedor ON envios_colecta(proveedor_id)")
    cursor.execute("PRAGMA foreign_keys=ON")
    print("[migracion] envios_colecta recreada sin FK a ventas_ml.")


def _migrar_columnas_cruce(cursor):
    """Migración idempotente: agrega las columnas num_venta_ml y
    match_cruce_confianza a envios_colecta si la BD existente (el volumen de
    Railway) aún no las tiene. CREATE TABLE IF NOT EXISTS no altera una tabla ya
    creada, por eso hace falta ALTER TABLE ADD COLUMN explícito.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(envios_colecta)").fetchall()}
    if "num_venta_ml" not in cols:
        cursor.execute("ALTER TABLE envios_colecta ADD COLUMN num_venta_ml TEXT")
        print("[migracion] envios_colecta.num_venta_ml agregada.")
    if "match_cruce_confianza" not in cols:
        cursor.execute("ALTER TABLE envios_colecta ADD COLUMN match_cruce_confianza REAL")
        print("[migracion] envios_colecta.match_cruce_confianza agregada.")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_envios_venta_ml ON envios_colecta(num_venta_ml)")


def _migrar_cargas_erp(cursor):
    """Compatibilidad para instalaciones que ya alcanzaron a crear cargas_erp."""
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(cargas_erp)").fetchall()}
    if "archivo_path" not in cols:
        cursor.execute("ALTER TABLE cargas_erp ADD COLUMN archivo_path TEXT")


def _migrar_rfc_keepongreen(cursor):
    """Migración idempotente: actualiza el RFC de KeepOnGreen de 'PENDIENTE' al
    real (STR910211DT2, confirmado con su CFDI el 2026-06-09) en BDs ya sembradas
    —el seed de proveedores no re-corre si la tabla ya tiene filas, así que el
    cambio en SEED_PROVEEDORES no alcanza al volumen de Railway por sí solo.
    """
    cursor.execute(
        "UPDATE proveedores SET rfc = ? WHERE codigo_bodega = 'KG' AND rfc = 'PENDIENTE'",
        ("STR910211DT2",),
    )
    if cursor.rowcount:
        print("[migracion] RFC de KeepOnGreen actualizado a STR910211DT2.")


def _migrar_columna_deposito(cursor):
    """Migración idempotente: agrega ventas_ml.deposito si la BD existente aún no la
    tiene. El reporte de Ventas ML trae una columna 'Depósito' (MATRIZ/KIM/CAUPLAS/...)
    que marca la bodega de cada venta; la usamos para ocultar el ruido de MATRIZ
    (bodega propia, no dropshipping) por defecto. CREATE TABLE IF NOT EXISTS no altera
    una tabla ya creada, por eso hace falta ALTER TABLE ADD COLUMN. El índice va aquí
    (no en el SCHEMA) porque la columna recién existe tras el ALTER.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(ventas_ml)").fetchall()}
    if "deposito" not in cols:
        cursor.execute("ALTER TABLE ventas_ml ADD COLUMN deposito TEXT")
        print("[migracion] ventas_ml.deposito agregada.")
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ventas_deposito ON ventas_ml(deposito)")


def _migrar_marketplace_reportes(cursor):
    """Migración idempotente: reportes_publicaciones.marketplace ('ml' | 'amazon').
    Los reportes anteriores quedan como 'ml' (eran todos de Mercado Libre)."""
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(reportes_publicaciones)").fetchall()}
    if cols and "marketplace" not in cols:
        cursor.execute("ALTER TABLE reportes_publicaciones ADD COLUMN marketplace TEXT DEFAULT 'ml'")
        print("[migracion] reportes_publicaciones.marketplace agregada.")


def _migrar_columna_albaran(cursor):
    """Migración idempotente: agrega ventas_ml.albaran si la BD existente aún no la
    tiene. El albarán lo aporta Gaby en un Excel aparte (su propio uploader) y se cruza
    por num_venta; se muestra en la pestaña Ventas para identificar rápido qué ventas ya
    lo tienen. CREATE TABLE IF NOT EXISTS no altera una tabla ya creada, por eso hace
    falta ALTER TABLE ADD COLUMN explícito.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(ventas_ml)").fetchall()}
    if "albaran" not in cols:
        cursor.execute("ALTER TABLE ventas_ml ADD COLUMN albaran TEXT")
        print("[migracion] ventas_ml.albaran agregada.")


def _migrar_columna_logistica_devoluciones(cursor):
    """No inventar fechas para snapshots históricos; se refrescan mediante la cola."""
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(ml_devoluciones)")}
    if "logistica_consultada_en" not in cols:
        cursor.execute("ALTER TABLE ml_devoluciones ADD COLUMN logistica_consultada_en TEXT")


def _migrar_columnas_envio_no_entregado(cursor):
    """Migración idempotente: casos de Devoluciones que NO vienen de un reclamo.

    ML no abre reclamo cuando el paquete no se pudo entregar (o se canceló en
    tránsito): cancela la orden y lo regresa por logística. Esos casos viven en
    ml_devoluciones con origen='envio' y claim_id='envio-<shipment_id>'.
    Ver services/envios_no_entregados.py y docs/devoluciones.md.
    """
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(ml_devoluciones)")}
    if "origen" not in cols:
        cursor.execute("ALTER TABLE ml_devoluciones ADD COLUMN origen TEXT NOT NULL DEFAULT 'reclamo'")
    for nombre in ("shipment_id", "raw_envio"):
        if nombre not in cols:
            cursor.execute(f"ALTER TABLE ml_devoluciones ADD COLUMN {nombre} TEXT")
    cache = {r[1] for r in cursor.execute("PRAGMA table_info(ml_envios_cancelados_consultados)")}
    if cache and "intentos_fallidos" not in cache:
        cursor.execute("ALTER TABLE ml_envios_cancelados_consultados ADD COLUMN intentos_fallidos INTEGER NOT NULL DEFAULT 0")


def _migrar_columnas_mediacion(cursor):
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(ml_devoluciones)")}
    # Reapertura (etapa recontact, 2026-12-16): quién la reabrió, cuándo y el código de motivo.
    for nombre in ("mediacion_iniciada_por", "mediacion_fecha_apertura", "mediacion_historial_consultado_en",
                   "mediacion_reabierta_por", "mediacion_fecha_reapertura", "mediacion_motivo_reapertura"):
        if nombre not in cols:
            cursor.execute(f"ALTER TABLE ml_devoluciones ADD COLUMN {nombre} TEXT")


def _migrar_marca_mediacion_devoluciones(cursor):
    """Botón «Mediación» (2026-12-24): marca MANUAL del equipo. 🔴 No es la columna
    `mediacion`, que la sincronización reescribe con lo que dice ML."""
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(ml_devoluciones)")}
    if "mediacion_marcada" not in cols:
        cursor.execute("ALTER TABLE ml_devoluciones ADD COLUMN mediacion_marcada INTEGER NOT NULL DEFAULT 0")
    for nombre in ("mediacion_marcada_usuario", "mediacion_marcada_fecha"):
        if nombre not in cols:
            cursor.execute(f"ALTER TABLE ml_devoluciones ADD COLUMN {nombre} TEXT")


def _migrar_marca_incidencia_devoluciones(cursor):
    """Check «Incidencia» (2027-01-02): marca MANUAL del equipo; el detalle va en el
    comentario. No es la incidencia logística de ML ni el módulo Incidencias."""
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(ml_devoluciones)")}
    if "incidencia_marcada" not in cols:
        cursor.execute("ALTER TABLE ml_devoluciones ADD COLUMN incidencia_marcada INTEGER NOT NULL DEFAULT 0")
    for nombre in ("incidencia_marcada_usuario", "incidencia_marcada_fecha"):
        if nombre not in cols:
            cursor.execute(f"ALTER TABLE ml_devoluciones ADD COLUMN {nombre} TEXT")


def _migrar_comentario_y_anulacion_devoluciones(cursor):
    """Devoluciones "Completa" (2026-12-16): comentario editable por caso y evidencias
    ANULABLES (nunca se borran). El cupo de 10 cuenta sólo evidencias activas, también
    al restaurar una anulada. Idempotente: el trigger se recrea en cada arranque."""
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(ml_devoluciones)")}
    for nombre in ("comentario", "comentario_usuario", "comentario_fecha"):
        if nombre not in cols:
            cursor.execute(f"ALTER TABLE ml_devoluciones ADD COLUMN {nombre} TEXT")
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(ml_devolucion_archivos)")}
    for nombre in ("anulada_en", "anulada_por", "anulada_motivo"):
        if nombre not in cols:
            cursor.execute(f"ALTER TABLE ml_devolucion_archivos ADD COLUMN {nombre} TEXT")
    cursor.executescript("""
        DROP TRIGGER IF EXISTS trg_ml_devolucion_max_archivos;
        CREATE TRIGGER trg_ml_devolucion_max_archivos
        BEFORE INSERT ON ml_devolucion_archivos
        WHEN NEW.anulada_en IS NULL AND (SELECT COUNT(*) FROM ml_devolucion_archivos
              WHERE cuenta_ml=NEW.cuenta_ml AND claim_id=NEW.claim_id AND anulada_en IS NULL) >= 10
        BEGIN SELECT RAISE(ABORT, 'maximo 10 archivos'); END;
        DROP TRIGGER IF EXISTS trg_ml_devolucion_max_archivos_restaurar;
        CREATE TRIGGER trg_ml_devolucion_max_archivos_restaurar
        BEFORE UPDATE OF anulada_en ON ml_devolucion_archivos
        WHEN OLD.anulada_en IS NOT NULL AND NEW.anulada_en IS NULL
             AND (SELECT COUNT(*) FROM ml_devolucion_archivos
                  WHERE cuenta_ml=NEW.cuenta_ml AND claim_id=NEW.claim_id AND anulada_en IS NULL) >= 10
        BEGIN SELECT RAISE(ABORT, 'maximo 10 archivos'); END;
    """)


def _migrar_columnas_vencimiento_devoluciones(cursor):
    """Plazo de Devoluciones (2026-12-08): quién debe actuar en la fecha límite, el
    /detail recortado (para auditar de dónde salió la fecha) y la fecha en que el
    retorno llegó al vendedor (base del plazo de revisión de la pieza)."""
    cols = {r[1] for r in cursor.execute("PRAGMA table_info(ml_devoluciones)")}
    for nombre in ("vencimiento_responsable", "raw_detail", "retorno_entregado_en"):
        if nombre not in cols:
            cursor.execute(f"ALTER TABLE ml_devoluciones ADD COLUMN {nombre} TEXT")
    # Plazo para revisar la pieza devuelta (2026-12-31): due_date de la acción
    # return_review_ok del reclamo CERRADO. Se conserva aunque ML retire la acción.
    if "revision_atendida_en" not in cols:
        cursor.execute("ALTER TABLE ml_devoluciones ADD COLUMN revision_atendida_en TEXT")
    if "revision_fecha_limite" not in cols:
        cursor.execute("ALTER TABLE ml_devoluciones ADD COLUMN revision_fecha_limite TEXT")
        # Una sola vez, con lo ya guardado (sin llamadas a ML).
        from services.logistica_devoluciones import limite_revision
        for rowid, raw in cursor.execute(
                "SELECT rowid, raw_claim FROM ml_devoluciones WHERE raw_claim IS NOT NULL").fetchall():
            limite = limite_revision(raw)
            if limite:
                cursor.execute("UPDATE ml_devoluciones SET revision_fecha_limite=? WHERE rowid=?", (limite, rowid))


def _migrar_columna_num_venta_pdf(cursor):
    """Migración idempotente: agrega facturas.num_venta_pdf (caché del # impreso).

    KIM escribe el # de venta de ML en el PDF de su factura pero NO lo timbra en el
    XML, así que el paso 0 del matcher tiene que ABRIR EL PDF para leerlo. Sin caché,
    el recruce (que corre tras cada carga de ventas/colecta) reabriría cientos de PDF
    en cada corrida — medido en prod: 548 facturas de KIM entrarían al conjunto, y la
    mayoría NO trae número, así que se releerían para siempre sin corregir nada nunca.

    Esta columna guarda el resultado de la lectura para no repetirla:
        '<numero>'  -> el # impreso que se halló
        ''          -> se leyó el PDF y NO trae número (o trae varios: ambiguo)
        NULL        -> todavía no se ha leído

    ⚠️ El string vacío y el NULL son estados DISTINTOS a propósito. Si "leído y sin
    número" se guardara como NULL, sería indistinguible de "sin leer" y el recruce
    volvería a abrir ese PDF en cada corrida — justo lo que la caché evita.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(facturas)").fetchall()}
    if "num_venta_pdf" not in cols:
        cursor.execute("ALTER TABLE facturas ADD COLUMN num_venta_pdf TEXT")
        print("[migracion] facturas.num_venta_pdf agregada.")


def _migrar_columnas_num_venta_cauplas(cursor):
    """Agrega la evidencia timbrada por concepto sin reinterpretar datos legacy."""
    cols = {c["name"] for c in cursor.execute(
        "PRAGMA table_info(factura_conceptos)"
    ).fetchall()}
    if "num_venta_proveedor" not in cols:
        cursor.execute("ALTER TABLE factura_conceptos ADD COLUMN num_venta_proveedor TEXT")
        print("[migracion] factura_conceptos.num_venta_proveedor agregada.")
    if "cruce_numero_estado" not in cols:
        cursor.execute("ALTER TABLE factura_conceptos ADD COLUMN cruce_numero_estado TEXT")
        print("[migracion] factura_conceptos.cruce_numero_estado agregada.")
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_conceptos_num_venta_proveedor "
        "ON factura_conceptos(num_venta_proveedor)"
    )


def _migrar_ocupacion_unica_factura(cursor):
    """Añade el diagnóstico y bloquea cruces de facturas distintas a una venta."""
    cols = {c["name"] for c in cursor.execute(
        "PRAGMA table_info(factura_conceptos)"
    ).fetchall()}
    if "conflicto_factura" not in cols:
        cursor.execute("ALTER TABLE factura_conceptos ADD COLUMN conflicto_factura TEXT")
        print("[migracion] factura_conceptos.conflicto_factura agregada.")
    cursor.executescript("""
        CREATE TRIGGER IF NOT EXISTS trg_factura_venta_unica_insert
        BEFORE INSERT ON factura_conceptos
        WHEN NEW.num_venta_match IS NOT NULL AND EXISTS (
            SELECT 1 FROM factura_conceptos fc
             WHERE fc.num_venta_match = NEW.num_venta_match
               AND fc.factura_id != NEW.factura_id
        )
        BEGIN
            SELECT RAISE(ABORT, 'venta ocupada por otra factura');
        END;
        CREATE TRIGGER IF NOT EXISTS trg_factura_venta_unica_update
        BEFORE UPDATE OF num_venta_match, factura_id ON factura_conceptos
        WHEN NEW.num_venta_match IS NOT NULL AND EXISTS (
            SELECT 1 FROM factura_conceptos fc
             WHERE fc.num_venta_match = NEW.num_venta_match
               AND fc.factura_id != NEW.factura_id
               AND fc.id != NEW.id
        )
        BEGIN
            SELECT RAISE(ABORT, 'venta ocupada por otra factura');
        END;
    """)


def _migrar_columna_total_neto(cursor):
    """Migración idempotente: agrega ventas_ml.total_neto si la BD existente aún no
    la tiene.

    Pedido de Gaby (2026-08-10): en el portal veía el monto de "ingresos por
    productos" y necesita el "Total (MXN)", que es lo que ML le deposita ya
    descontados cargos por venta, envíos e impuestos.

    El valor NO se calcula aquí: se toma `net_received_amount` de
    GET /collections/{payment_id} — la resta que ML ya hizo. Validado al centavo
    contra las 2 ventas que aportó Gaby (1,235.31 y 262.48), en cross_docking y
    en fulfillment.

    Sin backfill (decisión de Mario): las ventas ya cargadas quedan con total_neto
    NULL y se van poblando conforme el sync las vuelve a tocar. `total` no se
    toca — se conserva como referencia.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(ventas_ml)").fetchall()}
    if "total_neto" not in cols:
        cursor.execute("ALTER TABLE ventas_ml ADD COLUMN total_neto REAL")
        print("[migracion] ventas_ml.total_neto agregada.")


def _migrar_columnas_fuente_neto(cursor):
    """Migración idempotente (2026-12-07): de dónde salió `total_neto` y cuándo se
    revisó. Ver services/neto_ml.py y docs/total-neto-billing.md."""
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(ventas_ml)").fetchall()}
    if "total_neto_fuente" not in cols:
        cursor.execute("ALTER TABLE ventas_ml ADD COLUMN total_neto_fuente TEXT")
        print("[migracion] ventas_ml.total_neto_fuente agregada.")
    if "total_neto_revisado_en" not in cols:
        cursor.execute("ALTER TABLE ventas_ml ADD COLUMN total_neto_revisado_en TEXT")
        print("[migracion] ventas_ml.total_neto_revisado_en agregada.")


def _migrar_columna_fecha_creacion_ml(cursor):
    """Agrega la fecha técnica `date_created` sin modificar ventas históricas.

    El NULL de las filas preexistentes es intencional: identifica ventas legacy y
    evita que una reconsulta incremental cambie parcialmente su fecha_venta. Las
    ventas creadas por el sync nuevo sí guardan esta columna desde el INSERT.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(ventas_ml)").fetchall()}
    if "fecha_creacion_ml" not in cols:
        cursor.execute("ALTER TABLE ventas_ml ADD COLUMN fecha_creacion_ml TIMESTAMP")
        print("[migracion] ventas_ml.fecha_creacion_ml agregada (sin backfill).")


def _migrar_columna_pack_id(cursor):
    """Migración idempotente: agrega ventas_ml.pack_id + su índice de búsqueda.

    El portal de Mercado Libre le muestra a Gaby el `pack_id`, no el `order.id` que
    nosotros guardamos como num_venta (confirmado con la API el 2026-07-31:
    order.id 2000017689165588 ↔ pack_id 2000014293955049). Ella trabaja a diario con
    el número de ML, así que hay que mostrarlo Y hacerlo buscable.

    El índice importa: la búsqueda de la pestaña Ventas consulta esta columna en cada
    tecleo, y la tabla ya trae ~27k filas.

    Las ventas ya cargadas quedan con pack_id NULL hasta la próxima sincronización
    (el upsert lo va poblando); mientras tanto la UI muestra num_venta, que es lo que
    ML enseña para las ventas sin pack.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(ventas_ml)").fetchall()}
    if "pack_id" not in cols:
        cursor.execute("ALTER TABLE ventas_ml ADD COLUMN pack_id TEXT")
        print("[migracion] ventas_ml.pack_id agregada.")
    # Va aquí y no en el SCHEMA: el executescript del SCHEMA corre ANTES de las
    # migraciones, y sobre una BD vieja la columna todavía no existiría → el CREATE
    # INDEX reventaría el script entero (mismo bug que tumbó Railway con
    # idx_envios_venta_ml; ver lección en CLAUDE.md §10).
    cursor.execute("CREATE INDEX IF NOT EXISTS idx_ventas_pack_id ON ventas_ml(pack_id)")


def _migrar_columna_logistic_type(cursor):
    """Migración idempotente: agrega envios_colecta.logistic_type + su índice.

    Contexto (2026-08-03, verificado contra la API real de producción): el
    "94% de envíos sin bodega" NO era un bug de mapeo. La hipótesis que se traía
    documentada — que LUGAR_A_BODEGA fallaba por nombres distintos ("Cauplas",
    "CAUPLAS MTY") — quedó DESCARTADA: cuando ML manda nombre, viene exacto y
    mapea bien.

    La causa real es que la mayoría de las ventas son FULL: en 'fulfillment' la
    mercancía ya está en la bodega de ML, así que ML manda origin=null porque no
    hay bodega de proveedor que informar. Muestra aleatoria de 60 envíos de 2026:
        fulfillment   + SIN bodega -> 34
        cross_docking + CON bodega -> 22
        cross_docking + SIN bodega ->  4   <- el único caso que sí es problema
    Sin excepciones en la dirección que importa (ningún fulfillment CON bodega).

    Por qué importa para el negocio: las ventas FULL no son dropshipping (el
    proveedor no las surte), así que mezclarlas ensucia el SLA y los tiempos de
    facturación por proveedor. Etiquetarlas es lo que permite que las 4 métricas
    midan lo que Gaby quiere exigirle a cada proveedor.

    El dato sale de la MISMA llamada que el sync ya hace (no agrega tráfico a ML).
    Los envíos ya cargados quedan en NULL hasta que se re-corra el backfill.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(envios_colecta)").fetchall()}
    if "logistic_type" not in cols:
        cursor.execute("ALTER TABLE envios_colecta ADD COLUMN logistic_type TEXT")
        print("[migracion] envios_colecta.logistic_type agregada.")
    # El índice va aquí y NO en el SCHEMA: el executescript del SCHEMA corre ANTES
    # de las migraciones y sobre una BD vieja la columna aún no existiría → el
    # CREATE INDEX reventaría el script entero (el bug que tumbó Railway con
    # idx_envios_venta_ml; ver CLAUDE.md §10). Lo usa el filtro FULL/COLECTA de Ventas.
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_envios_logistic_type ON envios_colecta(logistic_type)"
    )


def _migrar_proveedor_desde_lugar_indicado(cursor):
    """Migración idempotente: re-resuelve envios_colecta.proveedor_id desde la
    columna J (lugar_indicado) en vez de K (lugar_real). Cambio de regla de Gaby
    (2026-06-11): ML casi nunca llena bien la K, así que el proveedor se deriva del
    'Lugar indicado'. Las BDs ya cargadas tienen el proveedor resuelto con la lógica
    vieja (K); aquí lo recalculamos. RESPETA lugar_override: si un envío fue
    reasignado a mano, su proveedor sale del override, no de J.

    Se ejecuta en cada arranque (idempotente: el resultado converge). En prod la BD
    está vacía hoy, así que no toca filas hasta que se vuelva a subir colecta.
    """
    # ¿Hay envíos? (evita trabajo si la tabla está vacía, p.ej. prod recién entregado)
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(envios_colecta)").fetchall()}
    if "lugar_indicado" not in cols:
        return  # tabla aún no migrada con esa columna; nada que hacer

    # codigo_bodega -> id (los valores que no matchean, como MATRIZ/Agencia ML/Sin
    # información, dejan proveedor_id en NULL, que es justo lo correcto).
    prov = {
        r["codigo_bodega"]: r["id"]
        for r in cursor.execute("SELECT id, codigo_bodega FROM proveedores").fetchall()
    }

    envios = cursor.execute(
        "SELECT num_envio, lugar_indicado, lugar_override, proveedor_id FROM envios_colecta"
    ).fetchall()

    actualizados = 0
    for e in envios:
        # El override manda sobre J; si no hay override, se usa el lugar indicado (J).
        fuente = (e["lugar_override"] or e["lugar_indicado"] or "").strip().upper()
        nuevo_prov = prov.get(fuente)  # None si no es un código de proveedor conocido
        if nuevo_prov != e["proveedor_id"]:
            cursor.execute(
                "UPDATE envios_colecta SET proveedor_id = ? WHERE num_envio = ?",
                (nuevo_prov, e["num_envio"]),
            )
            actualizados += 1

    if actualizados:
        print(f"[migracion] proveedor_id re-resuelto desde 'Lugar indicado' (J): {actualizados} envíos.")


def _migrar_envio_pack_id(cursor):
    """Migración idempotente: agrega envios_colecta.pack_id y lo rellena desde la
    venta a la que el envío ya está cruzado (BUG A).

    EL PROBLEMA (reportado por Gaby, 2026-08-17): Mercado Libre crea UN SOLO envío
    por carrito y lo cuelga de UNA SOLA de las N órdenes del pack. Las demás ventas
    del mismo paquete quedan sin envío -> sin proveedor -> INVISIBLES para el
    matcher, que sólo busca candidatas con "WHERE e.proveedor_id = ?". Medido en
    prod: 796 packs multi-venta = 1,714 ventas, de las cuales 918 sin envío.

    LA SOLUCIÓN: guardar el pack_id EN EL ENVÍO. Así una venta puede resolver su
    envío de dos formas: directa (e.num_venta_ml = v.num_venta) o por pertenecer al
    mismo paquete (e.pack_id = v.pack_id). Ver ENVIO_DE_VENTA en envio_pack.py.

    🔴 POR QUÉ UNA COLUMNA Y NO FILAS DUPLICADAS: la alternativa "obvia" era insertar
    un envío por venta del pack. Eso ROMPE EL SLA. Las métricas cuentan
    "COUNT(*) FROM envios_colecta", así que un carrito de 6 que llega tarde pesaría
    6 veces contra el proveedor. Gaby fue explícita: "como 1 retraso porque en
    general me cuenta toda la venta como 1 retrasada". Con una columna, envios_colecta
    conserva UNA fila por envío real y el SLA sigue contando una vez por paquete
    SIN tocar metricas.py.

    El relleno usa el pack_id de la venta cruzada (no una llamada a ML): el dato ya
    está en ventas_ml.pack_id desde el commit f325b2f. Idempotente: sólo escribe
    donde el valor cambia, así que converge y no reescribe en cada arranque.

    ⚠️ INVARIANTE: esto es un ESPEJO estricto de ventas_ml.pack_id, no un COALESCE. Si
    la venta tuviera pack_id NULL y el envío lo tuviera poblado, esta migración lo
    LIMPIARÍA. Hoy es seguro porque la fuente de verdad está protegida
    (`sync_ml.py` escribe ventas_ml.pack_id con COALESCE, así que nunca vuelve a NULL) y
    porque el sync es el único escritor de envios_colecta.pack_id. El comportamiento
    espejo es justo lo que hace converger la idempotencia. 🔴 Si algún día algo puebla
    envios_colecta.pack_id por FUERA del sync, esta migración lo borrará en el siguiente
    arranque — habría que cambiarla a COALESCE antes de introducir ese segundo escritor.
    """
    cols = {c["name"] for c in cursor.execute("PRAGMA table_info(envios_colecta)").fetchall()}
    if "pack_id" not in cols:
        cursor.execute("ALTER TABLE envios_colecta ADD COLUMN pack_id TEXT")
        print("[migracion] envios_colecta.pack_id agregada.")

    # ¿Existe ventas_ml.pack_id? En una BD vieja aún no, y el UPDATE de abajo
    # reventaría. (pack_id de ventas_ml lo agrega _migrar_columna_pack_id, que corre
    # antes que ésta en init_database, pero la guarda mantiene el orden irrelevante.)
    vcols = {c["name"] for c in cursor.execute("PRAGMA table_info(ventas_ml)").fetchall()}
    if "pack_id" not in vcols:
        return

    # El índice va aquí y NO en el SCHEMA: sobre una BD existente la columna no
    # existe cuando corre el executescript del SCHEMA y el CREATE INDEX reventaría
    # el script entero (el bug que tumbó Railway con idx_envios_venta_ml, CLAUDE.md §10).
    cursor.execute(
        "CREATE INDEX IF NOT EXISTS idx_envios_pack_id ON envios_colecta(pack_id)"
    )

    # Rellena el pack_id del envío desde la venta a la que ya está cruzado. El
    # "IS NOT" (no "!=") es deliberado: en SQL 'x != NULL' es NULL, nunca true, así
    # que con != los envíos cuyo pack_id ya está poblado y la venta perdió el dato
    # no se limpiarían. IS NOT compara NULLs correctamente y hace la migración
    # idempotente de verdad.
    cursor.execute(
        """UPDATE envios_colecta SET pack_id = (
               SELECT v.pack_id FROM ventas_ml v WHERE v.num_venta = envios_colecta.num_venta_ml
           )
           WHERE num_venta_ml IS NOT NULL
             AND pack_id IS NOT (
               SELECT v.pack_id FROM ventas_ml v WHERE v.num_venta = envios_colecta.num_venta_ml
             )"""
    )
    if cursor.rowcount and cursor.rowcount > 0:
        print(f"[migracion] envios_colecta.pack_id poblado: {cursor.rowcount} envíos.")


def _bootstrap_admin(cursor):
    """Crea el admin inicial desde variables de entorno (ADMIN_BOOTSTRAP_EMAIL /
    ADMIN_BOOTSTRAP_PASSWORD) si todavía no existe ningún admin. Idempotente:
    no duplica en redeploys. Evita tener que usar la Console de Railway.
    """
    email = (os.getenv("ADMIN_BOOTSTRAP_EMAIL") or "").strip().lower()
    password = os.getenv("ADMIN_BOOTSTRAP_PASSWORD") or ""
    if not email or not password:
        return

    cursor.execute("SELECT id FROM usuarios WHERE email = ?", (email,))
    if cursor.fetchone():
        return  # ya existe ese email; no tocar

    import bcrypt

    password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
    cursor.execute(
        "INSERT INTO usuarios (email, password_hash, rol) VALUES (?, ?, 'admin')",
        (email, password_hash),
    )
    print(f"[bootstrap] Admin {email} creado desde variables de entorno.")


def _bootstrap_proveedores(cursor):
    """Crea los usuarios proveedor desde la variable PROVEEDOR_BOOTSTRAP.

    Cada proveedor entra con un username simple (su código de bodega en
    minúsculas, p.ej. 'cauplas') + password, sin necesidad de un correo real.
    Internamente el username se guarda en la columna email como
    'cauplas@reluvsa.local' para no tocar el schema ni el login.

    Formato (una línea por proveedor, ':' como separador):
        CODIGO:password
    p.ej.:
        CAUPLAS:Pass1
        KIM:Pass2
    También se acepta CODIGO:username:password si en el futuro se quiere un
    username distinto del código de bodega.

    Idempotente: no duplica usuarios ya existentes en redeploys. Solo crea
    proveedores cuyo codigo_bodega ya esté sembrado en la tabla proveedores.
    """
    import bcrypt

    raw = os.getenv("PROVEEDOR_BOOTSTRAP") or ""
    if not raw.strip():
        return

    for linea in raw.splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#"):
            continue

        partes = [p.strip() for p in linea.split(":")]
        if len(partes) == 2:
            codigo, password = partes
            username = codigo.lower()
        elif len(partes) == 3:
            codigo, username, password = partes
            username = username.lower()
        else:
            print(f"[bootstrap] Línea PROVEEDOR_BOOTSTRAP ignorada (formato inválido): {linea}")
            continue

        codigo = codigo.upper()
        if not codigo or not password:
            print(f"[bootstrap] Línea PROVEEDOR_BOOTSTRAP ignorada (código o password vacío): {linea}")
            continue

        prov = cursor.execute(
            "SELECT id, nombre FROM proveedores WHERE codigo_bodega = ?", (codigo,)
        ).fetchone()
        if not prov:
            print(f"[bootstrap] No existe proveedor con codigo_bodega={codigo}; usuario no creado.")
            continue

        email = username_a_email(username)
        existing = cursor.execute("SELECT id FROM usuarios WHERE email = ?", (email,)).fetchone()
        if existing:
            continue  # ya existe; no tocar (idempotente)

        password_hash = bcrypt.hashpw(password.encode(), bcrypt.gensalt()).decode()
        cursor.execute(
            "INSERT INTO usuarios (email, password_hash, rol, proveedor_id) VALUES (?, ?, 'proveedor', ?)",
            (email, password_hash, prov["id"]),
        )
        print(f"[bootstrap] Proveedor '{username}' creado para {prov['nombre']} ({codigo}).")


if __name__ == "__main__":
    init_database()
    print(f"Base de datos inicializada en: {DATABASE_PATH}")
