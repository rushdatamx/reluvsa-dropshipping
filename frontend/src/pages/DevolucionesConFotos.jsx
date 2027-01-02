import React, { useCallback, useEffect, useMemo, useState } from 'react';
import PageHeader from '../components/PageHeader';
import { descargarEvidenciaDevolucion, detalleDevolucion, exportarDevolucionesConFotosExcel, listarDevolucionesConFotos } from '../services/api';
import DetalleDevolucion from '../components/devoluciones/DetalleDevolucion';
import PestanasDevoluciones from '../components/devoluciones/PestanasDevoluciones';
import useArrastreTabla from '../components/devoluciones/useArrastreTabla';
import { Completa, Incidencia, MEDIACION_POR, OPCIONES_INCIDENCIA, OPCION_NUESTRAS, esEnvio, fecha, iniciador, logistica, mostrar, reabridor, tipoCaso, vendedor } from '../components/devoluciones/formato';

// Subsección «Con fotos» (2026-12-16): entra AUTOMÁTICAMENTE todo caso con al menos una
// foto JPG/PNG activa subida desde el 16-dic. Universo propio: sin el corte de casos del
// 7-dic ni los defaults logísticos de la lista principal (lo decide el backend).

// Miniatura: la descarga pide sesión, así que se baja como blob y se libera al desmontar.
function Miniatura({ item, foto }) {
  const [url, setUrl] = useState(null);
  useEffect(() => {
    let vivo = true;
    let objeto = null;
    descargarEvidenciaDevolucion(item.cuenta_ml, item.claim_id, foto.id)
      .then(({ data }) => { objeto = URL.createObjectURL(data); if (vivo) setUrl(objeto); else URL.revokeObjectURL(objeto); })
      .catch(() => {});
    return () => { vivo = false; if (objeto) URL.revokeObjectURL(objeto); };
  }, [item.cuenta_ml, item.claim_id, foto.id]);
  return url
    ? <img src={url} alt={foto.nombre_original} title={`${foto.nombre_original} · ${foto.usuario} · ${fecha(foto.creado_en)}`} loading="lazy" draggable={false} className="h-12 w-12 rounded border object-cover bg-gray-100" />
    : <span className="inline-block h-12 w-12 rounded border bg-gray-100" title={foto.nombre_original} />;
}

const FILTROS_INICIALES = { cuenta: '', almacen: '', tipo: '', motivo: '', mediacion: '', revisado: '', completa: '', incidencia_marcada: '', foto_desde: '', foto_hasta: '', q: '' };

