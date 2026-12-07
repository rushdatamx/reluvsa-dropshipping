"""Recalcula el "Total (MXN)" (ventas_ml.total_neto) con la fórmula de facturación.

Contexto: docs/total-neto-billing.md. Hasta el 2026-12-07 el neto se tomaba de
`net_received_amount` de /collections, que a veces NO resta el cargo de envío y
nunca suma el envío pagado por el comprador (Gaby: 326.05 vs 270.05 real).

Por defecto es SIMULACIÓN (no escribe). Sólo GET a ML (vía ml_client).

Antes de --aplicar (Trampa 5 del CLAUDE.md):
  1. Apagar la sync automática:  POST /api/ml/sync-auto {"activo": false}
  2. Correr este script en primer plano dentro del contenedor:
       railway ssh --service reluvsa-dropshipping \\
         "cd /app && /opt/venv/bin/python scripts/recalcular_total_neto.py --desde 2026-11-01 --aplicar"
  3. Volver a encender la sync automática.

Decisión de Mario (2026-12-07): recalcular sólo desde el 2026-11-01.

Uso:
  python scripts/recalcular_total_neto.py --desde 2026-11-01 [--cuenta principal|secundaria|todas]
                                          [--hasta AAAA-MM-DD] [--limite N] [--aplicar]
"""
import argparse
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from database import get_db  # noqa: E402
from services import ml_client, neto_ml  # noqa: E402
from services.sync_ml import get_config  # noqa: E402

# Las 2 ventas que reportó Gaby (pack_id → Total que ve en ML).
CASOS_GABY = {"2000016376128717": 270.05, "2000016261885023": 235.26}


def _rango(diferencia: float) -> str:
    d = abs(diferencia)
    for tope in (1, 50, 100, 200, 500):
        if d < tope:
            return f"< {tope}"
    return ">= 500"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--desde", required=True, help="fecha_venta mínima (AAAA-MM-DD)")
    ap.add_argument("--hasta", default=None, help="fecha_venta máxima exclusiva (AAAA-MM-DD)")
    ap.add_argument("--cuenta", default="todas", choices=["principal", "secundaria", "todas"])
    ap.add_argument("--limite", type=int, default=None, help="sólo las primeras N ventas (prueba)")
    ap.add_argument("--aplicar", action="store_true", help="escribir en la BD (sin esto, simula)")
    args = ap.parse_args()

    cuentas = ["principal", "secundaria"] if args.cuenta == "todas" else [args.cuenta]
    modo = "APLICAR" if args.aplicar else "SIMULACIÓN (no escribe)"
    print(f"== Recalcular total_neto desde {args.desde} — {modo}")

    for cuenta in cuentas:
        if not ml_client.hay_conexion(cuenta):
            print(f"-- {cuenta}: sin conexión a ML, se omite")
            continue
        with get_db() as conn:
            seller_id = get_config(conn, "seller_id", cuenta)
            filas = neto_ml.ventas_a_recalcular(conn, cuenta, args.desde, args.hasta)
            packs = {r["num_venta_origen"]: r["pack_id"] for r in conn.execute(
                "SELECT num_venta_origen, pack_id FROM ventas_ml WHERE cuenta_ml=? AND fecha_venta >= ?",
                (cuenta, args.desde))}
        if args.limite:
            filas = filas[:args.limite]
        print(f"-- {cuenta}: {len(filas)} ventas a revisar (seller {seller_id})")

        hechas = [0]

        def progreso():
            hechas[0] += neto_ml.LOTE_BILLING
            print(f"   … {min(hechas[0], len(filas))}/{len(filas)}", flush=True)

        res = neto_ml.recalcular_netos(filas, cuenta, seller_id, traer_orden=True,
                                       aplicar=args.aplicar, al_terminar_lote=progreso)

        print(f"   revisadas {res['revisadas']} · cambian {res['cambian']} · iguales {res['iguales']}"
              f" · sin dato {res['sin_dato']} · errores {res['errores']}")
        for e in res["detalle_errores"]:
            print(f"   ⚠️  {e}")
        rangos = Counter()
        fuentes = Counter()
        for oid, previo, nuevo, fuente in res["cambios"]:
            fuentes[fuente] += 1
            if previo is not None:
                rangos[_rango(nuevo - float(previo))] += 1
            else:
                rangos["antes NULL"] += 1
        print(f"   diferencias (|nuevo − anterior|): {dict(rangos)}")
        print(f"   fuente de los cambios: {dict(fuentes)}")
        for oid, previo, nuevo, fuente in res["cambios"]:
            pack = packs.get(oid)
            if pack in CASOS_GABY or oid in CASOS_GABY:
                esperado = CASOS_GABY.get(pack) or CASOS_GABY.get(oid)
                marca = "✅" if abs(nuevo - esperado) < 0.005 else "❌"
                print(f"   {marca} caso Gaby {pack or oid}: {previo} → {nuevo} (esperado {esperado})")
        for oid, previo, nuevo, fuente in res["cambios"][:15]:
            print(f"   ej. {oid} (pack {packs.get(oid)}): {previo} → {nuevo} [{fuente}]")

    if not args.aplicar:
        print("\nSimulación terminada. Nada se escribió. Para aplicar: --aplicar")


if __name__ == "__main__":
    main()
