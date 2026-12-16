import { useRef, useState } from 'react';

// Arrastrar la tabla con el mouse para desplazarla (como scroll). Si hubo arrastre
// (más de 5 px), se anula el clic que soltaría el botón (no abre el detalle ni reordena).
export default function useArrastreTabla() {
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
  return { tablaRef, arrastrando, iniciarArrastre, anularClicTrasArrastre };
}
