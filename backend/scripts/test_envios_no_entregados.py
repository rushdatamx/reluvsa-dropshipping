"""Devoluciones sin reclamo: ventas no entregadas que regresan (sin red ni BD de prod).

Fija las reglas de services/envios_no_entregados.py:
- la señal es el envío (not_delivered + subestado), no el motivo de cancelación;
- sin date_shipped no hay devolución física y se cachea para no reconsultar;
- corte por date_not_delivered; un carrito = un caso; pack_id contra pack_id;
- cero direcciones; revisado/evidencias sobreviven; FULL no cuenta como
  "Entregado al vendedor"; la cola de reclamos ignora los casos origen='envio'.
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(tmp.name) / "test.db")
sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402
from database import get_db, init_database  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as _router_dev  # noqa: E402
from datetime import datetime as _dt, timezone as _tz  # noqa: E402
# Estas pruebas usan casos de oct-nov: se desactiva el corte "borrón y cuenta nueva"
# (7-dic-2026). El corte tiene su propia prueba en test_devoluciones_vencimiento.py.
_router_dev.INICIO_VISIBLE = _dt(2000, 1, 1, tzinfo=_tz.utc)
from models import UserInfo  # noqa: E402
from routers.auth import require_admin  # noqa: E402
from services import envios_no_entregados as ene  # noqa: E402
from services import ml_client, sync_devoluciones  # noqa: E402

init_database()
init_database()  # la migración es idempotente

# Los datos son de mediados de noviembre de 2026: los topes de antigüedad se cuentan
# desde ahí para que la suite no dependa del día en que se corre.
_ANTIGUEDAD = datetime.now(timezone.utc) - datetime(2026, 11, 20, tzinfo=timezone.utc)
ene.SEGUIMIENTO_MAX += _ANTIGUEDAD
ene.ABANDONO_SIN_CASO += _ANTIGUEDAD

ok = 0


def check(cond, msg):
    global ok
    assert cond, msg
    ok += 1


# --- 1. Normalizador puro -------------------------------------------------------
n = ene.normalizar_envio_no_entregado
check(n({"status": "not_delivered", "substatus": "returned", "status_history": {"date_returned": "x"}})["estado_logistico"] == "entregado", "returned")
check(n({"status": "not_delivered", "substatus": "returned_to_hub"})["estado_logistico"] == "en_camino", "returned_to_hub")
check(n({"status": "not_delivered", "substatus": "returning_to_sender"})["estado_logistico"] == "en_camino", "returning")
check(n({"status": "not_delivered", "substatus": "damaged"})["estado_logistico"] == "incidencia", "damaged")
check(n({"status": "not_delivered", "substatus": "algo_nuevo"})["estado_logistico"] == "desconocido", "desconocido")
check(n({"status": "not_delivered", "substatus": "algo_nuevo", "status_history": {"date_returned": "x"}})["estado_logistico"] == "entregado", "date_returned manda")
check(n({"substatus": "returned_to_warehouse", "logistic_type": "fulfillment"})["estado_logistico"] == "entregado", "FULL devuelto")
check(n({"substatus": "returning_to_warehouse"})["estado_logistico"] == "en_camino", "FULL en regreso")
check(n({"substatus": "return_failed"})["estado_logistico"] == "incidencia", "return_failed")
check(ene.traducir_motivo("Mediations cancel the order") == "Cancelada por una mediación", "motivo traducido al servir")
check(n(None) == {"estado_logistico": "desconocido", "envios": [], "fechas_envio": {}}, "vacío")
check(n("no-json")["estado_logistico"] == "desconocido", "json inválido")
check(n({"substatus": "returned", "logistic_type": "fulfillment"})["envios"][0]["destino"] == "warehouse", "FULL→warehouse")
check(n({"substatus": "returned", "logistic_type": "cross_docking"})["envios"][0]["destino"] == "seller_address", "COLECTA→vendedor")

# --- 2. Datos ---------------------------------------------------------------------
H = {"date_handling": "2026-11-13T20:00:00.000-04:00", "date_shipped": "2026-11-15T21:00:00.000-04:00",
     "date_not_delivered": "2026-11-16T18:35:00.000-04:00"}
DIRECCION = {"receiver_address": {"address_line": "CALLE SECRETA 123", "zip_code": "64000"},
             "receiver_id": 999, "sender_address": {"address_line": "BODEGA 1"}}
ships = {
    "1001": {"id": 1001, "status": "not_delivered", "substatus": "returned", "logistic_type": "cross_docking",
             "tracking_number": "TRK1", "status_history": {**H, "date_returned": "2026-11-19T17:00:00.000-04:00"}, **DIRECCION},
    "1002": {"id": 1002, "status": "not_delivered", "substatus": "returned_to_hub", "logistic_type": "cross_docking", "status_history": H},
    "1003": {"id": 1003, "status": "not_delivered", "substatus": "returned", "logistic_type": "fulfillment",
             "status_history": {**H, "date_returned": "2026-11-20T10:00:00.000-04:00"}},
    "1004": {"id": 1004, "status": "cancelled", "substatus": None, "status_history": {"date_cancelled": "2026-11-14T10:00:00.000-04:00"}},
    "1005": {"id": 1005, "status": "not_delivered", "substatus": "returned",
             "status_history": {"date_shipped": "2026-11-01T10:00:00-04:00", "date_not_delivered": "2026-11-05T10:00:00-04:00"}},
    "1006": {"id": 1006, "status": "delivered"},
    "1007": {"id": 1007, "status": "not_delivered", "substatus": "returned", "status_history": H},
    "1009": None,  # error de red / 5xx
    "1010": {"id": 1010, "status": "not_delivered", "substatus": "damaged", "logistic_type": "cross_docking", "status_history": H},
}
VENTAS = [  # num_venta, origen, cuenta, sku, deposito, pack, estado, fecha, unidades
    ("o1", "o1", "principal", "SKU-1", "KIM", None, "Cancelada", "2026-11-13 10:00:00", 1),
    ("o2a", "o2a", "principal", "SKU-2A", "CAUPLAS", "P2", "Cancelada", "2026-11-13 10:00:00", 2),
    ("o2b", "o2b", "principal", "SKU-2B", "CAUPLAS", "P2", "Cancelada", "2026-11-13 10:00:00", 3),
    ("o3", "o3", "principal", "SKU-3", None, None, "Cancelada", "2026-11-13 10:00:00", 1),
    ("o4", "o4", "principal", "SKU-4", "KIM", None, "Cancelada", "2026-11-13 10:00:00", 1),
    ("o5", "o5", "principal", "SKU-5", "KIM", None, "Cancelada", "2026-10-30 10:00:00", 1),
    ("o6", "o6", "principal", "SKU-6", "KIM", None, "Entregado", "2026-11-13 10:00:00", 1),
    ("o7", "o7", "principal", "SKU-7", "KIM", None, "Cancelada", "2026-11-13 10:00:00", 1),
    ("o8", "o8", "principal", "SKU-8", "KIM", None, "Cancelada", "2026-11-13 10:00:00", 1),  # sin envío
    ("o9", "o9", "principal", "SKU-9", "KIM", None, "Cancelada", "2026-11-13 10:00:00", 1),
    ("o10", "o10", "principal", "SKU-10", "AG", None, "Cancelada", "2026-11-13 10:00:00", 1),
    ("o11", "o11", "principal", "SKU-11", "KIM", None, "Cancelada", "2026-09-01 10:00:00", 1),  # fuera de margen
]
ENVIOS = [  # num_envio, num_venta_ml, logistic, pack
    ("1001", "o1", "cross_docking", None), ("1002", "o2a", "cross_docking", "P2"),
    ("1003", "o3", "fulfillment", None), ("1004", "o4", "cross_docking", None),
    ("1005", "o5", "cross_docking", None), ("1006", "o6", "cross_docking", None),
    ("1007", "o7", "cross_docking", None), ("1009", "o9", "cross_docking", None),
    ("1010", "o10", "cross_docking", None), ("1011", "o11", "cross_docking", None),
]
with get_db() as conn:
    conn.execute("INSERT INTO ml_config (clave, valor) VALUES ('seller_id', 'seller-1')")
    for v in VENTAS:
        conn.execute("""INSERT INTO ventas_ml (num_venta, num_venta_origen, cuenta_ml, sku, deposito, pack_id,
            estado, fecha_venta, unidades) VALUES (?,?,?,?,?,?,?,?,?)""", v)
    for e in ENVIOS:
        conn.execute("""INSERT INTO envios_colecta (num_envio, num_envio_origen, num_venta_ml, logistic_type,
            pack_id, cuenta_ml) VALUES (?,?,?,?,?, 'principal')""", (e[0], e[0], e[1], e[2], e[3]))
    # o7 ya se sigue como reclamo con devolución: no se duplica.
    conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, order_id, estado_ml)
        VALUES ('principal', '777', 'o7', 'opened')""")

