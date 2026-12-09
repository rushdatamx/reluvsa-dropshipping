"""
Fija cómo `POST /api/incidencias` traduce el número que Gaby captura a ventas del portal.

Contexto (2026-12-09): Gaby no pudo crear una incidencia para 2000016369176739. Era el
pack_id (carrito) de la orden 2000019900431716 de la cuenta SECUNDARIA, que el portal
guarda como `secundaria::2000019900431716`. El endpoint insertaba el número tal cual,
la FK lo rechazaba y la pantalla sólo decía "No se pudo crear la incidencia".

Las trampas que fija este test:

 1. El número de orden de la cuenta secundaria resuelve a su llave `secundaria::…`.
 2. Un pack_id crea la incidencia en TODAS las órdenes del carrito (decisión de Mario
    2026-12-09, mismo criterio que el albarán), cada una con su proveedor.
 3. num_venta GANA sobre pack_id y son dos consultas separadas: nunca un OR (268
    números en prod son order.id de una venta y pack_id de OTRA).
 4. Un número que cae en las dos cuentas NO se adivina: 409 y no se inserta nada.
 5. Número inexistente / tipo inválido: error con mensaje claro (4xx), nunca un 500.
 6. El listado trae el número original y la cuenta para mostrarlos.

Uso:  python3 backend/scripts/test_incidencias_resolver.py
"""
import os
import sys
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))

_tmpdir = tempfile.mkdtemp(prefix="test_incidencias_")
os.environ["DATABASE_PATH"] = str(Path(_tmpdir) / "test.db")

from fastapi import HTTPException  # noqa: E402

from database import get_db, init_database  # noqa: E402
from models import IncidenciaCreate, UserInfo  # noqa: E402
from routers import incidencias  # noqa: E402

fallos = []
pasados = 0


def check(cond, msg):
    global pasados
    if cond:
        pasados += 1
        print(f"  ✓ {msg}")
    else:
        fallos.append(msg)
        print(f"  ✗ {msg}")


def venta(num_origen, cuenta="principal", pack_id=None):
    llave = num_origen if cuenta == "principal" else f"{cuenta}::{num_origen}"
    with get_db() as conn:
        conn.execute(
            """INSERT INTO ventas_ml (num_venta, num_venta_origen, cuenta_ml, pack_id, sku, titulo)
               VALUES (?,?,?,?,?,?)""",
            (llave, num_origen, cuenta, pack_id, f"SKU-{num_origen}", f"Titulo {num_origen}"),
        )
    return llave


def envio(num_envio, num_venta_ml, proveedor_id, cuenta="principal", pack_id=None):
    with get_db() as conn:
        conn.execute(
            """INSERT INTO envios_colecta (num_envio, num_venta, num_venta_ml, cuenta_ml,
                                           pack_id, proveedor_id)
               VALUES (?,?,?,?,?,?)""",
            (num_envio, num_venta_ml, num_venta_ml, cuenta, pack_id, proveedor_id),
        )


def total_incidencias():
    with get_db() as conn:
        return conn.execute("SELECT COUNT(*) c FROM incidencias").fetchone()["c"]


def crear(numero, tipo="producto_equivocado"):
    return incidencias.crear(IncidenciaCreate(num_venta=numero, tipo=tipo, descripcion="x"), USER)


def crear_error(numero, tipo="producto_equivocado"):
    try:
        crear(numero, tipo)
    except HTTPException as e:
        return e.status_code, e.detail
    except Exception as e:  # cualquier otra excepción sería un 500
        return 500, repr(e)
    return None, None


