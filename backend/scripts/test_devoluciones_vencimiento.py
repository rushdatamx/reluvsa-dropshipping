"""Fecha de vencimiento de Devoluciones (2026-12-08), sin red ni BD de producción.

Fija los hallazgos del diagnóstico (11 GET autorizados por Mario):
  H-A  /detail SÍ se pide a los reclamos returns v2 (sólo Claims v1 no lo ofrece).
  H-B  el due_date se guarda aunque el turno sea del comprador o del mediador.
  H-C  todo reclamo abierto se re-encola cada 6 h (una mediación cerrada no se queda "opened").
  H-D  la entrega del retorno al vendedor se guarda (un GET, sólo desde el corte).
Desde 2026-12-31: el vencimiento es el plazo NUESTRO, con el due_date de return_review_ok
que ML manda en el reclamo CERRADO; se conserva cuando ML retira la acción.
  Orden: vencidos → por vencer → abiertos en turno ajeno → revisados / cerrados / No entregado.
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

    # --- Plazo de revisión que manda ML (2026-12-31) --------------------------------------
    calc = logistica_devoluciones.calcular_vencimiento
    limite_de = logistica_devoluciones.limite_revision

    def cerrado_con(due, last, accion="return_review_ok", role="respondent", tipo="seller", status="closed"):
        acciones = [{"action": "return_review_fail", "mandatory": False, "due_date": None}]
        if due:
            acciones.append({"action": accion, "mandatory": True, "due_date": due})
        return {"id": 308, "type": "mediations", "claim_version": 2.0, "status": status, "stage": "dispute",
                "resource": "order", "resource_id": "o-308", "last_updated": last,
                "players": [{"role": role, "type": tipo, "available_actions": acciones}]}

    D1, D1_UTC = "2027-01-06T22:02:00.000-04:00", "2027-01-07T02:02:00+00:00"
    check(limite_de(cerrado_con(D1, None)) == D1_UTC, "cerrado con return_review_ok: fecha exacta de ML")
    check(limite_de(cerrado_con(D1, None, accion="return_review_unified_ok")) == D1_UTC, "también return_review_unified_ok")
    check(limite_de(cerrado_con(D1, None, role="complainant", tipo="buyer")) is None, "acción del comprador: no es nuestro plazo")
    check(limite_de(cerrado_con(D1, None, accion="recontact")) is None, "recontact no es el plazo de revisión")
    check(limite_de(cerrado_con(D1, None, status="opened")) is None, "reclamo abierto: no aplica el plazo de revisión")
    check([limite_de(x) for x in (None, "", "no json", "[]", cerrado_con("basura", None))] == [None] * 5, "datos raros → sin fecha, sin error")

    def sincroniza(claim):
        CLAIMS["308"] = claim
        sync_devoluciones.procesar_reclamo("principal", "308")
        with get_db() as conn:
            r = conn.execute("""SELECT revision_fecha_limite, revision_atendida_en, estado_ml, fecha_limite,
                vencimiento_responsable FROM ml_devoluciones WHERE claim_id='308'""").fetchone()
        return r[0], r[1], calc("reclamo", r[2], r[3], r[4], r[0], r[1])["vencimiento"]

    RETURNS["308"] = _retorno("308", "2026-12-31T00:00:00.000Z")
    check(sincroniza(cerrado_con(D1, "2026-12-31T10:00:00.000-04:00")) == (D1_UTC, None, D1_UTC), "la sync guarda el plazo")
    r = sincroniza(cerrado_con(None, "2027-01-04T10:00:00.000-04:00"))
    check(r == (D1_UTC, "2027-01-04T14:00:00+00:00", None), f"acción retirada ANTES del límite → atendida, sin vencimiento ({r})")
    check(sincroniza(cerrado_con(None, "2027-01-20T10:00:00.000-04:00")) == r, "un movimiento posterior no la vuelve vencida")
    r = sincroniza(cerrado_con("2027-01-15T22:00:00.000-04:00", "2027-01-11T10:00:00.000-04:00"))
    check(r == ("2027-01-16T02:00:00+00:00",) + (None, "2027-01-16T02:00:00+00:00"), f"límite nuevo → reemplaza y vuelve a contar ({r})")
    r = sincroniza(cerrado_con(None, "2027-01-15T22:05:00.000-04:00"))
    check(r == ("2027-01-16T02:00:00+00:00", None, "2027-01-16T02:00:00+00:00"), f"retirada DESPUÉS del límite → conserva la fecha (vencido) ({r})")
    check(sincroniza(cerrado_con(None, "2027-01-20T22:05:00.000-04:00")) == r, "reprocesar no borra la fecha vencida")

    # ML retira la acción al vencerse SIN mover last_updated: no hay prueba de atención.
    ayer, viejo = AHORA - timedelta(days=1), iso(AHORA - timedelta(days=4))
    sincroniza(cerrado_con(iso(ayer), viejo))
    check(sincroniza(cerrado_con(None, viejo)) == (iso(ayer), None, iso(ayer)), "retirada sin movimiento y ya pasado el límite → vencido, no atendido")
    check(sincroniza(cerrado_con(None, iso(AHORA - timedelta(days=2))))[2] is None, "se movió después de lo guardado y antes del límite → atendida")
    manana = iso(AHORA + timedelta(days=1))
    sincroniza(cerrado_con(manana, viejo))
    check(sincroniza(cerrado_con("sin fecha", iso(AHORA)))[2] == manana, "la acción sigue pero sin fecha válida → conserva el plazo")
    check(sincroniza(cerrado_con(None, viejo))[2] is None, "retirada con el límite aún vigente → atendida")

    check(calc("reclamo", "closed", None, None)["vencimiento"] is None, "sin due_date de ML no se inventa fecha")
    otro = calc("reclamo", "opened", D1_UTC, "comprador", D1_UTC)
    check(otro["vencimiento"] is None and otro["plazo_otro"] == D1_UTC and otro["plazo_otro_responsable"] == "comprador",
          "abierto en turno del comprador: va en plazo_otro, no es vencimiento")
    check(calc("reclamo", "opened", D1_UTC, "reluvsa")["vencimiento"] == D1_UTC, "abierto en turno nuestro: sí es vencimiento")
    check(calc("reclamo", "closed", D1_UTC, "reluvsa")["vencimiento"] is None,
          "una fecha de respuesta vieja de un reclamo ya cerrado no cuenta")
    check(calc("envio", None, None, None, D1_UTC)["vencimiento"] is None, "No entregado: sin plazo")

    # Refresco: cerrado con la pieza por revisar, cada 6 h y hasta 7 días tras el límite.
    def encola(due, horas):
        with get_db() as conn:
            conn.execute("DELETE FROM ml_notificaciones")
            conn.execute("UPDATE ml_devoluciones SET raw_claim=?, logistica_consultada_en=? WHERE claim_id='308'",
                         (json.dumps(cerrado_con(due and iso(due), None)), iso(AHORA - timedelta(hours=horas))))
        sync_devoluciones.encolar_refresco_logistico("principal")
        with get_db() as conn:
            return conn.execute("SELECT COUNT(*) FROM ml_notificaciones WHERE resource LIKE '%/308'").fetchone()[0]
    check(encola(AHORA + timedelta(days=2), 7) == 1, "refresco: por revisar, a las 6 h")
    check(encola(AHORA + timedelta(days=2), 5) == 0, "refresco: no antes de 6 h")
    check(encola(AHORA - timedelta(days=6), 7) == 1, "refresco: hasta 7 días tras el límite")
    check(encola(AHORA - timedelta(days=8), 7) == 0, "refresco: después de 7 días ya no")
    check(encola(AHORA - timedelta(days=8), 24 * 10) == 1, "refresco: límite viejo nunca verificado → una consulta")
    check(encola(None, 7) == 0, "refresco: sin la acción ya no se consulta")

    # Migración: llena la columna desde raw_claim una sola vez.
    from database import init_database
    with get_db() as conn:
        conn.execute("UPDATE ml_devoluciones SET raw_claim=? WHERE claim_id='308'", (json.dumps(cerrado_con(D1, None)),))
        conn.execute("ALTER TABLE ml_devoluciones DROP COLUMN revision_fecha_limite") if __import__("sqlite3").sqlite_version_info >= (3, 35) \
            else check(False, "SQLite sin DROP COLUMN: no se pudo probar la migración")
    leer = lambda: get_valor("SELECT revision_fecha_limite FROM ml_devoluciones WHERE claim_id='308'")  # noqa: E731

    def get_valor(sql):
        with get_db() as conn:
            return conn.execute(sql).fetchone()[0]
    init_database()
    check(leer() == D1_UTC, "migración: toma la fecha del raw_claim ya guardado")
    with get_db() as conn:
        conn.execute("UPDATE ml_devoluciones SET revision_fecha_limite='x' WHERE claim_id='308'")
    init_database()
    check(leer() == "x", "migración: correrla otra vez no pisa lo guardado")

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
            ("muy_vencido", "opened", iso(AHORA - timedelta(days=2)), "reluvsa", "reclamo"),
        ]
        REV = {"rev_vigente": (iso(AHORA + timedelta(days=4)), None, 0), "rev_vencida": (iso(AHORA - timedelta(days=1)), None, 0),
               "rev_atendida": (iso(AHORA + timedelta(days=1)), iso(AHORA), 0), "rev_revisado": (iso(AHORA + timedelta(days=1)), None, 1),
               "rev_revisado_v": (iso(AHORA - timedelta(days=5)), None, 1)}
        casos += [(cid, "closed", None, None, "reclamo") for cid in REV]
        for cid, estado, fecha, quien, origen in casos:
            conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, origen, estado_ml, fecha_limite,
                vencimiento_responsable, raw_claim, raw_return, creado_ml)
                VALUES ('principal', ?, ?, ?, ?, ?, ?, ?, '2026-12-01T00:00:00+00:00')""",
                (cid, origen, estado, fecha, quien, json.dumps({"status": estado}) if origen == "reclamo" else None,
                 json.dumps(_retorno("1", "2026-12-01T00:00:00Z", entregado=False)) if origen == "reclamo" else None))
        for cid, (limite, atendida, revisado) in REV.items():
            conn.execute("""UPDATE ml_devoluciones SET revision_fecha_limite=?, revision_atendida_en=?, revisado=?
                WHERE claim_id=?""", (limite, atendida, revisado, cid))
    app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="admin@test.mx", rol="admin", proveedor_id=None)
    client = TestClient(app)
    todos = client.get("/api/devoluciones", params={"estado_logistico": "todos", "devolucion_fisica": "todas"}).json()
    orden = [i["claim_id"] for i in todos["items"]]
    check(orden[:7] == ["muy_vencido", "rev_vencida", "vencido", "rev_vigente", "lejano", "cercano", "sin_fecha"]
          and set(orden[7:]) == {"cerrado", "envio-1", "rev_atendida", "rev_revisado", "rev_revisado_v"},
          f"orden: vencidos → por vencer → abiertos en turno ajeno → revisados/cerrados/No entregado ({orden})")
    item = next(i for i in todos["items"] if i["claim_id"] == "cercano")
    check(item["vencimiento"] is None and item["plazo_otro"] and item["plazo_otro_responsable"] == "comprador" and "raw_detail" not in item,
          "la API expone aparte el plazo del comprador (sin el detail crudo)")
    venc = lambda v: [i["claim_id"] for i in client.get("/api/devoluciones", params={  # noqa: E731
        "estado_logistico": "todos", "devolucion_fisica": "todas", "vencimiento": v}).json()["items"]]
    check(venc("vencido") == ["muy_vencido", "rev_vencida", "vencido"], "filtro Vencidos: sólo plazo nuestro y sin revisar")
    check(venc("por_vencer") == ["rev_vigente", "lejano"], "filtro Por vencer: sin revisados, atendidos ni turno del comprador")
    check(client.get("/api/devoluciones", params={"vencimiento": "24"}).status_code == 422, "los valores viejos ya no existen")
    rev = next(i for i in todos["items"] if i["claim_id"] == "rev_revisado")
    check(rev["vencimiento"] and rev["vencimiento_tipo"] == "revision", "un revisado conserva su fecha a la vista")
    # "Vence hoy" se decide con el día de Monterrey (UTC-6), no en UTC.
    coincide = _router_dev._coincide_vencimiento
    las_19 = datetime(2027, 1, 7, 1, 0, tzinfo=timezone.utc)      # 6-ene 19:00 Monterrey
    check(coincide({"vencimiento": D1_UTC}, "hoy", las_19), "hoy: vence 6-ene 20:02 y son las 19:00 del 6-ene")
    check(not coincide({"vencimiento": D1_UTC}, "hoy", datetime(2027, 1, 6, 5, 0, tzinfo=timezone.utc)), "hoy: a las 23:00 del 5-ene aún no")
    check(not coincide({"vencimiento": D1_UTC}, "hoy", datetime(2027, 1, 7, 3, 0, tzinfo=timezone.utc)), "hoy: pasada la hora ya es vencido")
    check(coincide({"vencimiento": D1_UTC}, "por_vencer", las_19) and not coincide({"vencimiento": D1_UTC, "revisado": 1}, "hoy", las_19),
          "por vencer incluye lo de hoy; revisado queda fuera")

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
    check(fila["Fecha de vencimiento"] is None and isinstance(fila["Plazo del comprador / ML"], datetime) and fila["Quién debe actuar"] == "Turno del comprador"
          and fila["Plazo"] == "Turno del comprador", f"Excel: plazo del comprador en su propia columna ({fila})")
    fila = dict(zip(filas[0], next(f for f in filas[1:] if f[3] == "rev_vigente")))
    check(isinstance(fila["Fecha de vencimiento"], datetime) and fila["Quién debe actuar"] == "Revisar pieza devuelta"
          and fila["Plazo"].startswith("Vence en"), f"Excel: vencimiento como fecha real + plazo + responsable ({fila})")
    plazos = {f[3]: f[filas[0].index("Plazo")] for f in filas[1:]}
    check(plazos["rev_revisado_v"] == "Revisado" and plazos["rev_atendida"] == "Plazo atendido en Mercado Libre", "Excel: revisado y atendido sin alarma")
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
    check([f[3] for f in filtrado.iter_rows(min_row=2, values_only=True)] == ["muy_vencido", "rev_vencida", "vencido"],
          "el Excel respeta los filtros (Vencidos)")
finally:
    ml_client.get, ml_client.get_opcional = old_get, old_optional
    app.dependency_overrides.clear()
    tmp.cleanup()

if FALLAS:
    print(f"\n❌ {len(FALLAS)} verificaciones fallaron")
    sys.exit(1)
print("\n✅ fecha de vencimiento: todas las verificaciones pasaron")
