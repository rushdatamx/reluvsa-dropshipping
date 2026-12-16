import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import PageHeader from '../components/PageHeader';
import { actualizarDevolucion, anularEvidenciaDevolucion, descargarEvidenciaDevolucion, detalleDevolucion, exportarDevolucionesExcel, listarDevoluciones, subirEvidenciaDevolucion } from '../services/api';

const estadosLogisticos = [['en_camino', 'En camino'], ['todos', 'Todos'], ['preparacion', 'Preparación'], ['entregado', 'Entregado'], ['incidencia', 'Incidencia'], ['cancelado', 'Cancelado'], ['desconocido', 'Desconocido']];
const logistica = (valor) => estadosLogisticos.find(([key]) => key === valor)?.[1] || 'Desconocido';
const destino = (valor) => ({ seller_address: 'Vendedor', warehouse: 'Depósito de Mercado Libre' }[valor] || 'Destino desconocido');

const esEnvio = (item) => item.origen === 'envio';
const tipoCaso = (item) => esEnvio(item) ? 'No entregado' : 'Reclamo';
const subestados = { returned: 'Devuelto al remitente', returning_to_sender: 'En regreso al remitente', returned_to_hub: 'En regreso (en centro de distribución)', returning_to_hub: 'En regreso al centro de distribución', to_be_returned: 'Por devolver', return_to_sender: 'En regreso al remitente', returned_to_warehouse: 'Devuelto a bodega de ML', returning_to_warehouse: 'En regreso a bodega de ML', damaged: 'Dañado', lost: 'Extraviado', stolen: 'Robado', destroyed: 'Destruido', return_failed: 'Falló la devolución', pending_recovery: 'Pendiente de recuperar', delayed: 'Demorado' };
const estadoDevolucion = (item) => esEnvio(item) ? (subestados[item.estado_devolucion] || item.estado_devolucion) : item.estado_devolucion;

