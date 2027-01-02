import React, { useEffect, useState } from 'react';
import { actualizarDevolucion, anularEvidenciaDevolucion, descargarEvidenciaDevolucion, detalleDevolucion, subirEvidenciaDevolucion } from '../../services/api';
import { Completa, ResumenPlazo, SinDevolucion, destino, esEnvio, estadoDevolucion, fecha, iniciador, logistica, mediacionNuestra, mostrar, reabridor, responsables, subestados } from './formato';

// Panel lateral de detalle de una devolución. Lo comparten la lista principal y la
// subsección «Con fotos»: onCambio() recarga la lista que lo abrió.
export default function DetalleDevolucion({ detalle, setDetalle, onCambio, setError, ahora }) {
  const [saving, setSaving] = useState(false);
  const [comentario, setComentario] = useState('');
  // El borrador del comentario se reinicia al abrir otro caso o al guardarse.
  useEffect(() => { setComentario(detalle?.comentario || ''); }, [detalle?.cuenta_ml, detalle?.claim_id, detalle?.comentario]);
  const abrir = async () => {
    setDetalle((await detalleDevolucion(detalle.cuenta_ml, detalle.claim_id)).data);
    setError('');
  };
  const marcar = async (field, value) => {
    setSaving(true);
    try {
      await actualizarDevolucion(detalle.cuenta_ml, detalle.claim_id, { [field]: value });
      await abrir();  // el PATCH no trae las evidencias: se recarga el detalle completo
      await onCambio();
    } catch (e) { setError(e.response?.data?.detail || 'No se pudo guardar'); }
    finally { setSaving(false); }
  };
  const subir = async (files) => {
    if (!files.length) return;
    setSaving(true);
    try {
      for (const file of files) await subirEvidenciaDevolucion(detalle.cuenta_ml, detalle.claim_id, file);
      await abrir();
      await onCambio();  // una foto nueva puede completar el caso o meterlo a «Con fotos»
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
      await onCambio();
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

  if (!detalle) return null;
  return <>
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
          <div><dt className="text-gray-500">Fecha de vencimiento</dt><dd>{detalle.vencimiento ? fecha(detalle.vencimiento) : '—'}<ResumenPlazo item={detalle} ahora={ahora} /></dd></div>
          {!esEnvio(detalle) && <div><dt className="text-gray-500">Pieza devuelta recibida</dt><dd>{detalle.retorno_entregado_en ? fecha(detalle.retorno_entregado_en) : 'Sin fecha de llegada al vendedor'}</dd></div>}
          {detalle.plazo_otro && <div><dt className="text-gray-500">Plazo de la otra parte</dt><dd>{fecha(detalle.plazo_otro)}<span className="block text-xs text-gray-600">{responsables[detalle.plazo_otro_responsable]} · no es plazo nuestro</span></dd></div>}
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
          {!esEnvio(detalle) && <button disabled={saving} aria-pressed={detalle.mediacion_marcada} onClick={() => marcar('mediacion_marcada', !detalle.mediacion_marcada)}
            title="Marca interna para dar seguimiento. No abre la mediación en Mercado Libre."
            className={`border rounded px-3 py-2 text-sm ${detalle.mediacion_marcada ? 'border-reluvsa-black bg-[#FFFBE0] font-medium' : ''}`}>{detalle.mediacion_marcada ? 'Mediación ✓' : 'Mediación'}</button>}
          <button disabled={saving} aria-pressed={detalle.incidencia_marcada} onClick={() => marcar('incidencia_marcada', !detalle.incidencia_marcada)}
            title="Marca interna: la pieza o el caso tuvo un problema. Explícalo en el comentario."
            className={`border rounded px-3 py-2 text-sm ${detalle.incidencia_marcada ? 'border-reluvsa-black bg-[#FFFBE0] font-medium' : ''}`}>{detalle.incidencia_marcada ? 'Incidencia ✓' : 'Incidencia'}</button>
        </div>
        {detalle.incidencia_marcada && <p className="text-xs text-gray-600 mb-2">Incidencia marcada por {detalle.incidencia_marcada_usuario} · {fecha(detalle.incidencia_marcada_fecha)}
          {detalle.incidencia_sin_comentario && <span role="status" className="block text-amber-700 font-medium">Describe la incidencia en el comentario y guárdalo.</span>}</p>}
        {!esEnvio(detalle) && <p className="text-xs text-gray-600 mb-2">
          {detalle.mediacion_nuestra
            ? `Mediación nuestra: ${mediacionNuestra(detalle)} · ${fecha(detalle.mediacion_nuestra_fecha)} · Último movimiento en ML: ${fecha(detalle.actualizado_ml)}`
            : 'Usa «Mediación» para marcar los casos en los que abriste mediación.'}
          {detalle.mediacion_marcada && ` · Marcada por ${detalle.mediacion_marcada_usuario} · ${fecha(detalle.mediacion_marcada_fecha)}`}
          <span className="block text-gray-500">La marca es interna: no abre la mediación en Mercado Libre.</span></p>}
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
  </>;
}