llamadas = []
old_get, old_optional = ml_client.get, ml_client.get_opcional


def fake_get(path, **kwargs):
    raise AssertionError("GET inesperado " + path)


def fake_optional(path, **kwargs):
    llamadas.append(path)
    if path.startswith("/shipments/"):
        sid = path.rsplit("/", 1)[-1]
        if ships.get(sid) is None:
            raise ml_client.MLError("GET falló 500")
        return ships[sid]
    if path.startswith("/orders/"):
        code = "buyer_cancel_express" if path.endswith("/o2a") else "shipment_not_delivered"
        return {"status": "cancelled", "cancel_detail": {"code": code, "description": "x"},
                "order_items": [{"item": {"seller_sku": "SKU", "title": "Pieza"}, "quantity": 1}],
                "buyer": {"nickname": "NO-DEBE-SALIR"}}
    raise AssertionError("GET opcional inesperado " + path)


ml_client.get, ml_client.get_opcional = fake_get, fake_optional
try:
    # --- 3. Candidatos ------------------------------------------------------------
    with get_db() as conn:
        cands = {c["shipment_id"]: c for c in ene.candidatos(conn, "principal")}
    check(set(cands) == {"1001", "1002", "1003", "1004", "1005", "1007", "1009", "1010"}, sorted(cands))
    check(cands["1002"]["pack_id"] == "P2", "carrito: un solo candidato con su pack")
    check("1006" not in cands, "venta no cancelada no es candidata")
    check("1011" not in cands, "fuera del margen de fecha")

    # --- 4. Escaneo ---------------------------------------------------------------
    res = ene.escanear("principal")
    check(res == {"casos": 4, "descartados": 3, "errores": 1, "cortado": False}, res)
    with get_db() as conn:
        casos = {r["claim_id"]: dict(r) for r in conn.execute("SELECT * FROM ml_devoluciones WHERE origen='envio'")}
        cache = {r["shipment_id"]: dict(r) for r in conn.execute("SELECT * FROM ml_envios_cancelados_consultados")}
    check(set(casos) == {"envio-1001", "envio-1002", "envio-1003", "envio-1010"}, sorted(casos))
    check(cache["1004"]["final"] == 1 and cache["1005"]["final"] == 1 and cache["1007"]["final"] == 1, cache)
    check(casos["envio-1002"]["unidades_reclamadas"] == 5, "unidades del carrito completo")
    check(casos["envio-1002"]["motivo"] == "Cancelada por el comprador en tránsito", casos["envio-1002"]["motivo"])
    check(casos["envio-1001"]["motivo"] == "Envío no entregado", "motivo traducido")
    check(casos["envio-1001"]["creado_ml"].startswith("2026-11-16T22:35"), casos["envio-1001"]["creado_ml"])
    for c in casos.values():
        check("SECRETA" not in (c["raw_envio"] or "") and "BODEGA" not in (c["raw_envio"] or "")
              and "999" not in (c["raw_envio"] or "") and "NO-DEBE-SALIR" not in str(c), "privacidad")
    check(sum(p.startswith("/orders/") for p in llamadas) == 4, "orden sólo para los casos nuevos")

    # Segunda corrida inmediata: nada que consultar (finales, entregados, < 6 h, y el
    # que falló también espera 6 h: un envío roto no se reintenta cada 30 min).
    llamadas.clear()
    check(ene.escanear("principal") == {"casos": 0, "descartados": 0, "errores": 0, "cortado": False}, "nada pendiente")
    check(llamadas == [], llamadas)
    with get_db() as conn:
        f = conn.execute("SELECT final, intentos_fallidos FROM ml_envios_cancelados_consultados WHERE shipment_id='1009'").fetchone()
    check(tuple(f) == (0, 1), tuple(f))
    # 7 h después: sólo los casos aún abiertos (en camino / incidencia).
    with get_db() as conn:
        despues = {c["shipment_id"] for c in ene.candidatos(conn, "principal", datetime.now(timezone.utc) + timedelta(hours=7))}
    check(despues == {"1002", "1009", "1010"}, sorted(despues))
    # Pasado el seguimiento máximo, un caso abierto deja de consultarse.
    with get_db() as conn:
        lejos = {c["shipment_id"] for c in ene.candidatos(conn, "principal", datetime.now(timezone.utc) + timedelta(days=90))}
    check("1002" not in lejos and "1010" not in lejos, sorted(lejos))

    # --- 5. Cola de reclamos ignora los casos de envío -----------------------------
    with get_db() as conn:
        conn.execute("UPDATE ml_devoluciones SET logistica_consultada_en=NULL WHERE origen='envio'")
    check(sync_devoluciones.encolar_refresco_logistico("principal") == 1, "sólo el reclamo 777 se encola")
    with get_db() as conn:
        check(conn.execute("SELECT COUNT(*) FROM ml_notificaciones WHERE resource LIKE '%envio-%'").fetchone()[0] == 0, "sin avisos envio-")
    procesados = []
    viejo = sync_devoluciones.procesar_reclamo
    sync_devoluciones.procesar_reclamo = lambda cuenta, claim: procesados.append(claim)
    try:
        sync_devoluciones.reprocesar_existentes()
    finally:
        sync_devoluciones.procesar_reclamo = viejo
    check(procesados == ["777"], procesados)

    # --- 6. API ---------------------------------------------------------------------
    app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="admin@test.mx", rol="admin", proveedor_id=None)
    client = TestClient(app)
    todos = client.get("/api/devoluciones", params={"estado_logistico": "todos", "devolucion_fisica": "todas"}).json()
    check(todos["total"] == 5, todos["total"])
    no_ent = client.get("/api/devoluciones", params={"estado_logistico": "todos", "devolucion_fisica": "todas", "tipo": "no_entregado"}).json()
    check(no_ent["total"] == 4 and all(i["origen"] == "envio" for i in no_ent["items"]), no_ent["total"])
    check(client.get("/api/devoluciones", params={"estado_logistico": "todos", "devolucion_fisica": "todas", "tipo": "reclamo"}).json()["total"] == 1, "tipo reclamo")
    al_vendedor = client.get("/api/devoluciones", params={"estado_logistico": "entregado_al_vendedor"}).json()
    check([i["claim_id"] for i in al_vendedor["items"]] == ["envio-1001"], "FULL no es 'Entregado al vendedor'")
    check({i["claim_id"] for i in client.get("/api/devoluciones").json()["items"]} == {"envio-1002"}, "default En camino")
    check(all(client.get("/api/devoluciones", params={"estado_logistico": "todos", "devolucion_fisica": "todas", "vencimiento": v}).json()["total"] == 0
              for v in ("hoy", "por_vencer", "vencido")),
          "los no entregados no tienen plazo")
    pack = client.get("/api/devoluciones/principal/envio-1002").json()
    check(pack["sku"] == "SKU-2A, SKU-2B" and pack["almacen"] == "CAUPLAS" and pack["numero_venta"] == "P2", pack)
    check(pack["mediacion"] is False and "raw_envio" not in pack and "raw_claim" not in pack, "sin crudos")
    check(pack["estado_logistico"] == "en_camino" and pack["fechas_envio"]["despachado"], pack["fechas_envio"])
    uno = client.get("/api/devoluciones/principal/envio-1001").json()
    check(uno["envios"][0]["seguimiento"] == "TRK1" and "SECRETA" not in str(uno), "detalle sin dirección")
    check(uno["numero_venta"] == "o1" and uno["sku"] == "SKU-1", uno["numero_venta"])

    # --- 7. Marcas internas sobreviven al refresco ---------------------------------
    check(client.patch("/api/devoluciones/principal/envio-1002", json={"revisado": True, "comentario": "Caja cerrada"}).status_code == 200, "patch")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 20 + b"IEND\xaeB`\x82"
    check(client.post("/api/devoluciones/principal/envio-1002/evidencias", files={"file": ("e.png", png, "image/png")}).status_code == 200, "evidencia")
    ships["1002"] = {**ships["1002"], "substatus": "returned", "status_history": {**H, "date_returned": "2026-11-25T10:00:00-04:00"}}
    llamadas.clear()
    check(ene.procesar_envio("principal", "1002", "o2a", "P2", "cross_docking") is True, "refresco")
    check(not any(p.startswith("/orders/") for p in llamadas), "la orden no se vuelve a pedir")
    tras = client.get("/api/devoluciones/principal/envio-1002").json()
    check(tras["revisado"] == 1 and len(tras["evidencias"]) == 1 and tras["estado_logistico"] == "entregado", tras["revisado"])
    check(tras["motivo"] == "Cancelada por el comprador en tránsito", "motivo conservado")
    check(tras["comentario"] == "Caja cerrada" and tras["completa"] is True,
          "comentario y estado Completa sobreviven al refresco del envío")

    # --- 8. Caminos de error (auditoría api-guardian) -----------------------------
    with get_db() as conn:
        for i in range(20, 26):
            conn.execute("""INSERT INTO ventas_ml (num_venta, num_venta_origen, cuenta_ml, estado, fecha_venta)
                VALUES (?,?, 'principal', 'Cancelada', '2026-11-20 10:00:00')""", (f"x{i}", f"x{i}"))
            conn.execute("""INSERT INTO envios_colecta (num_envio, num_envio_origen, num_venta_ml, logistic_type, cuenta_ml)
                VALUES (?,?,?, 'cross_docking', 'principal')""", (f"20{i}", f"20{i}", f"x{i}"))
        nuevos = {c["shipment_id"] for c in ene.candidatos(conn, "principal")}
    check(nuevos >= {f"20{i}" for i in range(20, 26)}, sorted(nuevos))

    # 8a. Token inválido: se corta el lote en el PRIMER envío (1 solo intento de refresh).
    def token_muerto(path, **kwargs):
        llamadas.append(path)
        raise ml_client.MLTokenInvalido("invalid_grant")
    ml_client.get_opcional = token_muerto
    llamadas.clear()
    r = ene.escanear("principal")
    check(r["cortado"] and r["errores"] == 1 and len(llamadas) == 1, (r, llamadas))
    with get_db() as conn:
        check(conn.execute("SELECT COUNT(*) FROM ml_envios_cancelados_consultados WHERE shipment_id LIKE '202%'").fetchone()[0] == 0,
              "un error de cuenta no castiga a los envíos")

    # 8b. Errores genéricos: se corta tras MAX_ERRORES_SEGUIDOS (p. ej. 401 que persiste tras refresh).
    def todo_falla(path, **kwargs):
        llamadas.append(path)
        raise ml_client.MLError("GET respondió 401")
    ml_client.get_opcional = todo_falla
    llamadas.clear()
    r = ene.escanear("principal")
    check(r["cortado"] and len(llamadas) == ene.MAX_ERRORES_SEGUIDOS, (r, llamadas))

    # 8c. Tras MAX_INTENTOS fallos, el envío se abandona (final=1); 404 y permiso negado al instante.
    for _ in range(ene.MAX_INTENTOS):
        ene._registrar_fallo("principal", "2023")
    ene._registrar_fallo("principal", "2024", definitivo=True)
    with get_db() as conn:
        estado = dict(conn.execute("""SELECT shipment_id, final FROM ml_envios_cancelados_consultados
            WHERE shipment_id IN ('2023','2024')""").fetchall())
    check(estado == {"2023": 1, "2024": 1}, estado)

    def no_existe(path, **kwargs):
        llamadas.append(path)
        return None if path.startswith("/shipments/") else fake_optional(path)
    ml_client.get_opcional = no_existe
    check(ene.procesar_envio("principal", "2025", "x25") is False, "404")
    with get_db() as conn:
        check(conn.execute("SELECT final FROM ml_envios_cancelados_consultados WHERE shipment_id='2025'").fetchone()[0] == 1, "404 definitivo")

    # 8d. Orden con order_items malformados: no rompe.
    def orden_rara(path, **kwargs):
        if path.startswith("/shipments/"):
            return {"id": 2022, "status": "not_delivered", "substatus": "returned", "status_history": H}
        return {"order_items": ["texto", {"item": "no-dict"}, None], "cancel_detail": "raro"}
    ml_client.get_opcional = orden_rara
    check(ene.procesar_envio("principal", "2022", "x22") is True, "orden malformada")
    ml_client.get_opcional = fake_optional

    # 8e. El reloj del escáner avanza aunque escanear lance una excepción inesperada.
    viejo_escanear = ene.escanear
    ene.escanear = lambda cuenta: (_ for _ in ()).throw(RuntimeError("database is locked"))
    try:
        try:
            sync_devoluciones.revisar_envios_no_entregados("principal")
        except RuntimeError:
            pass
        check(sync_devoluciones.revisar_envios_no_entregados("principal") is None, "no se repite cada 60 s")
    finally:
        ene.escanear = viejo_escanear

    # 8f. Lote cortado → la cuenta se pausa ~6 h (no 30 min).
    viejo_escanear = ene.escanear
    ene.escanear = lambda cuenta: {"casos": 0, "descartados": 0, "errores": 3, "cortado": True}
    try:
        with get_db() as conn:
            conn.execute("DELETE FROM ml_config WHERE clave='devoluciones_envios_ultima_revision'")
        sync_devoluciones.revisar_envios_no_entregados("principal")
        with get_db() as conn:
            siguiente = datetime.fromisoformat(conn.execute(
                "SELECT valor FROM ml_config WHERE clave='devoluciones_envios_ultima_revision'").fetchone()[0])
        check(siguiente - datetime.now(timezone.utc) > timedelta(hours=5), "pausa tras corte")
    finally:
        ene.escanear = viejo_escanear

    print(f"✅ envíos no entregados: {ok} verificaciones")
finally:
    ml_client.get, ml_client.get_opcional = old_get, old_optional
    app.dependency_overrides.clear()
    tmp.cleanup()
