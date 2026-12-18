import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { Simulate } from 'react-dom/test-utils';
import ChatArea from './ChatArea';
import { EXAMPLE_QUESTIONS } from '../examples';
import demo from '../landing/demo.json';

jest.mock('react-markdown', () => ({ __esModule: true, default: ({ children }) => <div>{children}</div> }));
jest.mock('remark-gfm', () => ({ __esModule: true, default: () => {} }));

let root, container, props;
beforeEach(() => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  Element.prototype.scrollIntoView = jest.fn();
  container = document.createElement('div'); document.body.appendChild(container);
  root = createRoot(container);
  props = { turns: [], loading: false, onSendMessage: jest.fn(), onSendAnswers: jest.fn(), onChangeConditions: jest.fn(), onNewChat: jest.fn(), onSendExample: jest.fn() };
  act(() => root.render(<ChatArea {...props} />));
});
afterEach(() => { act(() => root.unmount()); container.remove(); });

test('estimate header only shows elapsed time and conditions still submit the same values', () => {
  const response = demo.response;
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'a1', role: 'assistant', response, elapsedMs: 2300 }]} />));
  const header = container.querySelector('.assistant-card-header');
  expect(header.textContent).toBe('2.3초 동안 생각함');
  expect(header.querySelector('button')).toBeNull();
  expect(container.querySelector('.source-list summary').textContent).toContain('품셈 근거와 원문');
  expect(container.querySelector('.source-list').textContent).toContain(response.work.title);
  const toggle = container.querySelector('.conditions-toggle');
  expect(toggle.textContent).toBe('현장 조건 반영하기');
  act(() => Simulate.click(toggle));
  expect(toggle.getAttribute('aria-expanded')).toBe('true');
  expect(container.querySelector('.conditions-panel').textContent).toContain('1회가 차감');
  act(() => Simulate.click(container.querySelector('.conditions-panel .submit-answers-btn')));
  expect(props.onChangeConditions).toHaveBeenCalledWith('a1', Object.fromEntries(response.conditions.map(field => [field.name, field.value])));
});

test('composer sends trimmed text, preserves Shift+Enter and Korean IME composition', () => {
  const input = container.querySelector('textarea');
  act(() => Simulate.change(input, { target: { value: '  자동문 3개소  ' } }));
  act(() => Simulate.keyDown(input, { key: 'Enter', shiftKey: true, nativeEvent: {} }));
  act(() => Simulate.keyDown(input, { key: 'Enter', nativeEvent: { isComposing: true } }));
  expect(props.onSendMessage).not.toHaveBeenCalled();
  act(() => Simulate.keyDown(input, { key: 'Enter', nativeEvent: { isComposing: false } }));
  expect(props.onSendMessage).toHaveBeenCalledWith('자동문 3개소');
  expect(input.value).toBe('');
});

test('examples fill the composer without sending and new chat preserves an unsent draft', () => {
  act(() => Simulate.click(container.querySelector('.example-btn')));
  expect(props.onSendExample).not.toHaveBeenCalled();
  expect(props.onSendMessage).not.toHaveBeenCalled();
  expect(container.querySelector('textarea').value).toBe(EXAMPLE_QUESTIONS[0].text);
  expect(document.activeElement).toBe(container.querySelector('textarea'));
  act(() => Simulate.change(container.querySelector('textarea'), { target: { value: '임시 질문' } }));
  act(() => Simulate.click(container.querySelector('[aria-label="새 대화 시작"]')));
  expect(props.onNewChat).toHaveBeenCalledTimes(1);
  expect(container.querySelector('textarea').value).toBe('임시 질문');
  act(() => root.render(<ChatArea {...props} loading />));
  expect(container.querySelector('[aria-label="질문 보내기"]').disabled).toBe(true);
  expect(container.querySelector('[aria-label="새 대화 시작"]').disabled).toBe(true);
  expect(container.querySelector('.example-btn').disabled).toBe(true);
});

test('drafts are restored per conversation and isolated between accounts', () => {
  act(() => Simulate.change(container.querySelector('textarea'), { target: { value: '새 대화 초안' } }));
  act(() => root.render(<ChatArea {...props} activeConversationId="A" />));
  expect(container.querySelector('textarea').value).toBe('');
  act(() => Simulate.change(container.querySelector('textarea'), { target: { value: '대화 A 초안' } }));
  act(() => root.render(<ChatArea {...props} activeConversationId="B" />));
  act(() => Simulate.change(container.querySelector('textarea'), { target: { value: '대화 B 초안' } }));
  act(() => root.render(<ChatArea {...props} activeConversationId="A" />));
  expect(container.querySelector('textarea').value).toBe('대화 A 초안');
  act(() => root.render(<ChatArea {...props} activeConversationId="A" draftOwnerKey="other-user" />));
  expect(container.querySelector('textarea').value).toBe('');
  act(() => root.render(<ChatArea {...props} />));
  expect(container.querySelector('textarea').value).toBe('새 대화 초안');
});

