import axios from 'axios';

export const API_BASE = process.env.REACT_APP_API_URL || 'http://localhost:8000/api';

const api = axios.create({
  baseURL: API_BASE,
  timeout: 30000,
});

api.interceptors.request.use((config) => {
  const token = localStorage.getItem('token');
  if (token) config.headers.Authorization = `Bearer ${token}`;
  return config;
});

api.interceptors.response.use(
  (r) => r,
  (err) => {
    if (err.response?.status === 401) {
      localStorage.removeItem('token');
      localStorage.removeItem('user');
      window.location.reload();
    }
    return Promise.reject(err);
  }
);

// Auth
export const login = (email, password) => api.post('/auth/login', { email, password });

// Resumen + métricas
export const getResumen = () => api.get('/metricas/resumen');
export const getMetricasProveedores = (params = {}) => api.get('/metricas/proveedores', { params });

// Proveedores
export const listarProveedores = () => api.get('/proveedores');

// Ventas
export const listarVentas = (params = {}) => api.get('/ventas', { params });
export const getVenta = (numVenta) => api.get(`/ventas/${encodeURIComponent(numVenta)}`);
export const exportarVentasCsv = (params = {}) =>
  api.get('/ventas/export.csv', { params, responseType: 'blob' });

// Envíos
export const reasignarEnvio = (numEnvio, payload) =>
  api.patch(`/envios/${encodeURIComponent(numEnvio)}/reasignar`, payload);

// Facturas
export const listarFacturas = (params = {}) => api.get('/facturas', { params });
export const getFactura = (id) => api.get(`/facturas/${id}`);
export const getConciliacionDifirsa = (id) => api.get(`/facturas/${id}/difirsa`);
export const guardarReferenciasDifirsa = (id, referencias) =>
  api.put(`/facturas/${id}/difirsa/referencias`, { referencias });
export const proponerCrucesDifirsa = (id) => api.post(`/facturas/${id}/difirsa/proponer`);
export const confirmarCrucesDifirsa = (id, payload) =>
  api.post(`/facturas/${id}/difirsa/confirmar`, payload);
export const exportarFacturasCsv = (params = {}) =>
  api.get('/facturas/export.csv', { params, responseType: 'blob' });
// Los archivos van protegidos por JWT (header Authorization), así que se bajan como
// blob por axios y luego se abren en otra pestaña / se descargan, en vez de <a href>.
export const descargarArchivoFactura = (id, tipo) =>
  api.get(`/facturas/${id}/${tipo}`, { responseType: 'blob' });
export const subirFactura = (xmlFile, pdfFile) => {
  const fd = new FormData();
  fd.append('xml', xmlFile);
  if (pdfFile) fd.append('pdf', pdfFile);
  return api.post('/facturas/upload', fd, { headers: { 'Content-Type': 'multipart/form-data' } });
};
// Sube varias facturas: N XML + N PDF (el backend los empareja por UUID/nombre).
export const subirFacturasMultiple = (xmlFiles, pdfFiles) => {
  const fd = new FormData();
  (xmlFiles || []).forEach((f) => fd.append('xmls', f));
  (pdfFiles || []).forEach((f) => fd.append('pdfs', f));
  return api.post('/facturas/upload-multiple', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
  });
};

// Incidencias
export const listarIncidencias = (params = {}) => api.get('/incidencias', { params });
export const listarDevoluciones = (params = {}) => api.get('/devoluciones', { params });
export const exportarDevolucionesExcel = (params = {}) =>
  api.get('/devoluciones/export.xlsx', { params, responseType: 'blob' });
export const listarDevolucionesConFotos = (params = {}) => api.get('/devoluciones/con-fotos', { params });
export const exportarDevolucionesConFotosExcel = (params = {}) =>
  api.get('/devoluciones/con-fotos/export.xlsx', { params, responseType: 'blob' });
export const detalleDevolucion = (cuenta, id) => api.get(`/devoluciones/${cuenta}/${id}`);
export const actualizarDevolucion = (cuenta, id, data) => api.patch(`/devoluciones/${cuenta}/${id}`, data);
export const subirEvidenciaDevolucion = (cuenta, id, file) => {
  const fd = new FormData(); fd.append('file', file);
  return api.post(`/devoluciones/${cuenta}/${id}/evidencias`, fd, { headers: { 'Content-Type': 'multipart/form-data' } });
};
export const descargarEvidenciaDevolucion = (cuenta, id, archivoId) =>
  api.get(`/devoluciones/${cuenta}/${id}/evidencias/${archivoId}`, { responseType: 'blob' });
// Una evidencia subida por error no se borra: se anula (con motivo) o se restaura.
export const anularEvidenciaDevolucion = (cuenta, id, archivoId, data) =>
  api.patch(`/devoluciones/${cuenta}/${id}/evidencias/${archivoId}`, data);
export const crearIncidencia = (payload) => api.post('/incidencias', payload);
export const resolverIncidencia = (id) => api.patch(`/incidencias/${id}/resolver`);

// Uploads (admin)
export const subirVentasML = (file) => {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/uploads/ventas-ml', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
  });
};
export const subirColecta = (file) => {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/uploads/colecta', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
  });
};
export const subirAlbaranes = (file) => {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/uploads/albaran', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
  });
};
export const subirKits = (file) => {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/uploads/kits', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
  });
};
export const subirKitsAG = (file) => {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/uploads/kits/ag', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 120000,
  });
};

