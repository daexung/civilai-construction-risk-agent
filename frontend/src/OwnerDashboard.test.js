import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import {TodayBox} from './OwnerDashboard';

test('today box shows owner-excluded numbers with change from yesterday', () => {
  global.IS_REACT_ACT_ENVIRONMENT = true;
  const node = document.createElement('div');
  const root = createRoot(node);
  const day = (q, m, c, n, f) => ({questions: q, member_questions: q - 2, guest_questions: 2, members: m, conversations: c,
    new_accounts: n, total_accounts: 37, failed: f, positive: 3, negative: 1});
  act(() => root.render(<TodayBox outside={{today: day(18, 6, 12, 2, 1), yesterday: day(13, 6, 13, 0, 1)}} />));
  const rows = [...node.querySelectorAll('tr')].map(tr => tr.textContent);
  expect(rows[0]).toBe('질문18건 (회원 16 · 비회원 2)▲ 5');
  expect(rows[1]).toBe('질문한 회원6명—');
  expect(rows[2]).toBe('대화12개 (대화방 기준)▼ 1');
  expect(rows[5]).toBe('답변 평가👍 3 · 👎 1');
  act(() => root.unmount());
});