const fecha = (value) => value ? new Date(value).toLocaleString('es-MX', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/Monterrey' }) : 'Sin fecha';
// Fecha de vencimiento = el plazo vigente más cercano que calcula el backend
// (respuesta del reclamo abierto o revisión de la pieza devuelta).
const plazo = (item, ahora) => {
  if (esEnvio(item)) return { tipo: 'no_aplica', texto: 'No entregado: sin reclamo', color: 'text-gray-500' };
  const limite = Date.parse(item.vencimiento);
  if (!Number.isFinite(limite)) return item.estado_ml === 'opened'
    ? { tipo: 'sin_fecha', texto: 'Abierto: ML no informó fecha', color: 'text-gray-500' }
    : { tipo: 'cerrado', texto: 'Cerrado: sin acción pendiente', color: 'text-gray-500' };
  const restante = limite - ahora;
  const minutos = Math.max(1, Math.ceil(Math.abs(restante) / 60000));
  const duracion = minutos >= 1440 ? `${Math.floor(minutos / 1440)} d ${Math.floor((minutos % 1440) / 60)} h` : `${Math.floor(minutos / 60)} h ${minutos % 60} min`;
  return { tipo: restante <= 0 ? 'vencido' : 'pendiente', restante,
    texto: restante <= 0 ? `Vencido hace ${duracion}` : `Vence en ${duracion}`,
    color: restante <= 86400000 ? 'text-red-700' : restante <= 172800000 ? 'text-amber-700' : restante <= 259200000 ? 'text-yellow-800' : 'text-gray-600' };
};

// La pieza nunca regresa (retorno vencido/cancelado, paquete perdido…): se oculta por default.
const SinDevolucion = ({ item }) => item.devolucion_fisica === false
  ? <span className="block text-xs text-gray-600 mt-1"><span className="inline-block rounded bg-gray-200 px-1.5 py-0.5 font-medium text-gray-700">Sin devolución física</span> {item.sin_devolucion_motivo}</span>
  : null;

const responsables = { reluvsa: 'Responde RELUVSA', comprador: 'Turno del comprador', mediador: 'Turno de Mercado Libre', no_identificado: 'Responsable no informado' };
const quienVence = (item) => item.vencimiento_tipo === 'revision' ? 'Revisar pieza devuelta' : (responsables[item.vencimiento_responsable] || null);

// COMPLETA = Revisado + al menos una foto JPG/PNG activa + comentario (lo calcula el backend).
const FALTANTES = { revisado: 'revisado', foto: 'foto', comentario: 'comentario' };
const Completa = ({ item }) => item.completa
  ? <span className="inline-block rounded bg-green-100 px-1.5 py-0.5 text-xs font-semibold text-green-800">Completa</span>
  : <span><span className="inline-block rounded bg-gray-200 px-1.5 py-0.5 text-xs font-medium text-gray-700">Incompleta</span>
      <span className="block text-xs text-gray-500 mt-1">Falta: {(item.faltantes || []).map((f) => FALTANTES[f] || f).join(' · ')}</span></span>;

const mostrar = (value) => value === null || value === undefined || value === '' ? 'Sin dato' : value;

// "reluvsa" (valor interno) = el vendedor de esa cuenta: principal RELUVSA, secundaria NEREUS.
const vendedor = (item) => item.cuenta_ml === 'secundaria' ? 'NEREUS' : 'RELUVSA';
const actorMediacion = (item, actor) => actor === 'reluvsa' ? vendedor(item) : ({ cliente: 'Cliente', mercado_libre: 'Mercado Libre', no_identificado: 'No identificado' }[actor]);
const iniciador = (item) => esEnvio(item) ? 'No aplica' : (actorMediacion(item, item.mediacion_iniciada_por) || (item.mediacion_historial_consultado_en ? '—' : 'No identificado'));
// Reapertura (etapa recontact): p. ej. RELUVSA/NEREUS reporta la pieza devuelta.
const reabridor = (item) => esEnvio(item) ? 'No aplica' : (actorMediacion(item, item.mediacion_reabierta_por) || '—');
// El selector "Mediación" combina dos parámetros del backend: mediacion (con/sin) y mediacion_por (quién).
const MEDIACION_POR = new Set(['cliente', 'vendedor', 'mercado_libre']);

export default function Devoluciones() {
  const [filtros, setFiltros] = useState({ cuenta: '', almacen: '', mediacion: '', revisado: '', estado_logistico: 'en_camino', devolucion_fisica: 'si', fecha_desde: '', fecha_hasta: '', vencimiento: '', tipo: '', completa: '' });
  const [ahora, setAhora] = useState(Date.now);
  useEffect(() => {
    const actualizar = () => setAhora(Date.now());
    const timer = setInterval(actualizar, 60000);
    window.addEventListener('focus', actualizar);
    document.addEventListener('visibilitychange', actualizar);
    return () => { clearInterval(timer); window.removeEventListener('focus', actualizar); document.removeEventListener('visibilitychange', actualizar); };
  }, []);
  const [data, setData] = useState({ total: 0, ocultos_sin_devolucion: 0, sin_revisar: 0, completas: 0, sin_mediacion: 0, almacenes: [], items: [] });
  const [detalle, setDetalle] = useState(null);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [comentario, setComentario] = useState('');
  // El borrador del comentario se reinicia al abrir otro caso o al guardarse.
  useEffect(() => { setComentario(detalle?.comentario || ''); }, [detalle?.cuenta_ml, detalle?.claim_id, detalle?.comentario]);
  // campo null = el orden del backend: del más urgente (vencidos) al que le faltan más
  // días, luego abiertos sin fecha y al final cerrados / No entregado.
  const [orden, setOrden] = useState({ campo: null, direccion: 'asc' });
  // Arrastrar la tabla con el mouse para desplazarla (como scroll). Si hubo arrastre,
  // se anula el clic que soltaría el botón (no abre el detalle ni reordena).
  const tablaRef = useRef(null);
  const arrastre = useRef(null);
  const [arrastrando, setArrastrando] = useState(false);
  const iniciarArrastre = (e) => {
    if (e.button !== 0 || !tablaRef.current) return;
    e.preventDefault();
    arrastre.current = { x: e.clientX, y: e.clientY, left: tablaRef.current.scrollLeft, top: tablaRef.current.scrollTop, movido: false };
    const mover = (ev) => {
      const a = arrastre.current;
      if (!a) return;
      const dx = ev.clientX - a.x;
      const dy = ev.clientY - a.y;
      if (!a.movido && Math.abs(dx) + Math.abs(dy) > 5) { a.movido = true; setArrastrando(true); }
      if (a.movido) { tablaRef.current.scrollLeft = a.left - dx; tablaRef.current.scrollTop = a.top - dy; }
    };
    const soltar = () => {
      window.removeEventListener('mousemove', mover);
      window.removeEventListener('mouseup', soltar);
      setArrastrando(false);
      setTimeout(() => { arrastre.current = null; }, 0);
    };
    window.addEventListener('mousemove', mover);
    window.addEventListener('mouseup', soltar);
  };
  const anularClicTrasArrastre = (e) => {
    if (arrastre.current?.movido) { e.stopPropagation(); e.preventDefault(); }
  };

  const paramsDeFiltros = useCallback(() => {
    const params = Object.fromEntries(Object.entries(filtros).filter(([, v]) => v !== ''));
    if (MEDIACION_POR.has(params.mediacion)) { params.mediacion_por = params.mediacion; delete params.mediacion; }
    return params;
  }, [filtros]);
  const [exportando, setExportando] = useState(false);
  // El Excel usa los MISMOS filtros que la tabla y el orden por urgencia del backend.
  const exportar = async () => {
    setExportando(true);
    try {
      const { data: blob } = await exportarDevolucionesExcel(paramsDeFiltros());
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url; link.download = `devoluciones_${new Date().toISOString().slice(0, 10)}.xlsx`; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setError('');
    } catch (e) { setError('No se pudo exportar el Excel'); }
    finally { setExportando(false); }
  };

  const cargar = useCallback(async () => {
    try {
      const params = paramsDeFiltros();
      setData((await listarDevoluciones(params)).data);
      setError('');
    } catch (e) { setError(e.response?.data?.detail || 'No se pudieron cargar las devoluciones'); }
  }, [paramsDeFiltros]);
  useEffect(() => { cargar(); }, [cargar]);

  const abrir = async (item) => {
    try { setDetalle((await detalleDevolucion(item.cuenta_ml, item.claim_id)).data); setError(''); }
    catch (e) { setError(e.response?.data?.detail || 'No se pudo abrir el detalle'); }
  };
  const marcar = async (field, value) => {
    setSaving(true);
    try {
      await actualizarDevolucion(detalle.cuenta_ml, detalle.claim_id, { [field]: value });
      await abrir(detalle);  // el PATCH no trae las evidencias: se recarga el detalle completo
      await cargar();
    } catch (e) { setError(e.response?.data?.detail || 'No se pudo guardar'); }
    finally { setSaving(false); }
  };
  const subir = async (files) => {
    if (!files.length) return;
    setSaving(true);
    try {
      for (const file of files) await subirEvidenciaDevolucion(detalle.cuenta_ml, detalle.claim_id, file);
      await abrir(detalle);
    } catch (e) { setError(e.response?.data?.detail || 'No se pudo subir la evidencia'); }
    finally { setSaving(false); }
  };
  const anular = async (archivo, anulada) => {
    let motivo;
    if (anulada) {
      motivo = window.prompt(`Motivo para anular «${archivo.nombre_original}» (el archivo no se borra):`);
      if (motivo === null) return;
      if (!motivo.trim()) { setError('Indica el motivo para anular la evidencia'); return; }
    }
    setSaving(true);
    try {
      setDetalle((await anularEvidenciaDevolucion(detalle.cuenta_ml, detalle.claim_id, archivo.id, { anulada, motivo })).data);
      await cargar();
      setError('');
    } catch (e) { setError(e.response?.data?.detail || 'No se pudo actualizar la evidencia'); }
    finally { setSaving(false); }
  };
  const descargar = async (archivo) => {
    try {
      const response = await descargarEvidenciaDevolucion(detalle.cuenta_ml, detalle.claim_id, archivo.id);
      const url = URL.createObjectURL(response.data);
      const link = document.createElement('a'); link.href = url; link.download = archivo.nombre_original; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { setError('No se pudo descargar la evidencia'); }
  };
  const filtro = (key, label, values) => <label className="text-sm text-gray-600">{label}
    <select className="ml-2 border rounded px-2 py-1 bg-white" value={filtros[key]}
      onChange={(e) => setFiltros({ ...filtros, [key]: e.target.value })}>
      {values.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
    </select>
  </label>;
  const almacenes = data.almacenes || [];
  const itemsFiltrados = data.items;
  const resumenPlazo = (item) => { const estado = plazo(item, ahora); const quien = item.vencimiento ? quienVence(item) : null; return <>
    <span className={`block text-xs mt-1 ${estado.color}`}>{estado.texto}</span>
    {quien && <span className="block text-xs text-gray-600">{quien}</span>}
  </>; };
  const itemsOrdenados = useMemo(() => {
    if (!orden.campo) return itemsFiltrados;
    const camposFecha = new Set(['vencimiento', 'fecha_albaran']);
    const camposBooleanos = new Set(['mediacion', 'revisado']);
    const collator = new Intl.Collator('es-MX', { numeric: true, sensitivity: 'base' });
    const valor = (item, campo) => {
      if (campo === 'mediacion_iniciada_por') return iniciador(item);
      if (campo === 'mediacion_reabierta_por') return reabridor(item);
      if (campo === 'numero_venta') return item.numero_venta;
      if (campo === 'estado') return item.estado_devolucion || item.estado_ml;
      if (campo === 'origen') return tipoCaso(item);
      if (campo === 'completa') return item.completa ? 'Completa' : 'Incompleta';
      if (campo === 'estado_devolucion') return estadoDevolucion(item);
      return item[campo];
    };
    return [...itemsFiltrados].sort((a, b) => {
      const av = valor(a, orden.campo);
      const bv = valor(b, orden.campo);
      const aVacio = av === null || av === undefined || av === '';
      const bVacio = bv === null || bv === undefined || bv === '';
      if (aVacio || bVacio) return aVacio === bVacio ? 0 : (aVacio ? 1 : -1);
      let comparacion;
      if (camposFecha.has(orden.campo)) {
        comparacion = (Date.parse(av) || 0) - (Date.parse(bv) || 0);
      } else if (camposBooleanos.has(orden.campo)) {
        comparacion = Number(Boolean(av)) - Number(Boolean(bv));
      } else {
        comparacion = collator.compare(String(av), String(bv));
      }
      return orden.direccion === 'asc' ? comparacion : -comparacion;
    });
  }, [itemsFiltrados, orden]);

  const ordenarPor = (campo) => setOrden((actual) => ({
    campo,
    direccion: actual.campo === campo
      ? (actual.direccion === 'asc' ? 'desc' : 'asc')
      : (campo === 'fecha_albaran' ? 'desc' : 'asc'),
  }));
  const encabezado = (texto, campo) => <th key={campo} aria-sort={orden.campo === campo ? (orden.direccion === 'asc' ? 'ascending' : 'descending') : 'none'} className="p-3 whitespace-nowrap sticky top-0 z-10 bg-gray-50 border-b">
    <button type="button" title="Ordenar ascendente / descendente" onClick={() => ordenarPor(campo)} className="inline-flex items-center gap-1 font-semibold hover:text-blue-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded">
      {texto}<span aria-hidden="true" className="text-xs text-gray-500">{orden.campo === campo ? (orden.direccion === 'asc' ? '↑' : '↓') : '↕'}</span>
    </button>
  </th>;

  return <div>
    <PageHeader title="Devoluciones" subtitle="Seguimiento logístico de devoluciones · Casos iniciados desde el 7 de diciembre de 2026" />
    {error && <p role="alert" className="mb-4 rounded bg-red-50 text-red-700 p-3">{error}</p>}
    <div className="flex flex-wrap gap-4 mb-4">
      {filtro('estado_logistico', 'Estado logístico', [
        estadosLogisticos[0], ['entregado_al_vendedor', 'Entregado al vendedor'], ...estadosLogisticos.slice(1),
      ])}
      {filtro('devolucion_fisica', 'Devolución física', [['si', 'Sí (devoluciones reales)'], ['no', 'Sin devolución física'], ['todas', 'Todas']])}
      {filtro('tipo', 'Tipo', [['', 'Todos'], ['reclamo', 'Reclamo'], ['no_entregado', 'No entregado']])}
      {filtro('cuenta', 'Cuenta', [['', 'Todas'], ['principal', 'Principal'], ['secundaria', 'Secundaria']])}
      {filtro('almacen', 'Almacén', [['', 'Todos'], ...almacenes.map((a) => [a, a])])}
      {filtro('mediacion', 'Mediación', [['', 'Todas'], ['true', 'Con mediación'], ['false', 'Sin mediación'], ['cliente', 'Abierta por el cliente'], ['vendedor', 'Abierta o reabierta por RELUVSA/NEREUS'], ['mercado_libre', 'Abierta por Mercado Libre']])}
      {filtro('revisado', 'Revisado', [['', 'Todos'], ['true', 'Revisado'], ['false', 'Sin revisar']])}
      {filtro('completa', 'Completa', [['', 'Todas'], ['si', 'Completas'], ['no', 'Incompletas']])}
      {filtro('vencimiento', 'Vencimiento', [['', 'Todos'], ['24', 'Próximas 24 horas'], ['48', 'Próximas 48 horas'], ['72', 'Próximas 72 horas'], ['vencido', 'Vencidos'], ['sin_fecha', 'Sin fecha informada']])}
      {[['fecha_desde', 'Solicitud desde'], ['fecha_hasta', 'Solicitud hasta']].map(([key, label]) => <label key={key} className="text-sm text-gray-600">{label}
        <input type="date" className="ml-2 border rounded px-2 py-1" value={filtros[key]} onChange={(e) => setFiltros({ ...filtros, [key]: e.target.value })} />
      </label>)}
    </div>
    <p className="text-xs text-gray-500 mb-3">Plazo para responder informado por ML · Horario de Monterrey · Última consulta logística del conjunto: {data.logistica_consultada_en ? fecha(data.logistica_consultada_en) : 'Pendiente de consulta en uno o más casos'}. Refresco cada seis horas; cada caso muestra la fecha de sus datos.</p>
    <div className="flex flex-wrap items-center gap-4 text-sm mb-4"><strong>{data.total} casos</strong><span>{data.sin_revisar} sin revisar</span><span>{data.completas} completas</span><span>{data.sin_mediacion} sin mediación</span>
      {data.ocultos_sin_devolucion > 0 && <button type="button" className="text-gray-500 underline hover:text-blue-700" onClick={() => setFiltros({ ...filtros, devolucion_fisica: 'todas' })}>{data.ocultos_sin_devolucion} sin devolución física ocultos · ver</button>}
      <button type="button" onClick={exportar} disabled={exportando || !data.total}
        title="Descarga los casos con los filtros actuales, ordenados por urgencia"
        className="ml-auto rounded border border-gray-300 bg-white px-3 py-1.5 font-medium text-gray-800 hover:bg-gray-50 disabled:opacity-50">
        {exportando ? 'Exportando…' : 'Exportar Excel'}
      </button></div>
    <p className="text-xs text-gray-500 mb-2">Haz clic en el título de una columna para ordenar (ascendente / descendente). Arrastra la tabla con el mouse para desplazarte.</p>
    <div ref={tablaRef} onMouseDown={iniciarArrastre} onClickCapture={anularClicTrasArrastre}
      className={`overflow-auto max-h-[75vh] bg-white rounded-lg border select-none ${arrastrando ? 'cursor-grabbing' : 'cursor-grab'}`}>
      <table className="min-w-full text-sm"><thead className="bg-gray-50 text-left"><tr>
        {encabezado('Tipo', 'origen')}{encabezado('Cuenta', 'cuenta_ml')}{encabezado('Venta', 'numero_venta')}{encabezado('SKU', 'sku')}{encabezado('Fecha de vencimiento', 'vencimiento')}{encabezado('Albarán', 'albaran')}{encabezado('Fecha albarán', 'fecha_albaran')}{encabezado('Estado logístico', 'estado_logistico')}{encabezado('Reclamo', 'estado_ml')}{encabezado('Devolución', 'estado_devolucion')}{encabezado('Mediación', 'mediacion')}{encabezado('Mediación iniciada por', 'mediacion_iniciada_por')}{encabezado('Reabierta por', 'mediacion_reabierta_por')}{encabezado('Revisión', 'revisado')}{encabezado('Completa', 'completa')}
      </tr></thead><tbody>{itemsOrdenados.map((item) => <tr key={`${item.cuenta_ml}-${item.claim_id}`} className={`border-t hover:bg-gray-50 ${arrastrando ? '' : 'cursor-pointer'}`} onClick={() => abrir(item)}>
        <td className="p-3 whitespace-nowrap"><span className={esEnvio(item) ? 'text-amber-800 font-medium' : ''}>{tipoCaso(item)}</span><SinDevolucion item={item} /></td>
        <td className="p-3">{item.cuenta_ml === 'principal' ? 'Principal' : 'Secundaria'}</td>
        <td className="p-3 font-medium">{item.numero_venta || 'Pendiente de identificar'}{item.sin_cruce && item.numero_venta ? <span className="block text-xs text-amber-700">Sin cruce local</span> : null}</td>
        <td className="p-3">{mostrar(item.sku)}</td>
        <td className="p-3 whitespace-nowrap">{item.vencimiento ? fecha(item.vencimiento) : '—'}{resumenPlazo(item)}</td><td className="p-3">{mostrar(item.albaran)}</td>
        <td className="p-3">{item.fecha_albaran || 'Sin fecha'}</td><td className="p-3"><span className={item.estado_logistico === 'en_camino' ? 'text-blue-700 font-semibold' : 'font-medium'}>{logistica(item.estado_logistico)}</span>
          {(item.envios || []).filter(e => e.estado_logistico === 'entregado').map((e, idx) => <span key={idx} className="block text-xs text-gray-600">Entregado a {destino(e.destino)}</span>)}
          <span className="block text-xs text-gray-500">Consulta: {item.logistica_consultada_en ? fecha(item.logistica_consultada_en) : 'Pendiente'}</span></td>
        <td className="p-3">{esEnvio(item) ? 'No aplica' : mostrar(item.estado_ml)}</td><td className="p-3">{mostrar(estadoDevolucion(item))}</td>
        <td className="p-3">{esEnvio(item) ? 'No aplica' : item.mediacion ? 'Con mediación' : 'Sin mediación'}</td><td className="p-3">{iniciador(item)}</td><td className="p-3">{reabridor(item)}</td><td className="p-3">{item.revisado ? 'Revisado' : 'Sin revisar'}</td><td className="p-3 whitespace-nowrap"><Completa item={item} /></td>
      </tr>)}</tbody></table>
      {!itemsFiltrados.length && <p className="p-6 text-gray-500">No hay devoluciones para estos filtros.</p>}
    </div>
    {detalle && <div className="fixed inset-0 z-50 bg-black/40 flex justify-end" onClick={() => setDetalle(null)}>
      <section className="bg-white w-full max-w-2xl h-full overflow-y-auto p-6 shadow-xl" onClick={(e) => e.stopPropagation()}>
        <div className="flex justify-between items-start"><div><h2 className="text-xl font-bold">{esEnvio(detalle) ? `No entregado · envío ${detalle.shipment_id}` : `Devolución ${detalle.claim_id}`}</h2>
          <p className="text-sm text-gray-500">{detalle.cuenta_ml} · Venta {detalle.numero_venta || 'pendiente de identificar'}</p></div>
          <button onClick={() => setDetalle(null)} className="text-gray-500 text-xl" aria-label="Cerrar">×</button></div>
        <dl className="grid grid-cols-2 gap-3 my-6 text-sm">
          <div><dt className="text-gray-500">Estado logístico</dt><dd>{logistica(detalle.estado_logistico)}<SinDevolucion item={detalle} /></dd></div>
          <div><dt className="text-gray-500">Última consulta satisfactoria</dt><dd>{detalle.logistica_consultada_en ? fecha(detalle.logistica_consultada_en) : 'Pendiente'}</dd></div>
          <div><dt className="text-gray-500">Tipo</dt><dd>{esEnvio(detalle) ? 'No entregado (sin reclamo: ML canceló la venta y regresa el paquete)' : 'Reclamo'}</dd></div>
          <div><dt className="text-gray-500">Estado del reclamo</dt><dd>{esEnvio(detalle) ? 'No aplica' : mostrar(detalle.estado_ml)}</dd></div>
          <div><dt className="text-gray-500">{esEnvio(detalle) ? 'Estado del envío' : 'Estado de la devolución'}</dt><dd>{mostrar(estadoDevolucion(detalle))}</dd></div>
          {esEnvio(detalle) ? <>
            <div><dt className="text-gray-500">Despachado</dt><dd>{fecha(detalle.fechas_envio?.despachado)}</dd></div>
            <div><dt className="text-gray-500">Declarado no entregado</dt><dd>{fecha(detalle.fechas_envio?.no_entregado)}</dd></div>
            <div><dt className="text-gray-500">Devuelto al remitente</dt><dd>{detalle.fechas_envio?.devuelto ? fecha(detalle.fechas_envio.devuelto) : 'Aún no'}</dd></div>
          </> : null}
          <div><dt className="text-gray-500">Mediación iniciada por</dt><dd>{esEnvio(detalle) ? 'No aplica' : `${iniciador(detalle)} · ${fecha(detalle.mediacion_fecha_apertura)}`}</dd></div>
          <div><dt className="text-gray-500">Mediación reabierta por</dt><dd>{esEnvio(detalle) ? 'No aplica' : detalle.mediacion_reabierta_por ? `${reabridor(detalle)} · ${fecha(detalle.mediacion_fecha_reapertura)}` : 'No se reabrió'}</dd></div>
          <div><dt className="text-gray-500">Acción pendiente</dt><dd>{esEnvio(detalle) ? 'No aplica' : mostrar(detalle.accion_pendiente)}</dd></div>
          <div><dt className="text-gray-500">Fecha de vencimiento</dt><dd>{detalle.vencimiento ? fecha(detalle.vencimiento) : '—'}{resumenPlazo(detalle)}</dd></div>
          <div><dt className="text-gray-500">Unidades reclamadas</dt><dd>{mostrar(detalle.unidades_reclamadas)}</dd></div>
          <div><dt className="text-gray-500">{esEnvio(detalle) ? 'Motivo de cancelación' : 'Motivo'}</dt><dd>{mostrar(detalle.motivo)}</dd></div>
          <div><dt className="text-gray-500">Almacén</dt><dd>{mostrar(detalle.almacen)}</dd></div>
          <div><dt className="text-gray-500">Albarán</dt><dd>{mostrar(detalle.albaran)}</dd></div>
          <div><dt className="text-gray-500">Fecha de albarán</dt><dd>{detalle.fecha_albaran || 'Sin fecha'}</dd></div>
        </dl>
        {detalle.detalle && <p className="my-4 text-sm">{detalle.detalle}</p>}
        <h3 className="font-semibold mb-2">Envíos de la devolución</h3>
        <ul className="mb-6 text-sm space-y-2">{(detalle.envios || []).map((envio, idx) => <li key={idx} className="border rounded p-3">
          <strong>{logistica(envio.estado_logistico)}</strong> · {destino(envio.destino)}
          <p>Envío: {mostrar(envio.id)} · Tipo: {envio.tipo === 'no_entregado' ? 'Envío original no entregado' : mostrar(envio.tipo)} · Estado ML: {mostrar(subestados[envio.estado] || envio.estado)}</p>
          <p>Seguimiento: {mostrar(envio.seguimiento)}</p>
          {envio.estado_logistico === 'entregado' && envio.destino === 'warehouse' && <p className="text-amber-700">Entrega al depósito de Mercado Libre; recepción del proveedor sin confirmar.</p>}
        </li>)}</ul>
        {!detalle.envios?.length && <p className="text-sm text-gray-500 mb-4">Mercado Libre no informó envíos. No se puede confirmar movimiento.</p>}
        <h3 className="font-semibold mb-2">Productos</h3>
        <ul className="mb-6 text-sm space-y-1">{(detalle.productos.length ? detalle.productos : detalle.ventas).map((p, idx) =>
          <li key={idx} className="border rounded p-2">{mostrar(p.sku)} · {mostrar(p.titulo)}{p.unidades_vendidas ? ` · ${p.unidades_vendidas} vendidas` : ''}</li>)}</ul>
        <h3 className="font-semibold mb-2">Estado de la devolución</h3>
        <div className="mb-4 rounded border p-3 text-sm">
          <div className="mb-2"><Completa item={detalle} /></div>
          <ul className="space-y-1">
            {[['revisado', 'Marcada como revisada'], ['foto', 'Al menos una foto (JPG o PNG) anexada'], ['comentario', 'Comentario capturado']].map(([clave, texto]) => {
              const ok = !(detalle.faltantes || []).includes(clave);
              return <li key={clave} className={ok ? 'text-green-700' : 'text-gray-500'}>{ok ? '✓' : '✗'} {texto}</li>;
            })}
          </ul>
        </div>
        <h3 className="font-semibold mb-2">Comentario</h3>
        <textarea className="w-full border rounded p-2 text-sm" rows={3} maxLength={2000} disabled={saving}
          value={comentario} onChange={(e) => setComentario(e.target.value)} placeholder="Qué se revisó, estado de la pieza, acuerdos… (sin datos del comprador)" />
        <div className="flex items-center gap-3 mb-6 mt-1">
          <button type="button" disabled={saving || comentario.trim() === (detalle.comentario || '').trim()}
            onClick={() => marcar('comentario', comentario)} className="border rounded px-3 py-1.5 text-sm disabled:opacity-50">Guardar comentario</button>
          <span className="text-xs text-gray-500">{detalle.comentario_fecha ? `Última edición: ${detalle.comentario_usuario} · ${fecha(detalle.comentario_fecha)}` : 'Sin comentario'} · {comentario.length}/2000</span>
        </div>
        <div className="flex gap-3 mb-2">
          <button disabled={saving} onClick={() => marcar('revisado', !detalle.revisado)} className="border rounded px-3 py-2 text-sm">{detalle.revisado ? 'Revisado ✓' : 'Sin revisar'}</button>
        </div>
        <p className="text-xs text-gray-500 mb-6">Mediación: {esEnvio(detalle) ? 'No aplica (sin reclamo)' : detalle.mediacion ? 'Con mediación (estado derivado de Mercado Libre)' : 'Sin mediación (estado derivado de Mercado Libre)'}. Último cambio interno: {detalle.seguimiento_usuario || 'Sin cambios'} · {fecha(detalle.seguimiento_fecha)}.</p>
        <h3 className="font-semibold mb-2">Evidencia</h3>
        <p className="text-xs text-gray-500 mb-2">JPG, PNG o PDF · máximo 10 MB cada uno · 10 archivos activos por caso · Sólo JPG/PNG cuentan como foto. Un archivo subido por error se anula (no se borra).</p>
        <input type="file" accept="image/jpeg,image/png,application/pdf" multiple disabled={saving} onChange={(e) => { subir([...e.target.files]); e.target.value = ''; }} />
        <ul className="mt-3 text-sm space-y-2">{(detalle.evidencias || []).map((a) => <li key={a.id} className={a.anulada_en ? 'text-gray-400' : ''}>
          <button className={`underline ${a.anulada_en ? 'line-through text-gray-400' : 'text-blue-700'}`} onClick={() => descargar(a)}>{a.nombre_original}</button>
          {' '}<span className="text-gray-500">· {a.es_foto ? 'Foto' : 'PDF (no cuenta como foto)'} · {a.usuario} · {fecha(a.creado_en)}</span>
          {' '}<button type="button" disabled={saving} onClick={() => anular(a, !a.anulada_en)} className="ml-1 text-xs border rounded px-2 py-0.5 text-gray-700 disabled:opacity-50">{a.anulada_en ? 'Restaurar' : 'Anular'}</button>
          {a.anulada_en && <span className="block text-xs">Anulada por {a.anulada_por} · {fecha(a.anulada_en)} · Motivo: {a.anulada_motivo}</span>}
        </li>)}</ul>
      </section>
    </div>}
  </div>;
}
