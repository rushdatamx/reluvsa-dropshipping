"""
API FastAPI del Portal Dropshipping RELUVSA.
"""
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from database import init_database
from routers import admin, auth, conciliacion_erp, devoluciones, envios, facturas, incidencias, metricas, ml, proveedores, publicaciones, publicaciones_autozur, uploads, ventas, webhooks
from services import sync_ml, sync_devoluciones
from routers import actualizacion_stock

app = FastAPI(
    title="Portal Dropshipping RELUVSA",
    description="Conciliación ventas Mercado Libre ↔ envíos colecta ↔ facturas proveedor",
    version="0.1.0",
)

cors_origins = os.getenv(
    "CORS_ORIGINS",
    "http://localhost:3000,http://localhost:5173",
).split(",")

app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
    # El frontend (Vercel) es otro origen: sin esto el navegador oculta los
    # headers del resumen de imágenes de /api/publicaciones/generar.
    expose_headers=[
        "X-Imagenes-Revisadas", "X-Imagenes-Validas", "X-Imagenes-Eliminadas",
        "X-Imagenes-No-Disponibles", "X-Imagenes-Resolucion-Insuficiente",
        "X-Imagenes-Dominio-No-Autorizado", "X-Imagenes-Formato-No-Verificable",
        "X-Imagenes-Minimo-Pixeles",
    ],
)

# Inicializa BD al arrancar (idempotente)
init_database()

# Routers
app.add_middleware(actualizacion_stock.UploadLimitMiddleware)
app.include_router(actualizacion_stock.router)
app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(proveedores.router)
app.include_router(ventas.router)
app.include_router(envios.router)
app.include_router(facturas.router)
app.include_router(incidencias.router)
app.include_router(devoluciones.router)
app.include_router(metricas.router)
app.include_router(uploads.router)
app.include_router(conciliacion_erp.router)
app.include_router(webhooks.router)
app.include_router(ml.router)
app.include_router(publicaciones.router)
app.include_router(publicaciones_autozur.router)


@app.on_event("startup")
def arrancar_scheduler_ml():
    """Sync automática de ML en un hilo de fondo (idempotente).

    Va en startup y no a nivel de módulo para que importar `main` (tests) no
    lance hilos. Se puede apagar sin redeploy con la config `sync_auto_activo`.
    """
    actualizacion_stock.svc.start_cleanup()
    sync_ml.iniciar_scheduler()
    sync_devoluciones.iniciar_scheduler()


@app.get("/")
def root():
    return {
        "service": "Portal Dropshipping RELUVSA",
        "version": "0.1.0",
        "docs": "/docs",
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
