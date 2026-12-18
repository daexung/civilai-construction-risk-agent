import React, { useEffect, useRef, useState } from 'react';

// 대기 중 점 4개 로딩. 질문마다(마운트될 때) 셋 중 하나가 정해져 응답이 끝날 때까지 유지된다.
const VARIANTS = ['sphere', 'wave', 'stack'] as const;
const R = 13, CAM = 90, T = 1 / Math.sqrt(3);
const TETRA = [[T, T, T], [T, -T, -T], [-T, T, -T], [-T, -T, T]];

// 구 위의 점 4개를 돌리고 원근 투영한다. 점은 항상 원이고, 멀면 작고 흐려진다.
function spherePoint(i: number, t: number): [number, number, number] {
  const [x0, y0, z0] = TETRA[i].map(v => v * R);
  const a = t * 1.6, b = t * 0.9;
  const x1 = x0 * Math.cos(a) + z0 * Math.sin(a), z1 = -x0 * Math.sin(a) + z0 * Math.cos(a);
  return [x1, y0 * Math.cos(b) - z1 * Math.sin(b), y0 * Math.sin(b) + z1 * Math.cos(b)];
}

export default function ThinkingDots() {
  const [variant] = useState(() => VARIANTS[Math.floor(Math.random() * VARIANTS.length)]);
  const dots = useRef<(HTMLElement | null)[]>([]);

  useEffect(() => {
    if (variant !== 'sphere') return;
    const still = !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    let raf = 0;
    const draw = (ms: number) => {
      dots.current.forEach((dot, i) => {
        if (!dot) return;
        const [x, y, z] = spherePoint(i, still ? 0 : ms / 1000);
        const s = CAM / (CAM - z), k = Math.min(1.25, Math.max(0.5, s));
        dot.style.transform = `translate(${x * s}px,${y * s}px) scale(${k})`;
        dot.style.opacity = String(0.4 + 0.6 * Math.min(1, Math.max(0, (z + R) / (2 * R))));
      });
      if (!still) raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [variant]);

  return <span className={`think-dots ${variant}`} data-variant={variant} aria-hidden="true">
    <span className="think-rig">
      {[0, 1, 2, 3].map(i => <i key={i} className="think-dot" ref={el => { dots.current[i] = el; }} />)}
    </span>
  </span>;
}
