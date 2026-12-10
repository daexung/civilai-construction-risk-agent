import React, { useEffect, useRef } from 'react';
import LandingPreview from './LandingPreview';
import RotatingQuestion from './RotatingQuestion';
import { demoPhase, TIMELINE, typedLength, useDemoTimeline } from './useDemoTimeline';
import BetaNotice from './BetaNotice';
import { CONTACT_EMAIL } from '../contact';
import demo from './demo.json';
import { SERVICE_FAQ } from '../help/publicServiceInfo';
import './Landing.css';

function Reveal({ children }: { children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const element = ref.current;
    if (!element) return;
    if (!window.IntersectionObserver) { element.classList.add('in'); return; }
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) {
        element.classList.add('in');
        observer.disconnect();
      }
    }, { threshold: 0.15 });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  return <div ref={ref} className="lp-reveal">{children}</div>;
}

const steps = [
  ['공종과 물량 입력', '계산할 작업과 물량을 평소 쓰는 말로 설명합니다. 부족한 조건은 이어서 확인합니다.'],
  ['품셈 근거로 견적 계산', '해당 품셈을 찾고 작업 조건과 적용 단가를 반영해 원가계산서를 정리합니다.'],
  ['내역과 원문 확인', '도급액, 일위대가, 산출근거를 확인하고 계산 결과를 엑셀로 내려받습니다.'],
];
const features = [
  { color: 'estimate', title: '공사비 견적', description: '공종과 물량, 작업 조건을 바탕으로 공사비를 계산합니다. 미산정 항목은 결과에서 구분합니다.', label: '견적 내역', sample: '원가계산서 · 일위대가 · 산출근거' },
  { color: 'consult', title: '품셈 상담', description: '품셈 적용 기준과 규정에 관한 질문에 관련 원문 근거를 찾아 답합니다.', label: '원문 확인', sample: '품셈 절 번호 · 원문 페이지 · 근거 내용' },
  { color: 'export', title: '엑셀 출력', description: '원가계산서와 일위대가, 산출근거를 시트별로 정리해 실무에서 확인할 수 있도록 제공합니다.', label: '다운로드', sample: '견적 결과 .xlsx' },
];

interface Props { onStart: () => void; onExample: (question: string) => void; }

