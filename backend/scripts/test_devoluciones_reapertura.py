"""Mediación reabierta (etapa recontact) en Devoluciones, sin red ni base de producción.

Caso real que originó el cambio (2026-12-16): reclamo 5630101349. El cliente abrió la
mediación (open_dispute) y, al recibir la pieza devuelta dañada, RELUVSA la reabrió
(return_review_fail + send_message_to_mediator, etapa recontact, motivo SRF2). Sólo
actions-history dice quién reabrió; status_history no.
"""
import os
import sys
import tempfile
from io import BytesIO
from pathlib import Path

tmp = tempfile.TemporaryDirectory()
os.environ["DATABASE_PATH"] = str(Path(tmp.name) / "test.db")
sys.path.insert(0, str(Path(__file__).parent.parent))

import json  # noqa: E402
import sqlite3  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from database import _migrar_columnas_mediacion, get_db  # noqa: E402
from main import app  # noqa: E402
import routers.devoluciones as router_dev  # noqa: E402
from models import UserInfo  # noqa: E402
from routers.auth import require_admin  # noqa: E402
from services import ml_client, sync_devoluciones  # noqa: E402
from services.logistica_devoluciones import hay_mediacion  # noqa: E402

router_dev.INICIO_VISIBLE = datetime(2000, 1, 1, tzinfo=timezone.utc)
verificaciones = 0


def check(cond, msg):
    global verificaciones
    assert cond, msg
    verificaciones += 1


PLAYERS = [{"role": "complainant", "type": "buyer"}, {"role": "respondent", "type": "seller"},
           {"role": "mediator", "type": "internal"}]
# status_history y actions-history reales de 5630101349 (sin datos personales).
HISTORIAL_REAL = [
    {"date": "2026-12-15T11:44:16.000-04:00", "stage": "recontact", "status": "closed", "change_by": "mediator"},
    {"date": "2026-12-11T17:14:32.000-04:00", "stage": "dispute", "status": "closed", "change_by": "mediator"},
    {"date": "2026-12-08T20:26:12.000-04:00", "stage": "dispute", "status": "opened", "change_by": "complainant"},
]


def accion(nombre, rol, etapa, fecha, motivo=None):
    return {"action_name": nombre, "player_role": rol, "action_reason_id": motivo,
            "claim_stage": etapa, "claim_status": "opened", "date_created": fecha}


ACCIONES_REALES = [
    accion("send_message_to_respondent", "mediator", "recontact", "2026-12-15T11:44:17.000-04:00"),
    accion("close_claim", "mediator", "recontact", "2026-12-15T11:44:16.000-04:00"),
    accion("set_culpability", "mediator", "recontact", "2026-12-15T11:44:13.000-04:00", "SRF2"),
    accion("send_message_to_mediator", "respondent", "recontact", "2026-12-15T11:39:27.000-04:00", "SRF2"),
    {**accion("return_review_fail", "respondent", "dispute", "2026-12-15T11:39:27.000-04:00", "SRF2"),
     "claim_status": "closed"},
    accion("close_claim", "mediator", "dispute", "2026-12-11T17:14:32.000-04:00"),
    accion("send_message_to_mediator", "respondent", "dispute", "2026-12-09T10:10:32.000-04:00"),
    {**accion("open_dispute", "complainant", None, "2026-12-08T20:26:12.000-04:00"), "claim_status": None},
]


def claim(stage, status="closed"):
    return {"id": 1, "type": "mediations", "stage": stage, "status": status, "players": PLAYERS}


def insertar(cuenta, claim_id, raw_claim, creado="2026-12-08T20:26:12.000-04:00"):
    with get_db() as conn:
        conn.execute("""INSERT INTO ml_devoluciones (cuenta_ml, claim_id, order_id, estado_ml, creado_ml,
            raw_claim, raw_return, revisado) VALUES (?,?,?,?,?,?,?,1)""",
            (cuenta, claim_id, f"order-{claim_id}", raw_claim.get("status"), creado, json.dumps(raw_claim),
             json.dumps({"status": "delivered", "subtype": "return_total",
                         "shipments": [{"status": "delivered", "destination": {"name": "seller_address"}}]})))


llamadas = []
respuestas = {}
old_optional = ml_client.get_opcional


def fake_optional(path, **kwargs):
    llamadas.append(path)
    respuesta = respuestas.get(path.rsplit("/", 1)[-1], [])
    if isinstance(respuesta, Exception):
        raise respuesta
    return respuesta


