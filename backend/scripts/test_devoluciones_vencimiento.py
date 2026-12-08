"""Fecha de vencimiento de Devoluciones (2026-12-08), sin red ni BD de producción.

Fija los hallazgos del diagnóstico (11 GET autorizados por Mario):
  H-A  /detail SÍ se pide a los reclamos returns v2 (sólo Claims v1 no lo ofrece).
  H-B  el due_date se guarda aunque el turno sea del comprador o del mediador.
  H-C  todo reclamo abierto se re-encola cada 6 h (una mediación cerrada no se queda "opened").
  H-D  la entrega del retorno al vendedor se guarda (un GET, sólo desde el corte);
       el plazo de revisión NO se muestra mientras DIAS_REVISION sea None.
  Orden: vencidos → por vencer → abiertos sin fecha → cerrados / No entregado.
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(tmp.name) / "test.db")
sys.path.insert(0, str(Path(__file__).parent.parent))

from fastapi.testclient import TestClient  # noqa: E402
from database import get_db  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as _router_dev  # noqa: E402
from datetime import datetime as _dt, timezone as _tz  # noqa: E402
# Estas pruebas usan casos de oct-nov: se desactiva el corte "borrón y cuenta nueva"
# (7-dic-2026). El corte tiene su propia prueba en test_devoluciones_vencimiento.py.
_router_dev.INICIO_VISIBLE = _dt(2000, 1, 1, tzinfo=_tz.utc)
from models import UserInfo  # noqa: E402
from routers.auth import require_admin  # noqa: E402
from services import logistica_devoluciones, ml_client, sync_devoluciones  # noqa: E402

FALLAS = []


def check(cond, msg):
    print(("✅ " if cond else "❌ ") + str(msg))
    if not cond:
        FALLAS.append(msg)


AHORA = datetime.now(timezone.utc)
iso = lambda dt: dt.isoformat()  # noqa: E731
SELLER_SIN_FECHA = [{"role": "respondent", "type": "seller",
                     "available_actions": [{"action": "send_message_to_mediator", "mandatory": False}]}]

CLAIMS = {
    # H-A: returns v2 abierto; la fecha sólo viene en /detail (turno del mediador).
    "301": {"id": 301, "type": "returns", "claim_version": 2.0, "status": "opened", "stage": "claim",
            "resource": "order", "resource_id": "o-301", "players": SELLER_SIN_FECHA},
    # returns v1 (2022): /detail responde 401 → no se pide.
    "302": {"id": 302, "type": "returns", "status": "opened", "stage": "claim",
            "resource": "order", "resource_id": "o-302", "players": SELLER_SIN_FECHA},
    # H-B: mediación sin acción del vendedor; turno del comprador.
    "303": {"id": 303, "type": "mediations", "claim_version": 2.0, "status": "opened", "stage": "dispute",
            "resource": "order", "resource_id": "o-303",
            "players": [{"role": "respondent", "type": "seller", "available_actions": []}]},
    # /detail con permiso negado: el reclamo se guarda igual, sin fecha.
    "304": {"id": 304, "type": "mediations", "claim_version": 2.0, "status": "opened", "stage": "dispute",
            "resource": "order", "resource_id": "o-304", "players": SELLER_SIN_FECHA},
    # Acción del vendedor con su propio plazo: gana y es de RELUVSA.
    "305": {"id": 305, "type": "mediations", "claim_version": 2.0, "status": "opened", "stage": "dispute",
            "resource": "order", "resource_id": "o-305",
            "players": [{"role": "respondent", "type": "seller", "available_actions": [
                {"action": "return_review_ok", "mandatory": True, "due_date": "2026-12-20T10:00:00.000-04:00"}]}]},
    # Cerrado con retorno entregado al vendedor después del corte (el ejemplo de Gaby).
    "306": {"id": 306, "type": "returns", "claim_version": 2.0, "status": "closed", "stage": "dispute",
            "resource": "order", "resource_id": "o-306", "players": []},
    # Igual, pero el retorno se movió ANTES del corte: no se consulta el envío.
    "307": {"id": 307, "type": "returns", "claim_version": 2.0, "status": "closed", "stage": "dispute",
            "resource": "order", "resource_id": "o-307", "players": []},
}
DETAIL = {
    "301": {"due_date": "2026-12-16T22:10:00.000-04:00", "action_responsible": "mediator", "title": "Devolución en revisión"},
    "303": {"due_date": "2026-12-16T22:03:00.000-04:00", "action_responsible": "complainant",
            "title": "Reclamo con devolución habilitada", "problem": "Faltan partes", "description": "texto libre"},
    "305": {"due_date": None, "action_responsible": "seller"},
    "306": {"due_date": None, "action_responsible": None, "title": "Devolución finalizada con reembolso al comprador"},
    "307": {"due_date": None},
}


def _retorno(cid, last_updated, entregado=True):
    return {"id": int(cid) * 10, "status": "delivered" if entregado else "shipped", "last_updated": last_updated,
            "shipments": [{"shipment_id": int(cid) * 100, "type": "return",
                           "status": "delivered" if entregado else "shipped",
                           "destination": {"name": "seller_address"}}]}


RETURNS = {cid: _retorno(cid, "2026-12-01T00:00:00.000Z", entregado=False) for cid in ("301", "302", "303", "304", "305")}
RETURNS["306"] = _retorno("306", "2026-12-04T02:51:05.755+00:00")
RETURNS["307"] = _retorno("307", "2026-11-01T00:00:00.000+00:00")
LLAMADAS = []


def fake_get(path, **kwargs):
    LLAMADAS.append(path)
    return CLAIMS[path.rsplit("/", 1)[-1]]


def fake_optional(path, **kwargs):
    LLAMADAS.append(path)
    partes = path.strip("/").split("/")
    if path.endswith("/detail"):
        cid = partes[-2]
        if cid == "304":
            raise ml_client.MLRecursoNoAutorizado("401 permiso negado")
        return DETAIL.get(cid)
    if path.endswith("/returns"):
        return RETURNS.get(partes[-2])
    if path.startswith("/shipments/"):
        return {"status_history": {"date_delivered": "2026-11-30T12:17:00.000-04:00"}}
    if path.endswith(("/status_history", "/status-history")):
        return []
    return None


old_get, old_optional = ml_client.get, ml_client.get_opcional
ml_client.get, ml_client.get_opcional = fake_get, fake_optional
try:
    for cid in CLAIMS:
        sync_devoluciones.procesar_reclamo("principal", cid)
    with get_db() as conn:
        rows = {r["claim_id"]: dict(r) for r in conn.execute("SELECT * FROM ml_devoluciones")}

    # --- H-A -------------------------------------------------------------------------
    check("/post-purchase/v1/claims/301/detail" in LLAMADAS, "H-A: returns v2 SÍ pide /detail")
    check(rows["301"]["fecha_limite"] == "2026-12-17T02:10:00+00:00" and rows["301"]["vencimiento_responsable"] == "mediador",
          f"H-A: returns v2 guarda la fecha del /detail y el turno del mediador ({rows['301']['fecha_limite']})")
    check("/post-purchase/v1/claims/302/detail" not in LLAMADAS and rows["302"]["fecha_limite"] is None,
          "H-A: Claims v1 (returns sin versión 2) NO pide /detail")
    # --- H-B -------------------------------------------------------------------------
    check(rows["303"]["fecha_limite"] == "2026-12-17T02:03:00+00:00" and rows["303"]["vencimiento_responsable"] == "comprador",
          "H-B: el due_date con turno del COMPRADOR se guarda (antes se tiraba)")
    check(rows["303"]["accion_pendiente"] is None, "H-B: sin acción del vendedor no se inventa una")
    detalle = json.loads(rows["303"]["raw_detail"])
    check(set(detalle) == {"due_date", "action_responsible", "title", "problem"} and "description" not in detalle,
          "raw_detail guarda sólo la allowlist (sin textos libres)")
    check(rows["304"]["fecha_limite"] is None and rows["304"]["estado_ml"] == "opened",
          "/detail con permiso negado: el reclamo se guarda igual, sin fecha")
    check(rows["305"]["fecha_limite"] == "2026-12-20T14:00:00+00:00" and rows["305"]["vencimiento_responsable"] == "reluvsa",
          "la acción del vendedor con plazo propio gana y es de RELUVSA")
    check(rows["306"]["fecha_limite"] is None, "reclamo cerrado: sin fecha de respuesta")
    # --- H-D -------------------------------------------------------------------------
    check(rows["306"]["retorno_entregado_en"] == "2026-11-30T16:17:00+00:00",
          "H-D: se guarda la entrega del retorno al vendedor (date_delivered del envío de regreso)")
    check("/shipments/30700" not in LLAMADAS and rows["307"]["retorno_entregado_en"] is None,
          "H-D: retorno movido antes del corte → no se consulta el envío")
    antes = LLAMADAS.count("/shipments/30600")
    sync_devoluciones.procesar_reclamo("principal", "306")
    with get_db() as conn:
        sigue = conn.execute("SELECT retorno_entregado_en FROM ml_devoluciones WHERE claim_id='306'").fetchone()[0]
    check(LLAMADAS.count("/shipments/30600") == antes == 1 and sigue,
          "H-D: el envío de regreso se consulta UNA vez y la fecha no se borra al reprocesar")
    check(not any(p.startswith(("/shipments/301", "/shipments/302")) for p in LLAMADAS),
          "H-D: retornos que no se han entregado no consultan el envío")

    # --- H-C -------------------------------------------------------------------------
    with get_db() as conn:
        conn.execute("INSERT INTO ml_config (clave, valor) VALUES ('seller_id', 'seller-1')")
        hace7 = iso(AHORA - timedelta(hours=7))
        conn.execute("UPDATE ml_devoluciones SET logistica_consultada_en=?", (hace7,))
        conn.execute("DELETE FROM ml_notificaciones")
    sync_devoluciones.encolar_refresco_logistico("principal")
    with get_db() as conn:
        encolados = {r[0].rsplit("/", 1)[-1] for r in conn.execute(
            "SELECT resource FROM ml_notificaciones WHERE topic='post_purchase' AND procesada=0")}
    check({"301", "303", "304", "305"} <= encolados,
          "H-C: los reclamos ABIERTOS se re-encolan a las 6 h aunque su retorno no se mueva")
    check("306" not in encolados and "307" not in encolados,
          "H-C: un cerrado con retorno entregado NO se re-encola")

    # --- Vencimiento calculado ---------------------------------------------------------
    calc = logistica_devoluciones.calcular_vencimiento
    check(calc("reclamo", "closed", None, None, "2026-11-30T16:17:00+00:00")["vencimiento"] is None,
          "H-D: con DIAS_REVISION=None el plazo de revisión NO se muestra (no se inventa)")
    rev = calc("reclamo", "closed", None, None, "2026-11-30T16:17:00+00:00", dias_revision=3)
    check(rev == {"vencimiento": "2026-12-03T16:17:00+00:00", "vencimiento_tipo": "revision",
                  "vencimiento_responsable": "reluvsa"}, f"plazo de revisión = entrega + N días ({rev})")
    ambos = calc("reclamo", "opened", "2026-12-10T00:00:00+00:00", "comprador", "2026-11-30T16:17:00+00:00", dias_revision=3)
    check(ambos["vencimiento_tipo"] == "revision", "con dos plazos gana el más cercano")
    check(calc("reclamo", "closed", "2026-12-10T00:00:00+00:00", "reluvsa", None)["vencimiento"] is None,
          "una fecha vieja de un reclamo ya cerrado no cuenta como vencimiento")
    check(calc("envio", None, None, None, None)["vencimiento"] is None, "No entregado: sin plazo")

    # --- Orden y filtro en la API ------------------------------------------------------
    with get_db() as conn:
        conn.execute("DELETE FROM ml_devoluciones")
        casos = [
            ("lejano", "opened", iso(AHORA + timedelta(days=9)), "reluvsa", "reclamo"),
            ("cerrado", "closed", None, None, "reclamo"),
            ("vencido", "opened", iso(AHORA - timedelta(hours=3)), "reluvsa", "reclamo"),
            ("sin_fecha", "opened", None, None, "reclamo"),
            ("envio-1", None, None, None, "envio"),
            ("cercano", "opened", iso(AHORA + timedelta(hours=20)), "comprador", "reclamo"),
            ("muy_vencido", "opened", iso(AHORA - timedelta(days=2)), "mediador", "reclamo"),
        ]
        for cid, estado, fecha, quien, origen in casos:
            conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, origen, estado_ml, fecha_limite,
                vencimiento_responsable, raw_claim, raw_return, creado_ml)
                VALUES ('principal', ?, ?, ?, ?, ?, ?, ?, '2026-12-01T00:00:00+00:00')""",
                (cid, origen, estado, fecha, quien, json.dumps({"status": estado}) if origen == "reclamo" else None,
                 json.dumps(_retorno("1", "2026-12-01T00:00:00Z", entregado=False)) if origen == "reclamo" else None))
    app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="admin@test.mx", rol="admin", proveedor_id=None)
    client = TestClient(app)
    todos = client.get("/api/devoluciones", params={"estado_logistico": "todos", "devolucion_fisica": "todas"}).json()
    orden = [i["claim_id"] for i in todos["items"]]
    check(orden[:5] == ["muy_vencido", "vencido", "cercano", "lejano", "sin_fecha"] and set(orden[5:]) == {"cerrado", "envio-1"},
          f"orden: vencidos → por vencer (cercano a lejano) → abiertos sin fecha → cerrados/No entregado ({orden})")
    item = next(i for i in todos["items"] if i["claim_id"] == "cercano")
    check(item["vencimiento_tipo"] == "respuesta" and item["vencimiento_responsable"] == "comprador" and "raw_detail" not in item,
          "la API expone vencimiento, tipo y responsable (sin el detail crudo)")
    venc = lambda v: [i["claim_id"] for i in client.get("/api/devoluciones", params={  # noqa: E731
        "estado_logistico": "todos", "devolucion_fisica": "todas", "vencimiento": v}).json()["items"]]
    check(venc("vencido") == ["muy_vencido", "vencido"], "filtro Vencidos usa la fecha de vencimiento")
    check(venc("24") == ["cercano"], "filtro Próximas 24 horas")
    check(set(venc("sin_fecha")) == {"sin_fecha", "cerrado"}, "filtro Sin fecha: reclamos sin vencimiento (no los No entregado)")

    # --- Exportar Excel -----------------------------------------------------------------
    import inspect
    from io import BytesIO
    from openpyxl import load_workbook
    from routers import devoluciones as router_dev
    check(not inspect.iscoroutinefunction(router_dev.exportar_excel),
          "export.xlsx es `def` (no traba el event loop del portal)")
    params = {"estado_logistico": "todos", "devolucion_fisica": "todas"}
    resp = client.get("/api/devoluciones/export.xlsx", params=params)
    check(resp.status_code == 200 and "spreadsheetml" in resp.headers["content-type"]
          and "attachment" in resp.headers["content-disposition"], "export.xlsx responde un archivo de Excel")
    hoja = load_workbook(BytesIO(resp.content)).active
    filas = list(hoja.iter_rows(values_only=True))
    check(list(filas[0]) == router_dev.COLUMNAS_EXCEL, "encabezados del Excel")
    ids = [f[3] for f in filas[1:]]
    listado = [i.get("shipment_id") if i["origen"] == "envio" else i["claim_id"]
               for i in client.get("/api/devoluciones", params=params).json()["items"]]
    check(ids == listado, f"el Excel trae los MISMOS casos en el MISMO orden que la tabla ({ids})")
    fila = dict(zip(filas[0], next(f for f in filas[1:] if f[3] == "cercano")))
    check(isinstance(fila["Fecha de vencimiento"], datetime) and fila["Quién debe actuar"] == "Turno del comprador"
          and fila["Plazo"].startswith("Vence en"), f"vencimiento como fecha real de Excel + plazo + responsable ({fila})")
    cerrado = dict(zip(filas[0], next(f for f in filas[1:] if f[3] == "cerrado")))
    check(cerrado["Fecha de vencimiento"] is None and cerrado["Plazo"] == "Cerrado: sin acción pendiente", "cerrado sin plazo")
    # --- Corte "borrón y cuenta nueva": sólo casos iniciados desde el 7-dic-2026 ---------
    corte_real = _dt(2026, 12, 7, 6, 0, tzinfo=_tz.utc)
    with get_db() as conn:
        for cid, creado in (("previo", "2026-12-06T23:59:00.000-06:00"), ("justo", "2026-12-07T00:00:00.000-06:00"),
                            ("sin_inicio", None)):
            conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, origen, estado_ml, creado_ml, raw_claim)
                VALUES ('principal', ?, 'reclamo', 'opened', ?, '{"status": "opened"}')""", (cid, creado))
    _router_dev.INICIO_VISIBLE = corte_real
    try:
        visibles = {i["claim_id"] for i in client.get("/api/devoluciones", params=params).json()["items"]}
        excel = load_workbook(BytesIO(client.get("/api/devoluciones/export.xlsx", params=params).content)).active
        en_excel = {f[3] for f in excel.iter_rows(min_row=2, values_only=True)}
    finally:
        _router_dev.INICIO_VISIBLE = _dt(2000, 1, 1, tzinfo=_tz.utc)
    check("justo" in visibles and "previo" not in visibles,
          "corte 7-dic: se ve el iniciado a medianoche de Monterrey; el de las 23:59 del 6-dic no")
    check("sin_inicio" in visibles, "corte 7-dic: un caso sin fecha de inicio se MUESTRA (ante la duda)")
    check(en_excel == visibles, "corte 7-dic: el Excel usa el mismo universo que la tabla")
    with get_db() as conn:
        check(conn.execute("SELECT COUNT(*) FROM ml_devoluciones WHERE claim_id='previo'").fetchone()[0] == 1,
              "corte 7-dic: el caso anterior se OCULTA, no se borra")
        conn.execute("DELETE FROM ml_devoluciones WHERE claim_id IN ('previo', 'justo', 'sin_inicio')")
    filtrado = load_workbook(BytesIO(client.get("/api/devoluciones/export.xlsx",
                             params={**params, "vencimiento": "vencido"}).content)).active
    check([f[3] for f in filtrado.iter_rows(min_row=2, values_only=True)] == ["muy_vencido", "vencido"],
          "el Excel respeta los filtros (Vencidos)")
finally:
    ml_client.get, ml_client.get_opcional = old_get, old_optional
    app.dependency_overrides.clear()
    tmp.cleanup()

if FALLAS:
    print(f"\n❌ {len(FALLAS)} verificaciones fallaron")
    sys.exit(1)
print("\n✅ fecha de vencimiento: todas las verificaciones pasaron")