test('long generation permits drafting but prevents another send and preserves the draft on completion', () => {
  jest.useFakeTimers();
  try {
    const turns = [{ id: 'pending', role: 'user', text: '첫 질문', sentAtMs: Date.now() }];
    act(() => root.render(<ChatArea {...props} activeConversationId="A" turns={turns} loading generating />));
    const input = container.querySelector('[aria-label="질문 입력"]');
    expect(input.disabled).toBe(false);
    act(() => Simulate.change(input, { target: { value: '다음 질문 초안' } }));
    act(() => Simulate.keyDown(input, { key: 'Enter', nativeEvent: {} }));
    expect(props.onSendMessage).not.toHaveBeenCalled();
    expect(container.querySelector('[aria-label="질문 보내기"]').disabled).toBe(true);
    const line = () => [...container.querySelectorAll('.think-text:not(.out)')].map(el => el.textContent);
    expect(line()).toEqual(["'첫 질문' 질문을 파악하고 있어요."]);
    expect(container.querySelectorAll('.think-dot')).toHaveLength(4);
    expect(['sphere', 'wave', 'stack']).toContain(container.querySelector('.think-dots').dataset.variant);
    expect(container.textContent).not.toContain('초 동안 생각 중');
    act(() => jest.advanceTimersByTime(13000));
    expect(line()).toEqual(['답을 정리하고 있어요.']);
    act(() => jest.advanceTimersByTime(18000));
    expect(container.querySelector('.chat-wait-notice').textContent).toContain('응답이 지연');
    act(() => root.render(<ChatArea {...props} activeConversationId="A" turns={turns} />));
    expect(container.querySelector('.chat-wait-notice')).toBeNull();
    expect(container.querySelector('[aria-label="질문 입력"]').value).toBe('다음 질문 초안');
    act(() => Simulate.click(container.querySelector('[aria-label="질문 보내기"]')));
    expect(props.onSendMessage).toHaveBeenCalledWith('다음 질문 초안');
  } finally { jest.useRealTimers(); }
});

test('sidebar can close and reopen with settings, feedback and login controls', () => {
  expect(container.querySelector('.chat-sidebar img')).toBeNull();
  expect(container.querySelector('.chat-sidebar-brand a').getAttribute('href')).toBe('/');
  expect(container.querySelector('.chat-sidebar').textContent).toContain('설정');
  expect(container.querySelector('.chat-sidebar').textContent).toContain('피드백 남기기');
  expect(container.querySelector('.chat-sidebar-login button').textContent).toBe('로그인');
  act(() => Simulate.click(container.querySelector('[aria-label="사이드바 닫기"]')));
  expect(container.querySelector('.chat-sidebar')).toBeNull();
  act(() => Simulate.click(container.querySelector('[aria-label="사이드바 열기"]')));
  expect(container.querySelector('.chat-sidebar-login button')).not.toBeNull();
});

test('guest sidebar follows server usage, distinguishes shared limits and hides on login', () => {
  expect(container.querySelector('.chat-guest-usage').textContent).toContain('확인 중');
  const usage = { remaining: 3, limit: 5, service_remaining: 490 };
  act(() => root.render(<ChatArea {...props} usage={usage} />));
  expect(container.querySelector('.chat-guest-usage').textContent).toContain('3회');
  act(() => root.render(<ChatArea {...props} usage={{ ...usage, remaining: 0 }} />));
  expect(container.querySelector('.chat-guest-usage').textContent).toContain('모두 사용');
  act(() => root.render(<ChatArea {...props} usage={{ ...usage, service_remaining: 0 }} />));
  expect(container.querySelector('.chat-guest-usage').textContent).toContain('서비스 전체 한도');
  act(() => root.render(<ChatArea {...props} accountLabel="테스트 회원" usage={usage} />));
  expect(container.querySelector('.chat-guest-usage')).toBeNull();
});

