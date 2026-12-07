import { RefObject, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';

/** 견적 예시 카드 재생 순서(ms): 질문 타이핑 → 품셈 찾는 중 → 금액 올라감 → 내역 줄 등장. */
export const TIMELINE = { typeEnd: 1500, searchEnd: 2400, countEnd: 3600, rowStart: 2700, rowGap: 220, end: 4200 };

function motionOff(): boolean {
  return typeof window === 'undefined' || !window.IntersectionObserver || !window.requestAnimationFrame
    || !window.matchMedia || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * 카드가 화면에 들어오면 한 번 재생한다. time이 null이면 완성된 화면(재생 전 서버 렌더, 재생 끝, 움직임 끔).
 */
export function useDemoTimeline(ref: RefObject<HTMLElement | null>) {
  const [time, setTime] = useState<number | null>(null);
  const [round, setRound] = useState(0);
  const [finished, setFinished] = useState(false);
  const frame = useRef(0);

  useLayoutEffect(() => {
    if (!motionOff()) { setTime(0); setFinished(false); }
  }, [round]);

  useEffect(() => {
    const element = ref.current;
    if (!element || motionOff()) return;
    let start = 0;
    const tick = (now: number) => {
      if (!start) start = now;
      const elapsed = now - start;
      if (elapsed >= TIMELINE.end) { setTime(null); setFinished(true); return; }
      setTime(elapsed);
      frame.current = requestAnimationFrame(tick);
    };
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) {
        observer.disconnect();
        frame.current = requestAnimationFrame(tick);
      }
    }, { threshold: 0.3 });
    observer.observe(element);
    return () => { observer.disconnect(); cancelAnimationFrame(frame.current); };
  }, [ref, round]);

  const replay = useCallback(() => setRound(value => value + 1), []);
  return { time, replay, canReplay: finished };
}

export function demoPhase(time: number | null): 'typing' | 'searching' | 'counting' | 'done' {
  if (time === null) return 'done';
  if (time < TIMELINE.typeEnd) return 'typing';
  if (time < TIMELINE.searchEnd) return 'searching';
  return time < TIMELINE.countEnd ? 'counting' : 'done';
}

export function typedLength(time: number | null, length: number): number {
  return time === null ? length : Math.min(length, Math.floor(length * time / TIMELINE.typeEnd));
}

export function countedValue(time: number | null, value: number): number {
  if (time === null) return value;
  if (time < TIMELINE.searchEnd) return 0;
  const progress = Math.min(1, (time - TIMELINE.searchEnd) / (TIMELINE.countEnd - TIMELINE.searchEnd));
  return Math.round(value * (1 - Math.pow(1 - progress, 3)));
}

export function rowShown(time: number | null, index: number): boolean {
  return time === null || time >= TIMELINE.rowStart + index * TIMELINE.rowGap;
}
