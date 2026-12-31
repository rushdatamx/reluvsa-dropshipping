import React from 'react';
import { NavLink } from 'react-router-dom';

// Subsecciones de Devoluciones: las mediaciones que abrimos nosotros (la principal),
// la lista completa y los casos con foto.
const PESTANAS = [
  { to: '/devoluciones', label: 'Mediaciones nuestras', end: true },
  { to: '/devoluciones/todas', label: 'Todas las devoluciones' },
  { to: '/devoluciones/con-fotos', label: 'Con fotos' },
];

export default function PestanasDevoluciones() {
  return <nav className="flex gap-1 border-b mb-5" aria-label="Subsecciones de Devoluciones">
    {PESTANAS.map(({ to, label, end }) => <NavLink key={to} to={to} end={end}
      className={({ isActive }) => `px-4 py-2 text-sm font-medium border-b-2 -mb-px ${isActive
        ? 'border-reluvsa-black text-reluvsa-black' : 'border-transparent text-gray-500 hover:text-gray-800'}`}>
      {label}
    </NavLink>)}
  </nav>;
}