test('missing pump conditions explain the request and preserve only server questions', () => {
  const questions = [{ name: 'slump_band', ask: '슬럼프는?', choices: ['15㎝', '18㎝이상'], ref: 'slump@1@1' }];
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null, message: '조건을 확인해 주세요.', result: null, questions };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'q1', role: 'assistant', response }]} />));
  expect(container.querySelector('[aria-label="추가 조건 안내"]').textContent).toContain('시공량과 비용이 달라져요');
  expect(container.querySelectorAll('.question-card')).toHaveLength(1);
  expect(container.querySelector('.card-usage-notice').textContent).toContain('대화당 30회까지 무료');
  expect(container.querySelector('.card-usage-notice').textContent).toContain('이후에는 확정 요청마다 1회');
  expect(container.querySelector('.question-list').textContent).not.toContain('물량은');
  const legacy = { ...response, questions: questions.map(({ ref, ...question }) => question) };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'q1', role: 'assistant', response: legacy }]} />));
  expect(container.querySelector('.card-usage-notice').textContent).toContain('확정해서 보내면 이용 횟수 1회');
  expect(container.querySelector('.card-usage-notice').textContent).not.toContain('30회까지 무료');
});

test.each([
  ['계산에 포함', '이 작업 비용 계산'], ['작업에서 제외', '이 작업 제외'],
  ['조건으로 반영', '시공 조건으로만 사용'], ['바탕면으로 반영', '기존 바탕 상태로만 사용'],
])('scope choice %s has an explanation and keeps its original server value', (value, label) => {
  const question = { name: 'scope::s1_2', ask: '작업을 포함할까요?', ref: 'scope@v1@1',
    choices: ['계산에 포함', '작업에서 제외', '조건으로 반영', '바탕면으로 반영'] };
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null, questions: [question] };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'scope', role: 'assistant', response }]} />));
  const button = [...container.querySelectorAll('.scope-choice')].find(element => element.querySelector('.scope-choice-label').textContent === label);
  expect(button.querySelector('.scope-choice-description').textContent.length).toBeGreaterThan(10);
  act(() => Simulate.click(button));
  expect(button.getAttribute('aria-pressed')).toBe('true');
  expect(button.querySelector('.choice-selected-icon')).not.toBeNull();
  expect(container.querySelector('.submit-answers-btn').textContent).toBe('작업 선택 확정하기');
  act(() => Simulate.click(container.querySelector('.submit-answers-btn')));
  expect(props.onSendAnswers).toHaveBeenCalledWith({ [question.name]: value }, label, { [question.name]: question.ref });
});

test.each(['scope::s1_2', 'scope_owner::c1_2', 'item::continue', 'target_item'])('chargeable %s cards warn before confirmation', name => {
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null,
    questions: [{ name, ask: '확인해 주세요.', choices: ['예', '아니오'], ref: 'current-ref' }] };
  act(() => root.render(<ChatArea {...props} turns={[{ id: name, role: 'assistant', response }]} />));
  const notice = container.querySelector('.card-usage-notice').textContent;
  expect(notice).toContain('확정해서 보내면 이용 횟수 1회');
  expect(notice).not.toContain('30회까지 무료');
});

test('applicability scope summary shows the limit and separately counted work with first question', () => {
  const questions = [{ name: 'height', ask: '가설 계단의 높이는 몇 m입니까?', unit: 'm', ref: 'height@1@1' }];
  const applicability_scope = { title: '공통 2-7-7 경사형가설계단설치및해체',
    limits: [{ condition: '높이가 6m를 초과하는 경우', reason: '본 품은 높이 6m 이하 기준', source: 'p106-x0' }],
    separate: [], note: '위 기준은 등록된 수치·선택 조건만 보여줍니다. 명시되지 않은 범위는 별도로 확인해 주세요.' };
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null, message: '조건을 확인해 주세요.',
    result: null, questions, applicability_scope };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'q1', role: 'assistant', response }]} />));
  const scope = container.querySelector('.applicability-scope');
  expect(scope.textContent).toContain('경사형가설계단설치및해체');
  expect(scope.textContent).toContain('높이 6m 이하 기준');
});

test('long applicability scope limits are summarized with the rest behind an expand toggle', () => {
  const questions = [{ name: 'height', ask: '가설 계단의 높이는 몇 m입니까?', unit: 'm', ref: 'height@1@1' }];
  const limits = Array.from({ length: 5 }, (_, i) => ({ condition: `조건 ${i + 1}`, reason: `기준 ${i + 1}`, source: `출처 ${i + 1}` }));
  const applicability_scope = { title: '검증용 공종', limits, separate: [] };
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null, message: '조건을 확인해 주세요.',
    result: null, questions, applicability_scope };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'q1', role: 'assistant', response }]} />));
  const scope = container.querySelector('.applicability-scope');
  expect(scope.textContent).toContain('기준 1');
  expect(scope.textContent).toContain('기준 3');
  const more = scope.querySelector('.applicability-scope-limits-more');
  expect(more).not.toBeNull();
  expect(more.querySelector('summary').textContent).toContain('2건');
  expect(scope.querySelector('.applicability-scope-limits ul').textContent).not.toContain('기준 4');
  expect(more.textContent).toContain('기준 4');
  expect(more.textContent).toContain('기준 5');
});