export default function DevolucionesConFotos() {
  const [filtros, setFiltros] = useState(FILTROS_INICIALES);
  const [busqueda, setBusqueda] = useState('');
  const [data, setData] = useState({ total: 0, total_fotos: 0, sin_revisar: 0, completas: 0, almacenes: [], motivos: [], items: [] });
  const [detalle, setDetalle] = useState(null);
  const [error, setError] = useState('');
  const [exportando, setExportando] = useState(false);
  const [orden, setOrden] = useState({ campo: null, direccion: 'asc' });  // null = última foto primero (backend)
  const [ahora, setAhora] = useState(Date.now);
  useEffect(() => { const t = setInterval(() => setAhora(Date.now()), 60000); return () => clearInterval(t); }, []);
  const { tablaRef, arrastrando, iniciarArrastre, anularClicTrasArrastre } = useArrastreTabla();

  // La búsqueda espera a que se deje de teclear.
  useEffect(() => { const t = setTimeout(() => setFiltros((f) => (f.q === busqueda ? f : { ...f, q: busqueda })), 400); return () => clearTimeout(t); }, [busqueda]);

  const paramsDeFiltros = useCallback(() => {
    const params = Object.fromEntries(Object.entries(filtros).filter(([, v]) => v.trim() !== ''));
    if (MEDIACION_POR.has(params.mediacion)) { params.mediacion_por = params.mediacion; delete params.mediacion; }
    return params;
  }, [filtros]);

  const cargar = useCallback(async () => {
    try { setData((await listarDevolucionesConFotos(paramsDeFiltros())).data); setError(''); }
    catch (e) { setError(e.response?.data?.detail || 'No se pudieron cargar las devoluciones con fotos'); }
  }, [paramsDeFiltros]);
  useEffect(() => { cargar(); }, [cargar]);

  const abrir = async (item) => {
    try { setDetalle((await detalleDevolucion(item.cuenta_ml, item.claim_id)).data); setError(''); }
    catch (e) { setError(e.response?.data?.detail || 'No se pudo abrir el detalle'); }
  };
  const exportar = async () => {
    setExportando(true);
    try {
      const { data: blob } = await exportarDevolucionesConFotosExcel(paramsDeFiltros());
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url; link.download = `devoluciones_con_fotos_${new Date().toISOString().slice(0, 10)}.xlsx`; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      setError('');
    } catch (e) { setError('No se pudo exportar el Excel'); }
    finally { setExportando(false); }
  };

  const filtro = (key, label, values) => <label className="text-sm text-gray-600">{label}
    <select className="ml-2 border rounded px-2 py-1 bg-white" value={filtros[key]}
      onChange={(e) => setFiltros({ ...filtros, [key]: e.target.value })}>
      {values.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
    </select>
  </label>;

  const itemsOrdenados = useMemo(() => {
    if (!orden.campo) return data.items;
    const collator = new Intl.Collator('es-MX', { numeric: true, sensitivity: 'base' });
    const valor = (item, campo) => {
      if (campo === 'origen') return tipoCaso(item);
      if (campo === 'mediacion') return esEnvio(item) ? '' : (item.mediacion ? 'Con mediación' : 'Sin mediación');
      if (campo === 'revisado') return item.revisado ? 'Revisado' : 'Sin revisar';
      if (campo === 'incidencia_marcada') return item.incidencia_marcada ? 'Con incidencia' : 'Sin incidencia';
      if (campo === 'completa') return item.completa ? 'Completa' : 'Incompleta';
      return item[campo];
    };
    return [...data.items].sort((a, b) => {
      const av = valor(a, orden.campo);
      const bv = valor(b, orden.campo);
      const aVacio = av === null || av === undefined || av === '';
      const bVacio = bv === null || bv === undefined || bv === '';
      if (aVacio || bVacio) return aVacio === bVacio ? 0 : (aVacio ? 1 : -1);
      const comparacion = orden.campo === 'ultima_foto_en' ? (Date.parse(av) || 0) - (Date.parse(bv) || 0)
        : (typeof av === 'number' && typeof bv === 'number') ? av - bv : collator.compare(String(av), String(bv));
      return orden.direccion === 'asc' ? comparacion : -comparacion;
    });
  }, [data.items, orden]);
  const ordenarPor = (campo) => setOrden((actual) => ({
    campo, direccion: actual.campo === campo ? (actual.direccion === 'asc' ? 'desc' : 'asc') : (campo === 'ultima_foto_en' ? 'desc' : 'asc'),
  }));
  const encabezado = (texto, campo) => <th key={campo || texto} aria-sort={campo && orden.campo === campo ? (orden.direccion === 'asc' ? 'ascending' : 'descending') : 'none'} className="p-3 whitespace-nowrap sticky top-0 z-10 bg-gray-50 border-b">
    {campo ? <button type="button" title="Ordenar ascendente / descendente" onClick={() => ordenarPor(campo)} className="inline-flex items-center gap-1 font-semibold hover:text-blue-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-blue-500 rounded">
      {texto}<span aria-hidden="true" className="text-xs text-gray-500">{orden.campo === campo ? (orden.direccion === 'asc' ? '↑' : '↓') : '↕'}</span>
    </button> : <span className="font-semibold">{texto}</span>}
  </th>;
  const hayFiltros = Object.values(filtros).some((v) => v !== '') || busqueda !== '';

  return <div>
    <PageHeader title="Devoluciones con fotos" subtitle="Casos con al menos una foto (JPG o PNG) subida desde el 16 de diciembre de 2026 · entran solos al anexar la foto" />
    <PestanasDevoluciones />
    {error && <p role="alert" className="mb-4 rounded bg-red-50 text-red-700 p-3">{error}</p>}
    <div className="flex flex-wrap gap-4 mb-4">
      <label className="text-sm text-gray-600">Buscar
        <input type="search" className="ml-2 border rounded px-2 py-1 w-56" placeholder="# mediación, venta o SKU"
          value={busqueda} onChange={(e) => setBusqueda(e.target.value)} />
      </label>
      {filtro('cuenta', 'Cuenta', [['', 'Todas'], ['principal', 'RELUVSA'], ['secundaria', 'NEREUS']])}
      {filtro('tipo', 'Tipo', [['', 'Todos'], ['reclamo', 'Reclamo'], ['no_entregado', 'No entregado']])}
      {filtro('motivo', 'Motivo', [['', 'Todos'], ...(data.motivos || []).map((m) => [m, m])])}
      {filtro('almacen', 'Almacén', [['', 'Todos'], ...(data.almacenes || []).map((a) => [a, a])])}
      {filtro('mediacion', 'Mediación', [['', 'Todas'], ['true', 'Con mediación'], ['false', 'Sin mediación'], ['cliente', 'Abierta por el cliente'], OPCION_NUESTRAS, ['mercado_libre', 'Abierta por Mercado Libre']])}
      {filtro('revisado', 'Revisado', [['', 'Todos'], ['true', 'Revisado'], ['false', 'Sin revisar']])}
      {filtro('completa', 'Completa', [['', 'Todas'], ['si', 'Completas'], ['no', 'Incompletas']])}
      {filtro('incidencia_marcada', 'Incidencia', OPCIONES_INCIDENCIA)}
      {[['foto_desde', 'Foto desde'], ['foto_hasta', 'Foto hasta']].map(([key, label]) => <label key={key} className="text-sm text-gray-600">{label}
        <input type="date" className="ml-2 border rounded px-2 py-1" value={filtros[key]} onChange={(e) => setFiltros({ ...filtros, [key]: e.target.value })} />
      </label>)}
      {hayFiltros && <button type="button" className="text-sm text-gray-500 underline hover:text-blue-700" onClick={() => { setFiltros(FILTROS_INICIALES); setBusqueda(''); }}>Limpiar filtros</button>}
    </div>
    <div className="flex flex-wrap items-center gap-4 text-sm mb-4"><strong>{data.total} casos</strong><span>{data.total_fotos} fotos</span><span>{data.sin_revisar} sin revisar</span><span>{data.completas} completas</span>
      <button type="button" onClick={exportar} disabled={exportando || !data.total}
        title="Descarga los casos con los filtros actuales"
        className="ml-auto rounded border border-gray-300 bg-white px-3 py-1.5 font-medium text-gray-800 hover:bg-gray-50 disabled:opacity-50">
        {exportando ? 'Exportando…' : 'Exportar Excel'}
      </button></div>
    <p className="text-xs text-gray-500 mb-2">Ordenado por la foto más reciente. Haz clic en el título de una columna para ordenar; clic en una fila para ver el detalle, subir o anular fotos.</p>
    <div ref={tablaRef} onMouseDown={iniciarArrastre} onClickCapture={anularClicTrasArrastre}
      className={`overflow-auto max-h-[75vh] bg-white rounded-lg border select-none ${arrastrando ? 'cursor-grabbing' : 'cursor-grab'}`}>
      <table className="min-w-full text-sm"><thead className="bg-gray-50 text-left"><tr>
        {encabezado('Fotos', null)}{encabezado('# de mediación', 'numero_mediacion')}{encabezado('Cuenta', 'cuenta_ml')}{encabezado('Venta', 'numero_venta')}{encabezado('SKU', 'sku')}{encabezado('Unidades', 'unidades')}{encabezado('Motivo', 'motivo')}{encabezado('Almacén', 'almacen')}{encabezado('Mediación', 'mediacion')}{encabezado('Estado logístico', 'estado_logistico')}{encabezado('Última foto', 'ultima_foto_en')}{encabezado('Revisión', 'revisado')}{encabezado('Incidencia', 'incidencia_marcada')}{encabezado('Completa', 'completa')}
      </tr></thead><tbody>{itemsOrdenados.map((item) => <tr key={`${item.cuenta_ml}-${item.claim_id}`} className={`border-t hover:bg-gray-50 align-top ${arrastrando ? '' : 'cursor-pointer'}`} onClick={() => abrir(item)}>
        <td className="p-3"><div className="flex items-center gap-1">
          {item.fotos.slice(0, 3).map((f) => <Miniatura key={f.id} item={item} foto={f} />)}
          {item.num_fotos > 3 && <span className="text-xs text-gray-600 ml-1">+{item.num_fotos - 3}</span>}
        </div></td>
        <td className="p-3 font-medium whitespace-nowrap">{mostrar(item.numero_mediacion)}<span className={`block text-xs ${esEnvio(item) ? 'text-amber-800' : 'text-gray-500'}`}>{esEnvio(item) ? 'No entregado · envío' : 'Reclamo'}</span></td>
        <td className="p-3">{vendedor(item)}</td>
        <td className="p-3 whitespace-nowrap">{item.numero_venta || 'Pendiente de identificar'}{item.sin_cruce && item.numero_venta ? <span className="block text-xs text-amber-700">Sin cruce local</span> : null}</td>
        <td className="p-3 min-w-[12rem]">{mostrar(item.sku)}{item.titulo && <span className="block text-xs text-gray-500">{item.titulo}</span>}</td>
        <td className="p-3 text-center">{mostrar(item.unidades)}</td>
        <td className="p-3 min-w-[10rem]">{mostrar(item.motivo)}</td>
        <td className="p-3">{mostrar(item.almacen)}</td>
        <td className="p-3 whitespace-nowrap">{esEnvio(item) ? 'No aplica' : item.mediacion ? 'Con mediación' : 'Sin mediación'}
          {!esEnvio(item) && item.mediacion_iniciada_por && <span className="block text-xs text-gray-600">Abrió: {iniciador(item)}</span>}
          {!esEnvio(item) && item.mediacion_reabierta_por && <span className="block text-xs text-gray-600">Reabrió: {reabridor(item)}</span>}</td>
        <td className="p-3">{logistica(item.estado_logistico)}</td>
        <td className="p-3 whitespace-nowrap">{fecha(item.ultima_foto_en)}<span className="block text-xs text-gray-500">{item.ultima_foto_por}</span></td>
        <td className="p-3">{item.revisado ? 'Revisado' : 'Sin revisar'}</td>
        <td className="p-3 whitespace-nowrap"><Incidencia item={item} /></td>
        <td className="p-3 whitespace-nowrap"><Completa item={item} /></td>
      </tr>)}</tbody></table>
      {!data.items.length && <p className="p-6 text-gray-500">{hayFiltros ? 'No hay devoluciones con fotos para estos filtros.' : 'Aún no hay devoluciones con fotos desde el 16 de diciembre. Un caso aparece aquí en cuanto se le anexa una foto JPG o PNG.'}</p>}
    </div>
    <DetalleDevolucion detalle={detalle} setDetalle={setDetalle} onCambio={cargar} setError={setError} ahora={ahora} />
  </div>;
}