// Conciliación ERP (solo administradores)
export const subirCargaERP = (file) => {
  const fd = new FormData();
  fd.append('file', file);
  return api.post('/conciliacion-erp/upload', fd, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 120000 });
};
export const listarCargasERP = () => api.get('/conciliacion-erp/cargas');
export const listarConciliacionERP = (params = {}) => api.get('/conciliacion-erp', { params });
export const resumenConciliacionERP = (params = {}) => api.get('/conciliacion-erp/resumen', { params });
export const exportarConciliacionERPCsv = (params = {}) => api.get('/conciliacion-erp/export.csv', { params, responseType: 'blob' });

// Integración Mercado Libre (admin)
export const mlEstado = () => api.get('/ml/estado');
export const mlIniciarOauth = () => api.post('/ml/oauth/iniciar');
export const mlSync = (tipo = 'incremental') => api.post('/ml/sync', { tipo });
export const mlSyncAuto = (payload) => api.post('/ml/sync-auto', payload);
export const mlNotificaciones = (limit = 20) =>
  api.get('/webhooks/mercadolibre/recientes', { params: { limit } });
export const mlCuentas = () => api.get('/ml/cuentas');
export const mlSyncAutoCuenta = (cuenta, payload) =>
  api.patch(`/ml/cuentas/${encodeURIComponent(cuenta)}/sync-auto`, payload);
export const mlAsignarProveedorDeposito = (cuenta, storeId, proveedor_id) =>
  api.patch(`/ml/cuentas/${encodeURIComponent(cuenta)}/depositos/${encodeURIComponent(storeId)}`, { proveedor_id });
export const mlIniciarOauthCuenta = (cuenta) => api.post(`/ml/cuentas/${encodeURIComponent(cuenta)}/oauth/iniciar`);
export const mlSyncCuenta = (cuenta, tipo = 'incremental') =>
  api.post(`/ml/cuentas/${encodeURIComponent(cuenta)}/sync`, { tipo });

// Módulo 2 — Publicaciones masivas (admin). Excel -> Excel, no toca la API de ML.
export const pubProveedores = () => api.get('/publicaciones/proveedores');

export const pubAnalizar = (codigoBodega, catalogo, publicacionesML, imagenesCauplas, imagenesAg, tipoAg, imagenesVazlo, tipoVazlo,
  marketplace = 'ml', plantillaAmazon = null) => {
  const fd = new FormData();
  fd.append('codigo_bodega', codigoBodega);
  // Destino: 'ml' (Mercado Libre, default) o 'amazon' (exige la plantilla de Seller Central).
  fd.append('marketplace', marketplace);
  if (plantillaAmazon) fd.append('plantilla_amazon', plantillaAmazon);
  fd.append('catalogo', catalogo);
  if (publicacionesML) fd.append('publicaciones_ml', publicacionesML);
  if (imagenesCauplas) fd.append('imagenes_cauplas', imagenesCauplas);
  if (imagenesAg) fd.append('imagenes_ag', imagenesAg);
  if (imagenesVazlo) fd.append('imagenes_vazlo', imagenesVazlo);
  if (tipoAg) fd.append('tipo_ag', tipoAg);
  if (tipoVazlo) fd.append('tipo_vazlo', tipoVazlo);
  return api.post('/publicaciones/analizar', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 300000,
  });
};

export const pubGenerar = (payload) => {
  const fd = new FormData();
  Object.entries(payload).forEach(([k, v]) => {
    if (v !== null && v !== undefined) fd.append(k, v);
  });
  return api.post('/publicaciones/generar', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    responseType: 'blob',
    timeout: 300000,
  });
};

// Historial de plantillas generadas (últimos 30 días).
export const pubReportes = () => api.get('/publicaciones/reportes');
export const pubDescargarReporte = (id) =>
  api.get(`/publicaciones/reportes/${id}/descargar`, { responseType: 'blob', timeout: 120000 });

// Publicaciones Autozur: ambos archivos se procesan localmente. No usa la API de ML.
export const autozurAnalizar = (publicaciones, catalogo, modo = 'general') => {
  const fd = new FormData();
  fd.append('publicaciones', publicaciones);
  fd.append('catalogo', catalogo);
  fd.append('modo', modo);
  return api.post('/publicaciones-autozur/analizar', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    timeout: 300000,
  });
};

export const autozurGenerar = (sessionId, aprobadasRevision, excluidas) => {
  const fd = new FormData();
  fd.append('session_id', sessionId);
  fd.append('aprobadas_revision', JSON.stringify(aprobadasRevision));
  fd.append('excluidas', JSON.stringify(excluidas));
  return api.post('/publicaciones-autozur/generar', fd, {
    headers: { 'Content-Type': 'multipart/form-data' },
    responseType: 'blob',
    timeout: 300000,
  });
};

export const autozurDetalle = (sessionId, resultadoId) =>
  api.get(`/publicaciones-autozur/sesiones/${encodeURIComponent(sessionId)}/resultados/${resultadoId}`, {
    timeout: 120000,
  });

export default api;

// Actualización de stock: trabajos locales de Excel, sólo administradores.
export const stockAnalizar = (cuenta, exporte, archivos) => {
  const fd = new FormData();
  fd.append('cuenta', cuenta);
  fd.append('exporte', exporte);
  fd.append('proveedores', JSON.stringify(Object.keys(archivos)));
  Object.values(archivos).forEach(file => fd.append('stocks', file));
  return api.post('/actualizacion-stock/analizar', fd, { timeout: 300000 });
};
export const stockEstado = id => api.get(`/actualizacion-stock/${id}`);
export const stockResultados = (id, params) => api.get(`/actualizacion-stock/${id}/resultados`, { params });
export const stockGenerar = id => api.post(`/actualizacion-stock/${id}/generar`);
export const stockDescargar = (id, nombre) => api.get(`/actualizacion-stock/${id}/archivos/${nombre}`, { responseType: 'blob', timeout: 120000 });