def main():
    global USER
    init_database()
    with get_db() as conn:
        cur = conn.execute(
            "INSERT INTO usuarios (email, password_hash, rol) VALUES ('admin@test', 'x', 'admin')"
        )
        USER = UserInfo(user_id=cur.lastrowid, email="admin@test", rol="admin")
        provs = [r["id"] for r in conn.execute("SELECT id FROM proveedores ORDER BY id").fetchall()]
    kim, kg, cauplas = provs[0], provs[1], provs[2]

    # Datos sembrados
    venta("2000000000000001")                                     # principal, sin carrito
    envio("E1", "2000000000000001", kim)
    gaby = venta("2000019900431716", "secundaria", pack_id="2000016369176739")  # caso real
    envio("E2", gaby, kg, cuenta="secundaria", pack_id="2000016369176739")
    # Carrito principal de 3 órdenes; ML cuelga el envío de UNA sola.
    a = venta("2000000000000011", pack_id="2000000000000099")
    b = venta("2000000000000012", pack_id="2000000000000099")
    c = venta("2000000000000013", pack_id="2000000000000099")
    envio("E3", a, cauplas, pack_id="2000000000000099")
    # Número que es order.id de una venta y pack_id de otra.
    venta("2000000000000021")
    venta("2000000000000022", pack_id="2000000000000021")
    # Mismo número en las dos cuentas (orden y carrito).
    venta("2000000000000031")
    venta("2000000000000031", "secundaria")
    venta("2000000000000041", pack_id="2000000000000049")
    venta("2000000000000042", "secundaria", pack_id="2000000000000049")

    print("\n1. Orden de la cuenta principal")
    r = crear("2000000000000001")
    check(r["creadas"] == 1 and r["via"] == "num_venta", "crea 1 por num_venta")
    check(r["incidencias"][0]["proveedor_id"] == kim, "proveedor sale del envío")

    print("\n2. Orden de la cuenta secundaria por su número original")
    r = crear("  2000019900431716 ")
    check(r["creadas"] == 1 and r["incidencias"][0]["num_venta"] == gaby,
          "resuelve a secundaria::… (y tolera espacios)")

    print("\n3. Caso real de Gaby: carrito de la cuenta secundaria")
    r = crear("2000016369176739")
    check(r["creadas"] == 1 and r["via"] == "pack_id", "resuelve por pack_id")
    check(r["incidencias"][0]["num_venta"] == gaby, "queda en secundaria::2000019900431716")
    check(r["incidencias"][0]["proveedor_id"] == kg and r["sin_proveedor"] == 0, "con proveedor KG")

    print("\n4. Carrito con 3 órdenes")
    r = crear("2000000000000099")
    llaves = sorted(i["num_venta"] for i in r["incidencias"])
    check(r["creadas"] == 3 and llaves == sorted([a, b, c]), "una incidencia por orden")
    check(all(i["proveedor_id"] == cauplas for i in r["incidencias"]),
          "las hermanas heredan el proveedor del envío del pack")

    print("\n5. num_venta gana sobre pack_id")
    r = crear("2000000000000021")
    check(r["creadas"] == 1 and r["incidencias"][0]["num_venta"] == "2000000000000021",
          "sólo la venta cuyo order.id coincide, no la del carrito")

    print("\n6. Número en las dos cuentas → 409 sin insertar")
    antes = total_incidencias()
    check(crear_error("2000000000000031")[0] == 409, "orden en ambas cuentas → 409")
    check(crear_error("2000000000000049")[0] == 409, "carrito en ambas cuentas → 409")
    check(total_incidencias() == antes, "no se insertó nada")

    print("\n7. Errores claros, nunca 500")
    status, detail = crear_error("9999999999999999")
    check(status == 404 and "9999999999999999" in detail, "inexistente → 404 con el número")
    check(crear_error("2000000000000001", tipo="inventado")[0] == 400, "tipo inválido → 400")
    check(crear_error("   ")[0] == 400, "vacío → 400")
    check(total_incidencias() == antes, "no se insertó nada")

    print("\n8. Sin OR entre num_venta y pack_id")
    src = Path(incidencias.__file__).read_text().upper().replace("\n", " ")
    check("OR PACK_ID" not in src and "OR V.PACK_ID" not in src, "no hay OR con pack_id")

    print("\n9. El listado trae el número original y la cuenta")
    filas = incidencias.listar(user=USER, proveedor_id=None, estado=None)
    fila = next(f for f in filas if f["num_venta"] == gaby)
    check(fila["num_venta_origen"] == "2000019900431716" and fila["cuenta_ml"] == "secundaria"
          and fila["pack_id"] == "2000016369176739", "num_venta_origen, cuenta_ml y pack_id")

    print(f"\n{pasados}/{pasados + len(fallos)} pasaron")
    if fallos:
        sys.exit(1)


if __name__ == "__main__":
    main()