ml_client.get_opcional = fake_optional
try:
    # ── Regla de mediación (compartida por worker y router) ──────────────────
    check(hay_mediacion(claim("dispute")) and hay_mediacion(claim("recontact")), "dispute y recontact = mediación")
    check(not hay_mediacion(claim("claim")) and not hay_mediacion({}) and not hay_mediacion(None), "claim / vacío = sin mediación")
    check(hay_mediacion({"players": [{"available_actions": [{"action": "send_message_to_mediator"}]}]}),
          "sin stage, la acción send_message_to_mediator sigue siendo el respaldo")
    check(sync_devoluciones._hay_mediacion is hay_mediacion, "el worker usa la misma regla que el router")

    # ── _reapertura (función pura) ───────────────────────────────────────────
    c = claim("recontact")
    actor, fecha, motivo = sync_devoluciones._reapertura(ACCIONES_REALES, c)
    check((actor, motivo) == ("reluvsa", "SRF2"), f"caso real: reabre RELUVSA con SRF2 ({actor}, {motivo})")
    check(fecha == "2026-12-15T15:39:27+00:00", f"fecha de reapertura en UTC ({fecha})")
    solo_review = [a for a in ACCIONES_REALES if not (a["claim_stage"] == "recontact" and a["player_role"] != "mediator")]
    check(sync_devoluciones._reapertura(solo_review, c)[:1] == ("reluvsa",),
          "sin acción de parte en recontact, return_review_fail del vendedor decide")
    comprador = [accion("send_message_to_mediator", "complainant", "recontact", "2026-12-15T10:00:00Z")]
    check(sync_devoluciones._reapertura(comprador, c)[0] == "cliente", "reabre el comprador → cliente")
    solo_ml = [accion("close_claim", "mediator", "recontact", "2026-12-15T10:00:00Z")]
    check(sync_devoluciones._reapertura(solo_ml, c) == ("no_identificado", None, None),
          "sólo acciones del mediador → no identificado (no se deduce)")
    empate = [accion("x", "respondent", "recontact", "2026-12-15T10:00:00Z"),
              accion("y", "complainant", "recontact", "2026-12-15T10:00:00Z")]
    check(sync_devoluciones._reapertura(empate, c)[0] == "no_identificado", "roles distintos empatados → no identificado")
    check(sync_devoluciones._reapertura([accion("x", "respondent", "recontact", "invalida")], c)[0] == "no_identificado",
          "fecha inválida → no identificado")
    check(sync_devoluciones._reapertura([accion("x", "unknown", "recontact", "2026-12-15T10:00:00Z")], c)[0]
          == "no_identificado", "rol desconocido → no identificado")
    for basura in (None, {}, [], ["x"]):
        check(sync_devoluciones._reapertura(basura, c)[0] == "no_identificado", f"respuesta inválida {basura!r}")

    # ── actualizar_historial ─────────────────────────────────────────────────
    insertar("principal", "5630101349", claim("recontact"))
    respuestas.update({"status_history": HISTORIAL_REAL, "actions-history": ACCIONES_REALES})
    check(sync_devoluciones.actualizar_historial("principal", "5630101349") == "cliente",
          "la apertura sigue siendo del cliente")
    check(any(p.endswith("/actions-history") for p in llamadas), "recontact pide actions-history")
    with get_db() as conn:
        row = conn.execute("SELECT * FROM ml_devoluciones WHERE claim_id='5630101349'").fetchone()
    check((row["mediacion_reabierta_por"], row["mediacion_motivo_reapertura"]) == ("reluvsa", "SRF2")
          and row["mediacion_fecha_reapertura"] == "2026-12-15T15:39:27+00:00", "reapertura persistida")
    check(row["revisado"] == 1, "la marca interna Revisado sobrevive")

    insertar("principal", "200", claim("dispute"))
    llamadas.clear()
    sync_devoluciones.actualizar_historial("principal", "200")
    check(not any(p.endswith("/actions-history") for p in llamadas), "sin recontact NO se pide actions-history")

    # Errores: un fallo transitorio conserva lo previo; permiso negado o 404 = sin dato.
    respuestas["actions-history"] = ml_client.MLError("GET respondió 429")
    try:
        sync_devoluciones.actualizar_historial("principal", "5630101349")
        raise AssertionError("un 429 debe propagarse para reintento")
    except ml_client.MLError:
        pass
    with get_db() as conn:
        check(conn.execute("SELECT mediacion_reabierta_por FROM ml_devoluciones WHERE claim_id='5630101349'")
              .fetchone()[0] == "reluvsa", "un 429 conserva la reapertura previa")
    insertar("principal", "201", claim("recontact"))
    respuestas["actions-history"] = ml_client.MLRecursoNoAutorizado("GET respondió 401 (permiso negado)")
    sync_devoluciones.actualizar_historial("principal", "201")
    respuestas["actions-history"] = None  # 404
    insertar("principal", "202", claim("recontact"))
    sync_devoluciones.actualizar_historial("principal", "202")
    with get_db() as conn:
        check([r[0] for r in conn.execute("""SELECT mediacion_reabierta_por FROM ml_devoluciones
            WHERE claim_id IN ('201','202') ORDER BY claim_id""")] == ["no_identificado"] * 2,
              "permiso negado o 404 → no identificado, sin excepción")

    # Reapertura de la cuenta secundaria (NEREUS) y un caso sin reapertura del cliente.
    insertar("secundaria", "300", claim("recontact"))
    respuestas["actions-history"] = ACCIONES_REALES
    sync_devoluciones.actualizar_historial("secundaria", "300")

    # El upsert de procesar_reclamo no borra la reapertura (la escribe sólo el historial).
    old_get = ml_client.get
    ml_client.get = lambda path, **kw: claim("recontact") if "/claims/" in path else {}
    respuestas.update({"returns": {"id": 55, "status": "delivered", "subtype": "return_total"}, "detail": None})
    try:
        sync_devoluciones.procesar_reclamo("principal", "5630101349")
    finally:
        ml_client.get = old_get
    with get_db() as conn:
        check(conn.execute("SELECT mediacion_reabierta_por FROM ml_devoluciones WHERE claim_id='5630101349'")
              .fetchone()[0] == "reluvsa", "reprocesar el reclamo conserva la reapertura")

    # Si ML saca el reclamo de recontact, se conserva quién lo reabrió.
    with get_db() as conn:
        conn.execute("UPDATE ml_devoluciones SET raw_claim=? WHERE claim_id='5630101349'", (json.dumps(claim("dispute")),))
    sync_devoluciones.actualizar_historial("principal", "5630101349")
    with get_db() as conn:
        check(tuple(conn.execute("""SELECT mediacion_reabierta_por, mediacion_motivo_reapertura FROM ml_devoluciones
            WHERE claim_id='5630101349'""").fetchone()) == ("reluvsa", "SRF2"), "salir de recontact no borra la reapertura")
        conn.execute("UPDATE ml_devoluciones SET raw_claim=? WHERE claim_id='5630101349'", (json.dumps(claim("recontact")),))

    # ── API: columna, filtro mediacion_por y Excel ───────────────────────────
    app.dependency_overrides[require_admin] = lambda: UserInfo(user_id=1, email="admin@test.mx", rol="admin", proveedor_id=None)
    client = TestClient(app)
    base = {"estado_logistico": "todos", "devolucion_fisica": "todas"}
    items = {i["claim_id"]: i for i in client.get("/api/devoluciones", params=base).json()["items"]}
    check(items["5630101349"]["mediacion"] is True, "recontact se muestra Con mediación")
    check(items["5630101349"]["mediacion_reabierta_por"] == "reluvsa", "la API expone quién reabrió")
    vendedor = client.get("/api/devoluciones", params={**base, "mediacion_por": "vendedor"}).json()
    check({i["claim_id"] for i in vendedor["items"]} == {"5630101349", "300"},
          f"vendedor = abrió o reabrió RELUVSA/NEREUS ({[i['claim_id'] for i in vendedor['items']]})")
    check(vendedor["total"] == 2 and vendedor["sin_revisar"] == 0, "los contadores usan el mismo universo")
    cliente = client.get("/api/devoluciones", params={**base, "mediacion_por": "cliente"}).json()
    check({i["claim_id"] for i in cliente["items"]} == {"5630101349", "200", "201", "202", "300"},
          "cliente = quien abrió la mediación")
    check(client.get("/api/devoluciones", params={**base, "mediacion_por": "mercado_libre"}).json()["total"] == 0,
          "mercado_libre sin casos")
    check(client.get("/api/devoluciones", params={**base, "mediacion_por": "otro"}).status_code == 422,
          "valor inválido → 422")
    resp = client.get("/api/devoluciones/export.xlsx", params={**base, "mediacion_por": "vendedor"})
    filas = list(load_workbook(BytesIO(resp.content)).active.iter_rows(values_only=True))
    check(list(filas[0]) == router_dev.COLUMNAS_EXCEL and "Mediación reabierta por" in filas[0], "encabezados del Excel")
    por_id = {f[3]: dict(zip(filas[0], f)) for f in filas[1:]}
    check(set(por_id) == {"5630101349", "300"}, "el Excel respeta mediacion_por")
    check(por_id["5630101349"]["Mediación iniciada por"] == "Cliente"
          and por_id["5630101349"]["Mediación reabierta por"] == "RELUVSA", "principal → RELUVSA")
    check(por_id["300"]["Mediación reabierta por"] == "NEREUS", "secundaria → NEREUS")
    check(isinstance(por_id["300"]["Fecha de solicitud"], datetime), "la fecha de solicitud sigue con formato de fecha")

    # ── Migración idempotente ────────────────────────────────────────────────
    legacy = sqlite3.connect(":memory:")
    legacy.execute("CREATE TABLE ml_devoluciones (cuenta_ml TEXT, claim_id TEXT, revisado INTEGER)")
    legacy.execute("INSERT INTO ml_devoluciones VALUES ('principal','1',1)")
    _migrar_columnas_mediacion(legacy.cursor())
    _migrar_columnas_mediacion(legacy.cursor())
    check(legacy.execute("SELECT revisado, mediacion_reabierta_por, mediacion_motivo_reapertura FROM ml_devoluciones")
          .fetchone() == (1, None, None), "migración doble sin perder Revisado")
    legacy.close()
    print(f"✅ mediación reabierta: {verificaciones} verificaciones")
finally:
    ml_client.get_opcional = old_optional
    app.dependency_overrides.clear()
    tmp.cleanup()
