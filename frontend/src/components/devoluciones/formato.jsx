import React from 'react';

// Formato compartido por las vistas de Devoluciones (lista y «Con fotos») y el panel de detalle.
export const estadosLogisticos = [['en_camino', 'En camino'], ['todos', 'Todos'], ['preparacion', 'Preparación'], ['entregado', 'Entregado'], ['incidencia', 'Incidencia'], ['cancelado', 'Cancelado'], ['desconocido', 'Desconocido']];
export const logistica = (valor) => estadosLogisticos.find(([key]) => key === valor)?.[1] || 'Desconocido';
export const destino = (valor) => ({ seller_address: 'Vendedor', warehouse: 'Depósito de Mercado Libre' }[valor] || 'Destino desconocido');

export const esEnvio = (item) => item.origen === 'envio';
export const tipoCaso = (item) => esEnvio(item) ? 'No entregado' : 'Reclamo';
export const subestados = { returned: 'Devuelto al remitente', returning_to_sender: 'En regreso al remitente', returned_to_hub: 'En regreso (en centro de distribución)', returning_to_hub: 'En regreso al centro de distribución', to_be_returned: 'Por devolver', return_to_sender: 'En regreso al remitente', returned_to_warehouse: 'Devuelto a bodega de ML', returning_to_warehouse: 'En regreso a bodega de ML', damaged: 'Dañado', lost: 'Extraviado', stolen: 'Robado', destroyed: 'Destruido', return_failed: 'Falló la devolución', pending_recovery: 'Pendiente de recuperar', delayed: 'Demorado' };
export const estadoDevolucion = (item) => esEnvio(item) ? (subestados[item.estado_devolucion] || item.estado_devolucion) : item.estado_devolucion;

export const fecha = (value) => value ? new Date(value).toLocaleString('es-MX', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'America/Monterrey' }) : 'Sin fecha';
export const responsables = { reluvsa: 'Responde RELUVSA', comprador: 'Turno del comprador', mediador: 'Turno de Mercado Libre', no_identificado: 'Responsable no informado' };
// Fecha de vencimiento = plazo NUESTRO que manda ML (revisar la pieza devuelta, o responder
// un reclamo abierto en turno del vendedor). El del comprador o ML va aparte (plazo_otro).
export const plazo = (item, ahora) => {
  if (esEnvio(item)) return { tipo: 'no_aplica', texto: 'No entregado: sin reclamo', color: 'text-gray-500' };
  const limite = Date.parse(item.vencimiento);
  if (!Number.isFinite(limite)) return item.estado_ml === 'opened'
    ? { tipo: 'sin_fecha', texto: responsables[item.plazo_otro_responsable] || 'Abierto: ML no informó fecha', color: 'text-gray-500' }
    : { tipo: 'cerrado', texto: item.revision_atendida_en ? 'Plazo atendido en Mercado Libre' : 'Cerrado: sin acción pendiente', color: 'text-gray-500' };
  // Revisado en el portal: ya no urge, pero la fecha de ML se conserva a la vista.
  if (item.revisado) return { tipo: 'revisado', texto: 'Revisado', color: 'text-gray-500' };
  const restante = limite - ahora;
  const minutos = Math.max(1, Math.ceil(Math.abs(restante) / 60000));
  const duracion = minutos >= 1440 ? `${Math.floor(minutos / 1440)} d ${Math.floor((minutos % 1440) / 60)} h` : `${Math.floor(minutos / 60)} h ${minutos % 60} min`;
  return { tipo: restante <= 0 ? 'vencido' : 'pendiente', restante,
    texto: restante <= 0 ? `Vencido hace ${duracion}` : `Vence en ${duracion}`,
    color: restante <= 86400000 ? 'text-red-700' : restante <= 172800000 ? 'text-amber-700' : restante <= 259200000 ? 'text-yellow-800' : 'text-gray-600' };
};

