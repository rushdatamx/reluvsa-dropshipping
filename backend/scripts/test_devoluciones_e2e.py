"""Flujo postventa y API interna sin red ni base de producción."""
import os
import sys
import tempfile
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(tmp.name) / "test.db")
sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402
from jose import jwt  # noqa: E402
from openpyxl import Workbook  # noqa: E402
from database import get_db, _migrar_columnas_mediacion  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as _router_dev  # noqa: E402
from datetime import datetime as _dt, timezone as _tz  # noqa: E402
# Estas pruebas usan casos de oct-nov: se desactiva el corte "borrón y cuenta nueva"
# (7-dic-2026). El corte tiene su propia prueba en test_devoluciones_vencimiento.py.
_router_dev.INICIO_VISIBLE = _dt(2000, 1, 1, tzinfo=_tz.utc)
from models import UserInfo  # noqa: E402
from routers.auth import ALGORITHM, SECRET_KEY, require_admin  # noqa: E402
from services import ml_client, sync_devoluciones, sync_ml  # noqa: E402
from services.parser_albaran import parse_albaran  # noqa: E402

with get_db() as conn:
    conn.execute("INSERT INTO ml_config (clave, valor) VALUES ('seller_id', 'seller-1')")
    conn.execute("""INSERT INTO ventas_ml
        (num_venta, num_venta_origen, cuenta_ml, sku, deposito, pack_id)
        VALUES ('order-1','order-1','principal','SKU-1','KIM','pack-1')""")
    conn.execute("""INSERT INTO ventas_ml
        (num_venta, num_venta_origen, cuenta_ml, sku, deposito, pack_id)
        VALUES ('secundaria::order-1','order-1','secundaria','WRONG','AG','pack-1')""")
    for resource in ("/post-purchase/v1/claims/101", "/post-purchase/v1/claims/101",
                     "/post-purchase/v1/claims/102", "/post-purchase/v1/claims/103"):
        conn.execute("""INSERT INTO ml_notificaciones
            (topic, resource, recibido_en, cuenta_ml) VALUES ('post_purchase', ?, '2026-10-16', 'principal')""", (resource,))

claims = {
    "101": {"id": 101, "resource": "order", "resource_id": "order-1", "status": "opened", "stage": "dispute",
            "type": "return", "reason_id": "PDD1", "claimed_quantity": 2,
            "last_updated": "2026-10-16T12:00:00+00:00",
            "players": [{"role": "respondent", "type": "seller", "available_actions": [
                {"action": "review", "mandatory": True, "due_date": "2026-10-17T12:00:00+00:00"}]}]},
    "102": {"id": 102, "resource": "order", "resource_id": "order-1", "status": "opened", "type": "mediations"},
    "103": {"id": 103, "resource": "order", "resource_id": "missing", "status": "opened", "type": "return"},
    "104": {"id": 104, "resource": "order", "resource_id": "order-1", "status": "closed", "type": "returns"},
}
search_params = []
optional_paths = []
fail = {"status": "403"}
old_get, old_optional = ml_client.get, ml_client.get_opcional


def fake_get(path, **kwargs):
    if path == "/post-purchase/v1/claims/search":
        search_params.append(kwargs.get("params") or {})
        return {"data": [], "paging": {"total": 0}}
    if path.endswith("/103") and fail["status"]:
        raise ml_client.MLError("GET falló " + fail["status"])
    if path.startswith("/orders/"):
        return {"order_items": [{"item": {"seller_sku": "SKU-1", "title": "Uno"}, "quantity": 1},
                                {"item": {"seller_sku": "SKU-2", "title": "Dos"}, "quantity": 2}]}
    return claims[path.rsplit("/", 1)[-1]]


def fake_optional(path, **kwargs):
    if path.endswith(("/status_history", "/status-history")):
        return []
    optional_paths.append(path)
    if path.endswith("/detail"):
        return {"due_date": "2026-10-17T12:00:00+00:00", "action_responsible": "seller" if "/101/" in path else "mediator"}
    if "/reasons/" in path:
        return {"detail": "Producto dañado"}
    if path.endswith("/returns"):
        return {"id": 55, "status": "in_progress"} if "/101/" in path else None
    if path.startswith("/orders/"):
        return fake_get(path)
    return None