export default function Landing({ onStart, onExample }: Props) {
  const demoRef = useRef<HTMLDivElement>(null);
  const { time, replay, canReplay } = useDemoTimeline(demoRef);
  // 첫 화면을 보는 동안 잠들어 있던 서버를 미리 깨운다. 채팅으로 넘어갈 때 기다림이 줄어든다.
  useEffect(() => {
    if (typeof fetch !== 'function') return;
    fetch(`${process.env.REACT_APP_API_URL ?? ''}/api/ready`, { cache: 'no-store' }).catch(() => {});
  }, []);
  const phase = demoPhase(time);
  const typed = typedLength(time, demo.question.length);
  const statusLabel = demo.response.status === 'PARTIAL' ? '부분 금액 계산' : '금액 계산 완료';
  const start = (event: React.MouseEvent<HTMLAnchorElement>) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    onStart();
  };
  return <div className="civil-landing">
    <BetaNotice onStart={onStart} />
    <div id="top" />
    <a className="lp-skip" href="#landing-main">본문으로 건너뛰기</a>
    <header className="lp-header">
      <div className="lp-container lp-header-inner">
        <a className="lp-wordmark" href="#top" aria-label="건셈 홈">건셈</a>
        <nav aria-label="주 메뉴">
          <a href="/pumsem">품셈 찾아보기</a>
          <a href="/guide">사용 가이드</a>
          <a className="lp-nav-optional" href="/examples">질문 예시</a>
          <a className="lp-button lp-nav-demo" href="/chat" onClick={start}>시작하기</a>
        </nav>
      </div>
    </header>
    <main id="landing-main">
      <section className="lp-container lp-hero" aria-labelledby="landing-title">
        <h1 id="landing-title">공사비 견적,<br />쉽고 간편하게.</h1>
        <p className="lp-hero-description">2026 건설공사 표준품셈으로 공사비를 계산해 드려요. 필요한 공사를 한 줄로 설명하면 일위대가·원가계산서와 품셈 근거, 엑셀 견적서까지 한 번에 확인할 수 있습니다.</p>
        <RotatingQuestion onExample={onExample} />
        <div className="lp-actions">
          <a className="lp-button" href="#demo">견적 예시 보기</a>
          <a className="lp-text-link" href="#features">어떤 기능이 있나요? <span aria-hidden="true">→</span></a>
        </div>
        <div id="demo" ref={demoRef} data-nosnippet="" className={`lp-demo lp-report lp-demo-${phase}`}>
          <div className="lp-report-toolbar">
            <span>건셈 · 견적 예시</span>
            <span className="lp-demo-status" aria-live="polite">
              {phase === 'typing' ? '질문 입력 중'
                : phase === 'searching' ? <><span className="lp-demo-pulse" aria-hidden="true" />품셈 찾는 중…</>
                  : statusLabel}
              {canReplay && <button type="button" className="lp-demo-replay" onClick={replay}>
                <span aria-hidden="true">↻</span> 다시 보기</button>}
            </span>
          </div>
          <div className="lp-live-preview-grid">
            <div className="lp-question">
              <p className="lp-label">질문</p>
              {time === null ? <p className="lp-question-text">{demo.question}</p>
                : <p className="lp-question-text" aria-label={demo.question}>
                  <span aria-hidden="true">{demo.question.slice(0, typed)}</span>
                  {phase === 'typing' && <span className="lp-caret" aria-hidden="true" />}
                </p>}
              <p className="lp-label lp-tools-label">확인할 결과</p>
              <ul className="lp-tools">
                <li className={`lp-estimate${time !== null && time < TIMELINE.typeEnd + 200 ? ' lp-pending' : ''}`}><span aria-hidden="true" />공사비 견적 계산</li>
                <li className={`lp-consult${time !== null && time < TIMELINE.typeEnd + 500 ? ' lp-pending' : ''}`}><span aria-hidden="true" />일위대가·품셈 원문 확인</li>
              </ul>
            </div>
            <LandingPreview time={time} />
          </div>
          <p className="lp-report-note">저장된 실제 응답이며 미산정 항목이 포함되어 있습니다. <button type="button" className="lp-example-button" onClick={() => onExample(demo.question)}>이 질문으로 견적 시작하기 <span aria-hidden="true">→</span></button></p>
        </div>
      </section>
      <section className="lp-how" aria-labelledby="landing-how-title">
        <div className="lp-container">
          <Reveal><h2 id="landing-how-title">작업을 설명하면,<br />필요한 계산이 이어집니다.</h2></Reveal>
          <ol className="lp-steps">
            {steps.map(([title, description], index) => <li key={title}><Reveal><div className="lp-step">
              <span className="lp-step-number">0{index + 1}</span><h3>{title}</h3><p>{description}</p>
            </div></Reveal></li>)}
          </ol>
        </div>
      </section>
      <section className="lp-container lp-features" id="features" aria-labelledby="landing-features-title">
        <Reveal><p className="lp-eyebrow">기능 소개</p><h2 id="landing-features-title">세 가지 기능을 질문 하나로.</h2></Reveal>
        <div className="lp-feature-list">
          {features.map(feature => <Reveal key={feature.title}><article className={`lp-feature lp-${feature.color}`}>
            <h3><i aria-hidden="true" />{feature.title}</h3>
            <p>{feature.description}</p>
            <div className="lp-feature-sample"><span>{feature.label}</span><p>{feature.sample}</p></div>
          </article></Reveal>)}
        </div>
      </section>
      <section className="lp-container lp-service-faq" aria-labelledby="service-faq-title">
        <p className="lp-eyebrow">서비스 안내</p><h2 id="service-faq-title">건셈이 궁금하다면</h2>
        {SERVICE_FAQ.map(item => <details key={item.question}><summary>{item.question}</summary><p>{item.answer}</p></details>)}
        <div className="lp-actions"><a className="lp-text-link" href="/guide">자세한 사용 가이드</a><a className="lp-text-link" href="/examples">견적·상담 질문 예시</a></div>
      </section>
      <section className="lp-basis" aria-labelledby="landing-basis-title">
        <div className="lp-container"><Reveal>
          <h2 id="landing-basis-title">금액과 함께,<br />품셈의 근거도.</h2>
          <p className="lp-basis-description">적용 조건과 단가, 산출 과정, 품셈 원문을 함께 확인하세요.</p>
          <div className="lp-final-cta">
            <p>건셈에 지금 바로 물어보세요.</p>
            <a className="lp-button lp-button-white" href="/chat" onClick={start}>견적·상담 시작하기</a>
          </div>
        </Reveal></div>
      </section>
    </main>
    <footer className="lp-container lp-footer lp-landing-footer">
      <div className="lp-footer-top"><span className="lp-footer-brand">건셈</span><div className="lp-footer-links"><a href="/pumsem">품셈 찾아보기</a><a href="/guide">사용 가이드</a><a href="/examples">질문 예시</a><a href="/terms">이용약관</a><a href="/privacy">개인정보 처리방침</a></div></div>
      <p className="lp-footer-contact">문의: <a href={`mailto:${CONTACT_EMAIL}`}>{CONTACT_EMAIL}</a></p>
    </footer>
  </div>;
}