// La pieza nunca regresa (retorno vencido/cancelado, paquete perdido…): se oculta por default.
export const SinDevolucion = ({ item }) => item.devolucion_fisica === false
  ? <span className="block text-xs text-gray-600 mt-1"><span className="inline-block rounded bg-gray-200 px-1.5 py-0.5 font-medium text-gray-700">Sin devolución física</span> {item.sin_devolucion_motivo}</span>
  : null;

export const quienVence = (item) => item.vencimiento_tipo === 'revision' ? 'Revisar pieza devuelta' : (responsables[item.vencimiento_responsable] || null);

// COMPLETA = Revisado + al menos una foto JPG/PNG activa + comentario (lo calcula el backend).
export const FALTANTES = { revisado: 'revisado', foto: 'foto', comentario: 'comentario' };
export const Completa = ({ item }) => item.completa
  ? <span className="inline-block rounded bg-green-100 px-1.5 py-0.5 text-xs font-semibold text-green-800">Completa</span>
  : <span><span className="inline-block rounded bg-gray-200 px-1.5 py-0.5 text-xs font-medium text-gray-700">Incompleta</span>
      <span className="block text-xs text-gray-500 mt-1">Falta: {(item.faltantes || []).map((f) => FALTANTES[f] || f).join(' · ')}</span></span>;

// Check «Incidencia» del equipo (no es la incidencia logística de ML); se explica en el comentario.
export const Incidencia = ({ item }) => item.incidencia_marcada
  ? <span><span className="inline-block rounded bg-red-100 px-1.5 py-0.5 text-xs font-semibold text-red-800">Con incidencia</span>
      {item.incidencia_sin_comentario && <span className="block text-xs text-amber-700 mt-1">Falta comentario</span>}</span>
  : '—';
export const OPCIONES_INCIDENCIA = [['', 'Todas'], ['true', 'Con incidencia'], ['false', 'Sin incidencia']];

export const mostrar = (value) => value === null || value === undefined || value === '' ? 'Sin dato' : value;

// "reluvsa" (valor interno) = el vendedor de esa cuenta: principal RELUVSA, secundaria NEREUS.
export const vendedor = (item) => item.cuenta_ml === 'secundaria' ? 'NEREUS' : 'RELUVSA';
export const actorMediacion = (item, actor) => actor === 'reluvsa' ? vendedor(item) : ({ cliente: 'Cliente', mercado_libre: 'Mercado Libre', no_identificado: 'No identificado' }[actor]);
export const iniciador = (item) => esEnvio(item) ? 'No aplica' : (actorMediacion(item, item.mediacion_iniciada_por) || (item.mediacion_historial_consultado_en ? '—' : 'No identificado'));
// Reapertura (etapa recontact): p. ej. RELUVSA/NEREUS reporta la pieza devuelta.
export const reabridor = (item) => esEnvio(item) ? 'No aplica' : (actorMediacion(item, item.mediacion_reabierta_por) || '—');
// Mediación NUESTRA (2026-12-24): la abrió o reabrió RELUVSA/NEREUS según ML, o el equipo la
// marcó con el botón «Mediación». La decide el backend; aquí sólo la etiqueta.
export const mediacionNuestra = (item) => ({ ml: 'Detectada por Mercado Libre', manual: 'Marcada por el equipo', ambas: 'Detectada por Mercado Libre y marcada por el equipo' }[item.mediacion_nuestra_origen] || null);
export const OPCION_NUESTRAS = ['vendedor', 'Nuestras (RELUVSA/NEREUS o marcadas)'];
// El selector "Mediación" combina dos parámetros del backend: mediacion (con/sin) y mediacion_por (quién).
export const MEDIACION_POR = new Set(['cliente', 'vendedor', 'mercado_libre']);

// Fecha de vencimiento: texto de urgencia + quién debe actuar (tabla y panel de detalle).
export const ResumenPlazo = ({ item, ahora }) => {
  const estado = plazo(item, ahora);
  const quien = item.vencimiento ? quienVence(item) : null;
  return <>
    <span className={`block text-xs mt-1 ${estado.color}`}>{estado.texto}</span>
    {quien && <span className="block text-xs text-gray-600">{quien}</span>}
  </>;
};