ml_client.get, ml_client.get_opcional = fake_get, fake_optional
try:
    result = sync_devoluciones.procesar_pendientes()
    assert result == {"procesados": 2, "errores": 1}, result
    assert not any(path.endswith("/102/detail") for path in optional_paths)
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ml_devoluciones").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM ml_postventa_sin_devolucion").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM ml_notificaciones WHERE procesada=0").fetchone()[0] == 1
    fail["status"] = "429"
    sync_devoluciones._retry_at.clear()  # simula que transcurrió el backoff
    assert sync_devoluciones.procesar_pendientes()["errores"] == 1
    fail["status"] = None
    sync_devoluciones._retry_at.clear()  # simula que transcurrió el backoff
    assert sync_devoluciones.procesar_pendientes()["procesados"] == 1
    app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="admin@test.mx", rol="admin", proveedor_id=None)
    client = TestClient(app)
    listing = client.get("/api/devoluciones?estado_logistico=todos").json()
    assert [i["claim_id"] for i in listing["items"]] == ["101", "103"]
    first = listing["items"][0]
    assert first["sku"] == "SKU-1" and first["unidades_reclamadas"] == 2
    assert first["mediacion"] is True and first["cuenta_ml"] == "principal"
    assert len(first["productos"]) == 2 and first["fecha_limite"]
    assert listing["items"][1]["sku"] == "SKU-1, SKU-2" and listing["items"][1]["almacen"] == "No informado por ML"
    assert client.get("/api/devoluciones", params={"mediacion": "true", "estado_logistico": "todos"}).json()["total"] == 1
    assert client.get("/api/devoluciones", params={"almacen": "KIM", "estado_logistico": "todos"}).json()["total"] == 1
    changed = client.patch("/api/devoluciones/principal/101", json={"revisado": True}).json()
    assert changed["mediacion"] and changed["revisado"] and changed["seguimiento_usuario"] == "admin@test.mx"
    assert client.patch("/api/devoluciones/principal/101", json={"mediacion": False}).status_code == 422
    assert client.patch("/api/devoluciones/principal/101", json={"comentario": "Pieza revisada"}).status_code == 200
    sync_devoluciones.procesar_reclamo("principal", "101")
    tras_sync = client.get("/api/devoluciones/principal/101").json()
    assert tras_sync["revisado"] == 1
    # El comentario (Devolución completa, 2026-12-16) también sobrevive a la resincronización.
    assert tras_sync["comentario"] == "Pieza revisada" and tras_sync["comentario_usuario"] == "admin@test.mx"
    assert sync_devoluciones.procesar_reclamo("principal", "104") is True
    assert not any(path.endswith("/104/detail") for path in optional_paths)
    bad = client.post("/api/devoluciones/principal/101/evidencias", files={"file": ("bad.jpg", b"bad", "image/jpeg")})
    assert bad.status_code == 400
    good = client.post("/api/devoluciones/principal/101/evidencias", files={"file": ("photo.jpg", b"\xff\xd8\xffabc\xff\xd9", "image/jpeg")})
    assert good.status_code == 200, good.text
    fid = client.get("/api/devoluciones/principal/101").json()["evidencias"][0]["id"]
    assert client.get(f"/api/devoluciones/principal/101/evidencias/{fid}").status_code == 200
    huge = client.post("/api/devoluciones/principal/101/evidencias",
                       files={"file": ("huge.pdf", b"%PDF-" + b"x" * (10 * 1024 * 1024), "application/pdf")})
    assert huge.status_code == 413
    with get_db() as conn:
        for n in range(9):
            conn.execute("""INSERT INTO ml_devolucion_archivos
                (cuenta_ml,claim_id,nombre_original,nombre_servidor,tipo,tamano,usuario,creado_en)
                VALUES ('principal','101','x.pdf',?,'application/pdf',1,'admin@test.mx','2026-10-16')""", (f"test-{n}.pdf",))
    assert client.post("/api/devoluciones/principal/101/evidencias",
                       files={"file": ("last.pdf", b"%PDF-abc%%EOF", "application/pdf")}).status_code == 400
    app.dependency_overrides.clear()
    assert TestClient(app).get("/api/devoluciones").status_code in (401, 403)
    token = jwt.encode({"sub": "2", "email": "proveedor@test.mx", "rol": "proveedor",
                        "proveedor_id": 1,
                        "exp": __import__('datetime').datetime.now(__import__('datetime').timezone.utc) +
                        __import__('datetime').timedelta(hours=1)}, SECRET_KEY, algorithm=ALGORITHM)
    assert TestClient(app).get("/api/devoluciones", headers={"Authorization": f"Bearer {token}"}).status_code == 403
    with get_db() as conn:
        conn.execute("""INSERT INTO ml_notificaciones (topic, resource, recibido_en, cuenta_ml)
            VALUES ('post_purchase','/post-purchase/v1/claims/104','2026-10-16','principal')""")
    sync_ml._finalizar(0, __import__('datetime').datetime.utcnow(),
                      {"ordenes_vistas": 0, "ventas_upsert": 0, "envios_upsert": 0, "errores": 0}, "principal")
    with get_db() as conn:
        assert conn.execute("SELECT procesada FROM ml_notificaciones WHERE resource LIKE '%104'").fetchone()[0] == 0
    book = Workbook()
    book.active.append(["# de venta", "# de albarán", "Fecha de albarán"])
    book.active.append(["order-1", "ALB-1", __import__('datetime').date(2026, 10, 15)])
    excel = Path(tmp.name) / "con_fecha.xlsx"
    book.save(excel)
    assert parse_albaran(excel)["ambiguos"] == 1
    book = Workbook()
    book.active.append(["# de venta", "# de albarán"])
    book.active.append(["order-1", "ALB-2"])
    excel = Path(tmp.name) / "sin_fecha.xlsx"
    book.save(excel)
    assert parse_albaran(excel)["ambiguos"] == 1
    with get_db() as conn:
        row = conn.execute("SELECT albaran, fecha_albaran FROM ventas_ml WHERE num_venta='order-1'").fetchone()
        assert row["albaran"] is None and row["fecha_albaran"] is None
        other = conn.execute("SELECT albaran, fecha_albaran FROM ventas_ml WHERE cuenta_ml='secundaria'").fetchone()
        assert other["albaran"] is None and other["fecha_albaran"] is None
    book = Workbook()
    book.active.append(["# de venta", "# de albarán", "Fecha de albarán"])
    book.active.append(["pack-1", "ALB-3", __import__('datetime').date(2026, 10, 16)])
    excel = Path(tmp.name) / "carrito.xlsx"
    book.save(excel)
    assert parse_albaran(excel)["ambiguos"] == 1
    with get_db() as conn:
        own = conn.execute("SELECT albaran, fecha_albaran FROM ventas_ml WHERE num_venta='order-1'").fetchone()
        other = conn.execute("SELECT albaran, fecha_albaran FROM ventas_ml WHERE cuenta_ml='secundaria'").fetchone()
        assert own["albaran"] is None and own["fecha_albaran"] is None
        assert other["albaran"] is None and other["fecha_albaran"] is None
    assert sync_devoluciones.reconciliar("principal") == 0
    rango = next(p["range"] for p in search_params if "range" in p)
    assert ",before:" in rango and ".000+00:00" in rango
    rango_params = next(p for p in search_params if "range" in p)
    assert rango_params["type"] == "returns"
    # El iniciador del reclamo y quien lo cerró no determinan la mediación.
    history = []
    def historial(path, **kwargs):
        return history
    ml_client.get_opcional = historial
    players = {"players": [{"role": "respondent", "type": "seller"}, {"role": "complainant", "type": "buyer"}]}
    def apertura(actor, fecha):
        return {"stage": "dispute", "status": "opened", "date": fecha, "change_by": actor}
    for role, expected in (("respondent", "reluvsa"), ("complainant", "cliente"), ("mediator", "mercado_libre"), ("unknown", "no_identificado")):
        history[:] = [apertura(role, "2026-10-10T10:00:00Z")]
        assert sync_devoluciones.actualizar_historial("principal", "101", players) == expected
    history[:] = [apertura("respondent", "2026-10-10T10:00:00Z"), apertura("complainant", "2026-10-10T09:00:00-04:00")]
    assert sync_devoluciones.actualizar_historial("principal", "101", players) == "cliente"
    history.append(apertura("unknown", "2026-10-11T10:00:00Z"))
    assert sync_devoluciones.actualizar_historial("principal", "101", players) == "no_identificado"
    history[:] = [apertura("respondent", "invalid")]
    assert sync_devoluciones.actualizar_historial("principal", "101", players) == "no_identificado"
    history[:] = [apertura("respondent", "2026-10-10T10:00:00Z"), apertura("complainant", "2026-10-10T10:00:00Z")]
    assert sync_devoluciones.actualizar_historial("principal", "101", players) == "no_identificado"
    assert sync_devoluciones.actualizar_historial("principal", "101", {"players": None}) == "no_identificado"
    history[:] = []
    assert sync_devoluciones.actualizar_historial("principal", "101", players) is None
    history[:] = [apertura("respondent", "2026-10-10T10:00:00Z")]
    assert sync_devoluciones.actualizar_historial("principal", "101", players) == "reluvsa"
    def failing_history(*args, **kwargs):
        raise ml_client.MLError("GET respondió 429")
    ml_client.get_opcional = failing_history
    try:
        sync_devoluciones.actualizar_historial("principal", "101", players)
        raise AssertionError("Un error del historial debe permitir reintento")
    except ml_client.MLError:
        pass
    with get_db() as conn:
        row = conn.execute("SELECT mediacion_iniciada_por, revisado FROM ml_devoluciones WHERE cuenta_ml='principal' AND claim_id='101'").fetchone()
        assert row["mediacion_iniciada_por"] == "reluvsa" and row["revisado"] == 1
    import sqlite3
    legacy = sqlite3.connect(":memory:")
    legacy.execute("CREATE TABLE ml_devoluciones (cuenta_ml TEXT, claim_id TEXT, revisado INTEGER)")
    legacy.execute("INSERT INTO ml_devoluciones VALUES ('principal','1',1)")
    _migrar_columnas_mediacion(legacy.cursor())
    _migrar_columnas_mediacion(legacy.cursor())
    assert legacy.execute("SELECT revisado, mediacion_iniciada_por FROM ml_devoluciones").fetchone() == (1, None)
    legacy.close()
    # Un fallo de historial persiste el caso pero conserva el aviso para reintento.
    def history_failure(path, **kwargs):
        if path.endswith("/status_history"):
            raise ml_client.MLError("GET respondió 403")
        return fake_optional(path, **kwargs)
    ml_client.get_opcional = history_failure
    with get_db() as conn:
        conn.execute("UPDATE ml_notificaciones SET procesada=1")
        conn.execute("INSERT INTO ml_notificaciones(topic,resource,recibido_en,procesada,cuenta_ml) VALUES ('post_purchase','/post-purchase/v1/claims/101','now',0,'principal')")
    sync_devoluciones._retry_at.clear()
    assert sync_devoluciones.procesar_pendientes()["errores"] == 1
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ml_notificaciones WHERE procesada=0").fetchone()[0] == 1
    sync_devoluciones._retry_at.clear()
    ml_client.get_opcional = fake_optional
    assert sync_devoluciones.procesar_pendientes()["procesados"] == 1
    # H1 (2026-12-04): cancel_sale no tiene devolución → NO se pide /returns, queda como
    # sin devolución y el aviso se confirma (antes: 401 → refresh → reintento eterno).
    returns_pedidos = []
    claims["201"] = {"id": 201, "resource": "shipment", "resource_id": 48379179527, "status": "closed",
                     "type": "cancel_sale", "stage": "none", "last_updated": "2026-11-13T13:45:10.000-04:00",
                     "players": [{"role": "complainant", "type": "sender"}, {"role": "respondent", "type": "receiver"}]}
    claims["202"] = {"id": 202, "resource": "order", "resource_id": "order-1", "status": "closed",
                     "type": "mediations", "last_updated": "2026-11-13T13:45:10.000-04:00"}
    def opcional_h1(path, **kwargs):
        if path.endswith("/returns"):
            returns_pedidos.append(path)
            if "/202/" in path:
                raise ml_client.MLRecursoNoAutorizado("GET respondió 401 (permiso negado sobre el recurso)")
        return fake_optional(path, **kwargs)
    ml_client.get_opcional = opcional_h1
    with get_db() as conn:
        conn.execute("UPDATE ml_notificaciones SET procesada=1")
        for cid in ("201", "202"):
            conn.execute("INSERT INTO ml_notificaciones(topic,resource,recibido_en,procesada,cuenta_ml) VALUES ('post_purchase',?, 'now',0,'principal')",
                         (f"/post-purchase/v1/claims/{cid}",))
    sync_devoluciones._retry_at.clear()
    assert sync_devoluciones.procesar_pendientes() == {"procesados": 2, "errores": 0}
    assert not any("/201/" in p for p in returns_pedidos), returns_pedidos
    with get_db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ml_notificaciones WHERE procesada=0").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM ml_postventa_sin_devolucion WHERE claim_id IN ('201','202')").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM ml_devoluciones WHERE claim_id IN ('201','202')").fetchone()[0] == 0
    # Un raw_return previo NO se pierde si después ML niega el permiso: se reintenta.
    def opcional_niega(path, **kwargs):
        if path.endswith("/returns"):
            raise ml_client.MLRecursoNoAutorizado("401")
        return fake_optional(path, **kwargs)
    ml_client.get_opcional = opcional_niega
    with get_db() as conn:
        previo = conn.execute("SELECT raw_return FROM ml_devoluciones WHERE claim_id='101'").fetchone()[0]
    assert previo
    try:
        sync_devoluciones.procesar_reclamo("principal", "101")
        raise AssertionError("Debe conservar el raw_return previo y reintentar")
    except ml_client.MLError:
        pass
    with get_db() as conn:
        assert conn.execute("SELECT raw_return FROM ml_devoluciones WHERE claim_id='101'").fetchone()[0] == previo
    ml_client.get_opcional = fake_optional
    print("✅ H1: cancel_sale sin /returns, permiso negado no reintenta para siempre, raw_return previo protegido")
    print("✅ historial: actores, zonas horarias, reaperturas, desconocidos, fechas inválidas, empates y conservación ante errores")
    print("✅ postventa: duplicados, reintento 403/429, reclamo sin devolución, cruce exacto, SKU múltiples, plazo, filtros, marcas, evidencia y permisos")
finally:
    ml_client.get, ml_client.get_opcional = old_get, old_optional
    app.dependency_overrides.clear()
    tmp.cleanup()
