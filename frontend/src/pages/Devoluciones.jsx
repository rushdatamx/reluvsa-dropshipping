import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import PageHeader from '../components/PageHeader';
import { detalleDevolucion, exportarDevolucionesExcel, listarDevoluciones } from '../services/api';
import DetalleDevolucion from '../components/devoluciones/DetalleDevolucion';
import PestanasDevoluciones from '../components/devoluciones/PestanasDevoluciones';
import useArrastreTabla from '../components/devoluciones/useArrastreTabla';
import { Completa, Incidencia, MEDIACION_POR, OPCIONES_INCIDENCIA, OPCION_NUESTRAS, ResumenPlazo, SinDevolucion, destino, esEnvio, estadoDevolucion, estadosLogisticos, fecha, iniciador, logistica, mediacionNuestra, mostrar, reabridor, tipoCaso } from '../components/devoluciones/formato';

const hoyMonterrey = () => new Intl.DateTimeFormat('en-CA', { timeZone: 'America/Monterrey' }).format(new Date());
const fechaCorta = (iso) => { const [a, m, d] = iso.split('-'); return `${d}/${m}/${a}`; };

const VENCIMIENTOS = new Set(['hoy', 'por_vencer', 'vencido']);

// vista 'nuestras' (principal) = sólo mediaciones que abrió o reabrió RELUVSA/NEREUS, o
// marcadas por el equipo; 'todas' = la lista completa. El recorte lo hace el backend.
export default function Devoluciones({ vista = 'todas' }) {
  const nuestras = vista === 'nuestras';
  const [query] = useSearchParams();
  const vencimientoInicial = !nuestras && VENCIMIENTOS.has(query.get('vencimiento')) ? query.get('vencimiento') : '';
  const cuentaInicial = !nuestras && ['principal', 'secundaria'].includes(query.get('cuenta')) ? query.get('cuenta') : '';
  const [filtros, setFiltros] = useState({ cuenta: cuentaInicial, almacen: '', mediacion: '', revision: '', 
    // Nuestras mediaciones casi siempre son de piezas ya entregadas: «En camino» las escondería.
    estado_logistico: nuestras || vencimientoInicial ? 'todos' : 'en_camino', devolucion_fisica: nuestras ? 'todas' : 'si',
    fecha_desde: '', fecha_hasta: '', vencimiento: vencimientoInicial, tipo: '', incidencia_marcada: '', revisado_desde: '', revisado_hasta: '' });
  const [ahora, setAhora] = useState(Date.now);
  useEffect(() => {
    const actualizar = () => setAhora(Date.now());
    const timer = setInterval(actualizar, 60000);
    window.addEventListener('focus', actualizar);
    document.addEventListener('visibilitychange', actualizar);
    return () => { clearInterval(timer); window.removeEventListener('focus', actualizar); document.removeEventListener('visibilitychange', actualizar); };
  }, []);
  const [data, setData] = useState({ total: 0, resumen: null, ocultos_sin_devolucion: 0, almacenes: [], items: [] });
  const [detalle, setDetalle] = useState(null);
  const [error, setError] = useState('');
  // campo null = el orden del backend: del más urgente (vencidos) al que le faltan más
  // días, luego abiertos en turno de la otra parte y al final revisados / cerrados / No entregado.
  const [orden, setOrden] = useState({ campo: null, direccion: 'asc' });
  const { tablaRef, arrastrando, iniciarArrastre, anularClicTrasArrastre } = useArrastreTabla();

  const paramsDeFiltros = useCallback(() => {
    const params = Object.fromEntries(Object.entries(filtros).filter(([, v]) => v !== ''));
    if (MEDIACION_POR.has(params.mediacion)) { params.mediacion_por = params.mediacion; delete params.mediacion; }
    return { ...params, vista };
  }, [filtros, vista]);
  const [exportando, setExportando] = useState(false);
  // El Excel usa los MISMOS filtros que la tabla y el orden por urgencia del backend.
  const exportar = async () => {
    setExportando(true);
    try {
      const { data: blob } = await exportarDevolucionesExcel(paramsDeFiltros());
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url; link.download = `${nuestras ? 'mediaciones_nuestras' : 'devoluciones'}_${new Date().toISOString().slice(0, 10)}.xlsx`; link.click();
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
  const filtro = (key, label, values) => <label className="text-sm text-gray-600">{label}
    <select className="ml-2 border rounded px-2 py-1 bg-white" value={filtros[key]}
      onChange={(e) => setFiltros({ ...filtros, [key]: e.target.value,
        // Lo que está por vencer o tiene incidencia ya llegó: el default «En camino» lo escondería.
        ...(['vencimiento', 'incidencia_marcada'].includes(key) && e.target.value ? { estado_logistico: 'todos' } : {}) })}>
      {values.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
    </select>
  </label>;
  const almacenes = data.almacenes || [];
  // Tarjetas de conteo: cuentan TODO el periodo (fechas + cuenta + devolución física),
  // sin los demás filtros. Un clic limpia esos filtros y aplica el de la tarjeta.
  const BASE_TARJETA = { almacen: '', mediacion: '', revision: '', vencimiento: '', tipo: '', incidencia_marcada: '', estado_logistico: 'todos', revisado_desde: '', revisado_hasta: '' };
  const resumen = data.resumen || {};
  // Fecha de revisión (2026-12-22): el día en que se marcó Revisado en el portal, en hora
  // de Monterrey. Con fecha de revisión, el estado logístico pasa a «Todos»: lo revisado
  // casi siempre ya llegó y el default «En camino» lo escondería.
  const hoy = hoyMonterrey();
  const rangoRevision = filtros.revisado_desde || filtros.revisado_hasta
    ? { revisado_desde: filtros.revisado_desde, revisado_hasta: filtros.revisado_hasta }
    : { revisado_desde: hoy, revisado_hasta: hoy };
  const cambiarRevision = (cambios) => setFiltros((actual) => {
    const siguiente = { ...actual, ...cambios };
    if (siguiente.revisado_desde || siguiente.revisado_hasta) siguiente.estado_logistico = 'todos';
    return siguiente;
  });
  const rd = resumen.revisadas_rango_desde;
  const rh = resumen.revisadas_rango_hasta;
  const tituloRevisadasRango = rd && rd === rh
    ? (rd === hoy ? 'Revisadas hoy' : `Revisadas el ${fechaCorta(rd)}`)
    : `Revisadas ${rd ? `del ${fechaCorta(rd)}` : 'hasta'} ${rh ? `${rd ? 'al' : ''} ${fechaCorta(rh)}` : 'en adelante'}`;
  const tarjetas = [
    ['Total', resumen.total, {}, null],
    ...(nuestras ? [] : [
      ['En mediación', resumen.mediacion, { mediacion: 'true' }, null],
      ['Mediaciones nuestras', resumen.mediacion_nuestra, { mediacion: 'vendedor' }, 'Detectadas por ML o marcadas'],
    ]),
    ['Revisadas', resumen.revisadas, { revision: 'revisado' }, `${resumen.completas ?? 0} completadas`],
    ['Sin revisar', resumen.sin_revisar, { revision: 'sin_revisar' }, null],
    ['Completadas', resumen.completas, { revision: 'completado' }, 'Revisado + foto + comentario'],
    ['Con incidencia', resumen.incidencia_marcada, { incidencia_marcada: 'true' }, 'Marcadas por el equipo'],
    ['Incidencia logística', resumen.incidencia, { estado_logistico: 'incidencia' }, 'Perdido, dañado o regreso fallido'],
    [tituloRevisadasRango, resumen.revisadas_rango, rangoRevision, 'Por fecha en que se marcó Revisado'],
  ];
  const tarjetaActiva = (cambios) => Object.entries({ ...BASE_TARJETA, ...cambios }).every(([k, v]) => filtros[k] === v);
  const otras = data.otras_por_atender || {};
  const enlaceOtras = (vencimiento) => `/devoluciones/todas?${new URLSearchParams({ vencimiento, ...(filtros.cuenta ? { cuenta: filtros.cuenta } : {}) })}`;
  const itemsFiltrados = data.items;
  const itemsOrdenados = useMemo(() => {
    if (!orden.campo) return itemsFiltrados;
    const camposFecha = new Set(['vencimiento', 'fecha_albaran', 'mediacion_nuestra_fecha']);
    const camposBooleanos = new Set(['mediacion', 'revisado', 'incidencia_marcada']);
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
      : (['fecha_albaran', 'mediacion_nuestra_fecha'].includes(campo) ? 'desc' : 'asc'),
  }));
  const encabezado = (texto, campo) => <th key={campo} aria-sort={orden.campo === campo ? (orden.direccion === 'asc' ? 'ascending' : 'descending') : 'none'} className="p-3 whitespace-nowrap sticky top-0 z-10 bg-gray-50 border-b">
    <button type="button" title="Ordenar ascendente / descendente" onClick={() => ordenarPor(campo)} className="inline-flex items-center gap-1 font-semibold hover:text-blue-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded">
      {texto}<span aria-hidden="true" className="text-xs text-gray-500">{orden.campo === campo ? (orden.direccion === 'asc' ? '↑' : '↓') : '↕'}</span>
    </button>
  </th>;

  return <div>
    <PageHeader title={nuestras ? 'Mediaciones nuestras' : 'Devoluciones'} subtitle={nuestras
      ? 'Sólo mediaciones abiertas o reabiertas por RELUVSA / NEREUS, o marcadas por el equipo · Desde el 7 de diciembre de 2026'
      : 'Seguimiento logístico de devoluciones · Casos iniciados desde el 7 de diciembre de 2026, y anteriores con mediación nuestra desde esa fecha'} />
    <PestanasDevoluciones />
    {nuestras && (otras.por_vencer > 0 || otras.vencidos > 0) && <p className="mb-4 rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
      En «Todas las devoluciones» hay casos sin revisar con plazo de Mercado Libre:{' '}
      {otras.por_vencer > 0 && <Link className="font-semibold underline" to={enlaceOtras('por_vencer')}>{otras.por_vencer} por vencer</Link>}
      {otras.por_vencer > 0 && otras.vencidos > 0 && ' y '}
      {otras.vencidos > 0 && <Link className="font-semibold underline" to={enlaceOtras('vencido')}>{otras.vencidos} {otras.vencidos === 1 ? 'vencido' : 'vencidos'}</Link>}.
    </p>}
    {error && <p role="alert" className="mb-4 rounded bg-red-50 text-red-700 p-3">{error}</p>}
    <section className="mb-5 rounded-lg border bg-white p-4">
      <div className="flex flex-wrap items-center gap-4 mb-3">
        <h2 className="text-sm font-semibold text-gray-800">Conteo del periodo</h2>
        {[['fecha_desde', 'Solicitud desde'], ['fecha_hasta', 'Solicitud hasta']].map(([key, label]) => <label key={key} className="text-sm text-gray-600">{label}
          <input type="date" className="ml-2 border rounded px-2 py-1" value={filtros[key]} onChange={(e) => setFiltros({ ...filtros, [key]: e.target.value })} />
        </label>)}
        {filtro('cuenta', 'Cuenta', [['', 'Todas'], ['principal', 'Principal'], ['secundaria', 'Secundaria']])}
      </div>
      <div className="grid grid-cols-2 sm:grid-cols-4 lg:grid-cols-5 gap-3">
        {tarjetas.map(([titulo, valor, cambios, nota]) => <button key={titulo} type="button"
          onClick={() => setFiltros({ ...filtros, ...BASE_TARJETA, ...cambios })}
          title="Ver estos casos en la tabla"
          className={`text-left rounded-lg border px-3 py-2 transition hover:border-gray-400 ${tarjetaActiva(cambios) ? 'border-reluvsa-black ring-2 ring-reluvsa-yellow bg-[#FFFBE0]' : 'bg-gray-50'}`}>
          <span className="block text-xs text-gray-600">{titulo}</span>
          <span className="block text-2xl font-bold text-gray-900">{valor ?? '—'}</span>
          {nota && <span className="block text-[11px] text-gray-500">{nota}</span>}
        </button>)}
      </div>
      <p className="mt-2 text-xs text-gray-500">Cuenta los casos con solicitud en el rango de fechas y la cuenta elegidos{filtros.devolucion_fisica === 'si' ? ', sólo devoluciones físicas' : ''}; no depende de los demás filtros. Haz clic en una tarjeta para ver esos casos en la tabla.</p>
    </section>
    <div className="flex flex-wrap gap-4 mb-4">
      {filtro('estado_logistico', 'Estado logístico', [
        estadosLogisticos[0], ['entregado_al_vendedor', 'Entregado al vendedor'], ...estadosLogisticos.slice(1),
      ])}
      {filtro('devolucion_fisica', 'Devolución física', [['si', 'Sí (devoluciones reales)'], ['no', 'Sin devolución física'], ['todas', 'Todas']])}
      {!nuestras && filtro('tipo', 'Tipo', [['', 'Todos'], ['reclamo', 'Reclamo'], ['no_entregado', 'No entregado']])}
      {filtro('almacen', 'Almacén', [['', 'Todos'], ...almacenes.map((a) => [a, a])])}
      {!nuestras && filtro('mediacion', 'Mediación', [['', 'Todas'], ['true', 'Con mediación'], ['false', 'Sin mediación'], ['cliente', 'Abierta por el cliente'], OPCION_NUESTRAS, ['mercado_libre', 'Abierta por Mercado Libre']])}
      {filtro('revision', 'Revisión', [['', 'Todos'], ['sin_revisar', 'Sin revisar'], ['revisado', 'Revisado (todos)'], ['revisado_incompleto', 'Revisado, falta foto o comentario'], ['completado', 'Completado']])}
      {filtro('incidencia_marcada', 'Incidencia', OPCIONES_INCIDENCIA)}
      {filtro('vencimiento', 'Vencimiento', [['', 'Todos'], ['hoy', 'Vence hoy'], ['por_vencer', 'Por vencer'], ['vencido', 'Vencidos']])}
      <div className="flex flex-wrap items-center gap-2 text-sm text-gray-600">
        {[['revisado_desde', 'Revisado desde'], ['revisado_hasta', 'Revisado hasta']].map(([key, label]) => <label key={key}>{label}
          <input type="date" className="ml-2 border rounded px-2 py-1" value={filtros[key]} onChange={(e) => cambiarRevision({ [key]: e.target.value })} />
        </label>)}
        <button type="button" title="Sólo los casos marcados como Revisado hoy (hora de Monterrey)"
          onClick={() => cambiarRevision({ revisado_desde: hoy, revisado_hasta: hoy })}
          className="rounded border border-gray-300 bg-white px-2 py-1 font-medium text-gray-800 hover:bg-gray-50">Hoy</button>
        {(filtros.revisado_desde || filtros.revisado_hasta) && <button type="button" title="Quitar el filtro de fecha de revisión" aria-label="Quitar el filtro de fecha de revisión"
          onClick={() => setFiltros({ ...filtros, revisado_desde: '', revisado_hasta: '' })}
          className="rounded px-2 py-1 text-gray-500 hover:text-red-700">×</button>}
      </div>
    </div>
    <p className="text-xs text-gray-500 mb-3">Fecha de vencimiento: plazo que da Mercado Libre para revisar la pieza devuelta o responder el reclamo (3 días hábiles desde que llega la pieza). El filtro Vencimiento muestra sólo casos sin revisar · Horario de Monterrey · Última consulta logística del conjunto: {data.logistica_consultada_en ? fecha(data.logistica_consultada_en) : 'Pendiente de consulta en uno o más casos'}. Refresco cada seis horas; cada caso muestra la fecha de sus datos.</p>
    <div className="flex flex-wrap items-center gap-4 text-sm mb-4"><strong>{data.total} casos en la tabla</strong>
      {data.ocultos_sin_devolucion > 0 && <button type="button" className="text-gray-500 underline hover:text-blue-700" onClick={() => setFiltros({ ...filtros, devolucion_fisica: 'todas' })}>{data.ocultos_sin_devolucion} sin devolución física ocultos · ver</button>}
      <button type="button" onClick={exportar} disabled={exportando || !data.total}
        title="Descarga los casos con los filtros actuales (incluida la fecha de revisión), ordenados por urgencia"
        className="ml-auto rounded border border-gray-300 bg-white px-3 py-1.5 font-medium text-gray-800 hover:bg-gray-50 disabled:opacity-50">
        {exportando ? 'Exportando…' : 'Exportar Excel'}
      </button></div>
    <p className="text-xs text-gray-500 mb-2">Haz clic en el título de una columna para ordenar (ascendente / descendente). Arrastra la tabla con el mouse para desplazarte.</p>
    <div ref={tablaRef} onMouseDown={iniciarArrastre} onClickCapture={anularClicTrasArrastre}
      className={`overflow-auto max-h-[75vh] bg-white rounded-lg border select-none ${arrastrando ? 'cursor-grabbing' : 'cursor-grab'}`}>
      <table className="min-w-full text-sm"><thead className="bg-gray-50 text-left"><tr>
        {encabezado('Tipo', 'origen')}{encabezado('Cuenta', 'cuenta_ml')}{encabezado('Venta', 'numero_venta')}{encabezado('SKU', 'sku')}{encabezado('Fecha de vencimiento', 'vencimiento')}{encabezado('Albarán', 'albaran')}{encabezado('Fecha albarán', 'fecha_albaran')}{encabezado('Estado logístico', 'estado_logistico')}{encabezado('Reclamo', 'estado_ml')}{encabezado('Devolución', 'estado_devolucion')}{encabezado('Mediación', 'mediacion')}{encabezado('Mediación iniciada por', 'mediacion_iniciada_por')}{encabezado('Reabierta por', 'mediacion_reabierta_por')}{encabezado('Mediación nuestra', 'mediacion_nuestra_fecha')}{encabezado('Revisión', 'revisado')}{encabezado('Incidencia', 'incidencia_marcada')}{encabezado('Completa', 'completa')}
      </tr></thead><tbody>{itemsOrdenados.map((item) => <tr key={`${item.cuenta_ml}-${item.claim_id}`} className={`border-t hover:bg-gray-50 ${arrastrando ? '' : 'cursor-pointer'}`} onClick={() => abrir(item)}>
        <td className="p-3 whitespace-nowrap"><span className={esEnvio(item) ? 'text-amber-800 font-medium' : ''}>{tipoCaso(item)}</span><SinDevolucion item={item} /></td>
        <td className="p-3">{item.cuenta_ml === 'principal' ? 'Principal' : 'Secundaria'}</td>
        <td className="p-3 font-medium">{item.numero_venta || 'Pendiente de identificar'}{item.sin_cruce && item.numero_venta ? <span className="block text-xs text-amber-700">Sin cruce local</span> : null}</td>
        <td className="p-3">{mostrar(item.sku)}</td>
        <td className="p-3 whitespace-nowrap">{item.vencimiento ? fecha(item.vencimiento) : '—'}<ResumenPlazo item={item} ahora={ahora} /></td><td className="p-3">{mostrar(item.albaran)}</td>
        <td className="p-3">{item.fecha_albaran || 'Sin fecha'}</td><td className="p-3"><span className={item.estado_logistico === 'en_camino' ? 'text-blue-700 font-semibold' : 'font-medium'}>{logistica(item.estado_logistico)}</span>
          {(item.envios || []).filter(e => e.estado_logistico === 'entregado').map((e, idx) => <span key={idx} className="block text-xs text-gray-600">Entregado a {destino(e.destino)}</span>)}
          <span className="block text-xs text-gray-500">Consulta: {item.logistica_consultada_en ? fecha(item.logistica_consultada_en) : 'Pendiente'}</span></td>
        <td className="p-3">{esEnvio(item) ? 'No aplica' : mostrar(item.estado_ml)}</td><td className="p-3">{mostrar(estadoDevolucion(item))}</td>
        <td className="p-3">{esEnvio(item) ? 'No aplica' : item.mediacion ? 'Con mediación' : 'Sin mediación'}</td><td className="p-3">{iniciador(item)}</td><td className="p-3">{reabridor(item)}</td>
        <td className="p-3">{item.mediacion_nuestra ? <><span className="whitespace-nowrap font-medium">{fecha(item.mediacion_nuestra_fecha)}</span>
          <span className="block text-xs text-gray-600">{mediacionNuestra(item)}</span>
          <span className="block text-xs text-gray-500">Último movimiento en ML: {fecha(item.actualizado_ml)}</span></> : '—'}</td><td className="p-3">{item.revisado ? 'Revisado' : 'Sin revisar'}</td><td className="p-3 whitespace-nowrap"><Incidencia item={item} /></td><td className="p-3 whitespace-nowrap"><Completa item={item} /></td>
      </tr>)}</tbody></table>
      {!itemsFiltrados.length && <p className="p-6 text-gray-500">{nuestras ? 'No hay mediaciones nuestras para estos filtros.' : 'No hay devoluciones para estos filtros.'}</p>}
    </div>
    <DetalleDevolucion detalle={detalle} setDetalle={setDetalle} onCambio={cargar} setError={setError} ahora={ahora} />
  </div>;
}
