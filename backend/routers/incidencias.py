"""CRUD de incidencias (devoluciones, productos equivocados, etc.)."""
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException

from database import get_db
from models import IncidenciaCreate, UserInfo
from routers.auth import get_current_user, require_admin
from services.envio_pack import ENVIO_CUBRE_VENTA

router = APIRouter(prefix="/api/incidencias", tags=["incidencias"])


@router.get("")
def listar(
    user: UserInfo = Depends(get_current_user),
    proveedor_id: Optional[int] = None,
    estado: Optional[str] = None,
):
    if user.rol == "proveedor":
        proveedor_id = user.proveedor_id

    where = []
    params: list = []
    if proveedor_id:
        where.append("i.proveedor_id = ?")
        params.append(proveedor_id)
    if estado:
        where.append("i.estado = ?")
        params.append(estado)

    sql = f"""
        SELECT i.*, p.nombre as proveedor_nombre, v.titulo as venta_titulo, v.sku,
               v.num_venta_origen, v.cuenta_ml, v.pack_id
        FROM incidencias i
        LEFT JOIN proveedores p ON p.id = i.proveedor_id
        LEFT JOIN ventas_ml v ON v.num_venta = i.num_venta
        {('WHERE ' + ' AND '.join(where)) if where else ''}
        ORDER BY i.created_at DESC
        LIMIT 200
    """
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


TIPOS_VALIDOS = {
    "devolucion", "producto_equivocado", "no_entregado",
    "factura_tardia", "factura_incorrecta", "otro",
}


def _resolver_ventas(conn, numero: str):
    """Traduce el número que Gaby copia de ML a las llaves internas de ventas_ml.

    Gaby pega lo que ML le muestra en pantalla: el order.id, o el pack_id si la
    venta es de carrito, y puede ser de cualquiera de las dos cuentas (la
    secundaria se guarda como ``secundaria::<order.id>``). Misma lógica que
    ``services/parser_albaran.py``:

    1. Primero por número de venta (ambas cuentas + PK legacy de principal).
    2. Sólo si no hubo ninguna, por carrito: TODAS sus órdenes.

    🔴 Son dos consultas separadas a propósito: hay 268 números que son el order.id
    de una venta y el pack_id de OTRA; mezclarlas en una sola condición cruzaría la
    incidencia a la venta equivocada. Si el número cae en las dos cuentas no se
    adivina: se devuelve ``ambiguo``.

    Devuelve ``(ventas, via)``; ``via`` es 'num_venta', 'pack_id', 'ambiguo' o None.
    """
    ventas = conn.execute(
        """SELECT num_venta, cuenta_ml FROM ventas_ml WHERE num_venta_origen = ?
           UNION
           SELECT num_venta, cuenta_ml FROM ventas_ml
            WHERE cuenta_ml = 'principal' AND num_venta = ?
              AND NULLIF(num_venta_origen, '') IS NULL
           UNION
           SELECT num_venta, cuenta_ml FROM ventas_ml WHERE num_venta = ?""",
        (numero, numero, numero),
    ).fetchall()
    via = "num_venta"
    if not ventas:
        ventas = conn.execute(
            """SELECT num_venta, cuenta_ml FROM ventas_ml WHERE pack_id = ?
               ORDER BY num_venta""",
            (numero,),
        ).fetchall()
        via = "pack_id"
    if not ventas:
        return [], None
    if len({v["cuenta_ml"] for v in ventas}) > 1:
        return [dict(v) for v in ventas], "ambiguo"
    return [dict(v) for v in ventas], via


@router.post("", dependencies=[Depends(require_admin)])
def crear(data: IncidenciaCreate, user: UserInfo = Depends(get_current_user)):
    numero = (data.num_venta or "").strip()
    if not numero:
        raise HTTPException(status_code=400, detail="Indica el # de venta o de carrito")
    if data.tipo not in TIPOS_VALIDOS:
        raise HTTPException(status_code=400, detail=f"Tipo de incidencia inválido: {data.tipo}")

    with get_db() as conn:
        ventas, via = _resolver_ventas(conn, numero)
        if not ventas:
            raise HTTPException(
                status_code=404,
                detail=(f"No encontré la venta ni el carrito {numero} en el portal. "
                        "Revisa el número; si la venta es muy reciente, espera la siguiente sincronización."),
            )
        if via == "ambiguo":
            raise HTTPException(
                status_code=409,
                detail=(f"El número {numero} existe en las dos cuentas de Mercado Libre. "
                        "Usa el número de la orden individual para distinguirla."),
            )

        creadas = []
        for venta in ventas:
            # El proveedor sale del envío de la venta, que puede venir heredado del
            # paquete (carrito): ML cuelga un solo envío de una sola de las N órdenes
            # del pack, así que sin esto una incidencia sobre la venta hermana quedaría
            # sin proveedor. Ver services/envio_pack.py.
            envio = conn.execute(
                f"""SELECT e.proveedor_id FROM envios_colecta e
                    JOIN ventas_ml v ON v.num_venta = ?
                    WHERE {ENVIO_CUBRE_VENTA} AND e.proveedor_id IS NOT NULL
                    LIMIT 1""",
                (venta["num_venta"],),
            ).fetchone()
            proveedor_id = envio["proveedor_id"] if envio else None
            cur = conn.execute(
                "INSERT INTO incidencias (num_venta, proveedor_id, tipo, descripcion, creada_por) VALUES (?, ?, ?, ?, ?)",
                (venta["num_venta"], proveedor_id, data.tipo, data.descripcion, user.user_id),
            )
            creadas.append(dict(conn.execute(
                "SELECT * FROM incidencias WHERE id = ?", (cur.lastrowid,)
            ).fetchone()))

    return {
        "creadas": len(creadas),
        "via": via,
        "sin_proveedor": sum(1 for c in creadas if c["proveedor_id"] is None),
        "incidencias": creadas,
    }


@router.patch("/{incidencia_id}/resolver", dependencies=[Depends(require_admin)])
def resolver(incidencia_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT id FROM incidencias WHERE id = ?", (incidencia_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Incidencia no encontrada")
        conn.execute(
            "UPDATE incidencias SET estado = 'resuelta', resolved_at = ? WHERE id = ?",
            (datetime.now().isoformat(), incidencia_id),
        )
    return {"ok": True}
