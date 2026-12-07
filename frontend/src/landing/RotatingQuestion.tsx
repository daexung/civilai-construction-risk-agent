import React, { useEffect, useState } from 'react';
import { QUESTION_EXAMPLES } from '../help/exampleCatalog';

const QUESTIONS = QUESTION_EXAMPLES.filter(example => !example.question.includes('\n'))
  .map(example => ({ kind: example.kind === '견적' ? '견적' : '상담', text: example.question }));
const INTERVAL_MS = 3200;

function motionOff(): boolean {
  return typeof window === 'undefined' || !window.matchMedia
    || window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/** 히어로 아래에서 질문 예시를 몇 초마다 바꿔 보여 준다. 누르면 그 질문으로 대화를 시작한다. */
export default function RotatingQuestion({ onExample }: { onExample: (question: string) => void }) {
  const [index, setIndex] = useState(0);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    if (paused || motionOff()) return;
    const timer = window.setInterval(() => setIndex(value => (value + 1) % QUESTIONS.length), INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [paused]);

  const current = QUESTIONS[index];
  return <div className="lp-rotating" onMouseEnter={() => setPaused(true)} onMouseLeave={() => setPaused(false)}
    onFocus={() => setPaused(true)} onBlur={() => setPaused(false)}>
    <span className="lp-rotating-label">이렇게 물어보세요</span>
    <button type="button" className="lp-rotating-question" onClick={() => onExample(current.text)}
      aria-label={`예시 질문으로 시작: ${current.text}`}>
      <span key={index} className="lp-rotating-item">
        <span className={`lp-rotating-kind lp-rotating-${current.kind === '견적' ? 'estimate' : 'consult'}`}>{current.kind}</span>
        <span className="lp-rotating-text">{current.text}</span>
      </span>
      <span className="lp-rotating-arrow" aria-hidden="true">→</span>
    </button>
  </div>;
}