test('short applicability scope limits show no expand toggle', () => {
  const applicability_scope = { title: '공통 2-7-7 경사형가설계단설치및해체',
    limits: [{ condition: '높이가 6m를 초과하는 경우', reason: '본 품은 높이 6m 이하 기준', source: 'p106-x0' }],
    separate: [] };
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null, message: '조건을 확인해 주세요.',
    result: null, questions: [], applicability_scope };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'q1', role: 'assistant', response }]} />));
  expect(container.querySelector('.applicability-scope-limits-more')).toBeNull();
});

test('blocked card shows the real reason and basis without inducing a lower input value', () => {
  const result = { reason: '본 품은 높이 6m 이하 기준이며, 초과 시 적용할 기준이 명시되어 있지 않음',
    source: 'p106-x0 [표] 란', input: 'height', citations: [] };
  const response = { ...demo.response, status: 'BLOCKED', answer: null, message: result.reason, result, questions: [] };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'q1', role: 'assistant', response }]} />));
  const card = container.querySelector('.blocked-card');
  expect(card.textContent).toContain('본 품은 높이 6m 이하 기준');
  expect(card.textContent).toContain('p106-x0');
  expect(card.textContent).not.toMatch(/값을 바꾸면 계산될 수 있습니다/);
});

test('numeric question saved with a text choices description still renders instead of crashing', () => {
  const questions = [
    { name: 'volume', ask: '콘크리트 타설 물량은 몇 ㎥입니까?', choices: '0보다 큰 수' },
    { name: 'structure', ask: '무근콘크리트와 철근콘크리트 중 어느 구조물입니까?', choices: ['무근', '철근'] },
  ];
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null, message: '조건을 확인해 주세요.', result: null, questions };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'q1', role: 'assistant', response }]} />));
  const cards = container.querySelectorAll('.question-card');
  expect(cards).toHaveLength(2);
  expect(cards[0].textContent).toContain('몇 ㎥입니까');
  expect(cards[0].querySelector('.choice-btn')).toBeNull();
  expect(cards[1].querySelectorAll('.choice-btn')).toHaveLength(2);
});

test('unit-based estimates state their scope and actual separately counted work', () => {
  const response = { ...demo.response, work: { ...demo.response.work, title: '자동문 설치' },
    result: { ...demo.response.result, daily_volume: null, not_calculated: [{ item: '유리공사, 전기 및 통신공사' }] } };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'a1', role: 'assistant', response }]} />));
  const guidance = container.querySelector('[aria-label="계산 범위 안내"]');
  expect(guidance.textContent).toContain('자동문 설치의 계산 범위');
  expect(guidance.textContent).toContain('단위당 작업 품');
  expect(guidance.textContent).toContain('유리공사, 전기 및 통신공사');
});


test('one server question shows the remaining count only when two or more remain', () => {
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null, result: null,
    questions: [{ name: 'pump_size', ask: '펌프차 붐 길이는?', choices: ['32m', '41m'], ref: 'pump@1@1' }],
    questions_remaining: 4 };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'one', role: 'assistant', response }]} />));
  expect(container.querySelectorAll('.question-card')).toHaveLength(1);
  expect(container.querySelector('.questions-remaining').textContent).toBe('남은 확인 4개');
  for (const count of [1, undefined]) {
    act(() => root.render(<ChatArea {...props} turns={[{ id: 'one', role: 'assistant', response: { ...response, questions_remaining: count } }]} />));
    expect(container.querySelector('.questions-remaining')).toBeNull();
  }
});


test('per-unit result shows unit labor and daily output without totals', () => {
  const response = { ...demo.response, status: 'COMPUTED', priced: null, statement: null,
    tables: { ...demo.response.tables, statement_rows: [], bill: null, rate_rows: [] },
    result: { ...demo.response.result, per_unit_only: true, assumptions: "가정: 붐 타설, 진동기 사용, 재셋팅 없음 — 다르면 말씀해 주세요.", work_days: null, lines: [] } };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'unit', role: 'assistant', response }]} />));
  expect(container.querySelector('.computed-card').textContent).toContain('가정: 붐 타설, 진동기 사용, 재셋팅 없음');
  expect(container.textContent).toContain('단위당 품');
  expect(container.textContent).toContain('총 인원·작업일수가 필요하면 물량을 알려 주세요.');
  const basis = Array.from(container.querySelectorAll('button')).find(button => button.textContent === '산출근거');
  act(() => Simulate.click(basis));
  expect(container.textContent).toContain('일당시공량');
  expect(container.textContent).not.toContain('작업조 투입량');
  expect(container.textContent).not.toContain('총 투입량');
});

test('height adjustment assumption, source and module version are visible in calculation details', () => {
  const response = { ...demo.response, status: 'PARTIAL', result: { ...demo.response.result,
    calculation_module: { module_id: 'formwork-adjustments-v1', version: '1.0.0',
      source_hash: 'cc226366b633a4e7d479ee55298318d9959dc988a910875c2ee775d958ee944b',
      review_status: 'approved_for_runtime' },
    daily_volume: { ...demo.response.result.daily_volume, value: '10.631060024624333494473',
      adjustments: [{ operation: 'multiply_output', value: '3543686674874777831491/10000000000000000000000',
        before: '30', after: '10.631060024624333494473',
        reason: '시스템 산정 가정: 초과 높이 구간 11개(올림), 구간마다 9%를 순차 적용(복리); 공식 문구는 ‘9%까지’이며 잔여구간·누적 산식은 명시하지 않음',
        source: '2026 Standard Construction Estimate, common 6-3-1, PDF p.193 (printed p.137)' }] } } };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'height', role: 'assistant', response }]} />));
  const basis = Array.from(container.querySelectorAll('button')).find(button => button.textContent === '산출근거');
  act(() => Simulate.click(basis));
  const text = container.querySelector('.calculation-details').textContent;
  expect(text).toContain('10.631060024624333494473');
  expect(text).toContain('시스템 산정 가정');
  expect(text).toContain('순차 적용(복리)');
  expect(text).toContain('PDF p.193 (printed p.137)');
  expect(text).toContain('formwork-adjustments-v1 v1.0.0');
  expect(text).toContain('cc226366b633a4e7d479ee55298318d9959dc988a910875c2ee775d958ee944b');
});

test('multiple blocked items show each reason once without raw status labels or a duplicate parent scope', () => {
  const scope = { title: '검증용 공종', limits: [{ condition: '범위', reason: '적용 범위 초과', source: '원문 비고' }], separate: [] };
  const blocked = { reason: '입력값이 기준을 초과했습니다.', source: '원문 비고', input: 'height', citations: [] };
  const response = { ...demo.response, status: 'BLOCKED', answer: null, message: blocked.reason,
    result: null, priced: null, statement: null, questions: [], applicability_scope: scope,
    multi_trade_items: ['first', 'second'].map(item_id => ({ item_id, request_text: item_id,
      status: 'BLOCKED', work: demo.response.work, inputs: [], evidence: [], tables: demo.response.tables,
      result: blocked, priced: null, not_calculated_scope: [], applicability_scope: scope })) };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'multi-blocked', role: 'assistant', response }]} />));
  expect(container.querySelectorAll('.applicability-scope')).toHaveLength(2);
  expect(container.querySelectorAll('.blocked-reason')).toHaveLength(2);
  expect(Array.from(container.querySelectorAll('.multi-trade-item header small'), item => item.textContent))
    .toEqual(['적용 조건 확인 필요', '적용 조건 확인 필요']);
});

test('numeric height question shows a number input and submits the typed value with its ref', () => {
  const questions = [{ name: 'i14_30::height', ask: '수직고는 몇 m입니까?', choices: null, unit: 'm', ref: 'h@1' }];
  const response = { ...demo.response, status: 'MISSING_INFO', answer: null, result: null, questions };
  act(() => root.render(<ChatArea {...props} turns={[{ id: 'h1', role: 'assistant', response }]} />));
  const input = container.querySelector('.question-number input');
  const apply = container.querySelector('.question-number button');
  expect(apply.disabled).toBe(true);
  act(() => Simulate.change(input, { target: { value: '7m' } }));
  expect(apply.disabled).toBe(true);
  act(() => Simulate.change(input, { target: { value: '7' } }));
  act(() => Simulate.submit(container.querySelector('.question-number')));
  act(() => Simulate.click(container.querySelector('.submit-answers-btn')));
  expect(props.onSendAnswers).toHaveBeenCalledWith({ 'i14_30::height': '7' }, '7m', { 'i14_30::height': 'h@1' });
});
