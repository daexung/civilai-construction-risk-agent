import { renderToString } from 'react-dom/server';
import PumsemPage, { PUMSEM_PAGES, pumsemPath, workExample } from './PumsemPages';

const gypsum = PUMSEM_PAGES.find(p => p.no === '5-2-3');

test('pages use English addresses', () => {
  PUMSEM_PAGES.forEach(page => expect(pumsemPath(page)).toMatch(/^\/pumsem\/[a-z]+-[0-9-]+$/));
  expect(pumsemPath(gypsum)).toBe('/pumsem/arch-5-2-3');
});

test('work example divides by daily output and multiplies by crew', () => {
  const [single, double, finish] = workExample(gypsum.table, 100);
  expect(single).toMatchObject({ label: '바탕용(1겹)', perDay: 45, days: 2.22 });
  expect(single.crew).toEqual([{ name: '내장공', unit: '인', amount: 4.44 }, { name: '보통인부', unit: '인', amount: 2.22 }]);
  expect(double.days).toBe(2.86);
  expect(double.crew[0].amount).toBe(5.72);
  expect(finish.crew[0].amount).toBe(8);
});

test('detail page shows edition, example and folded original image', () => {
  const html = renderToString(<PumsemPage slug="arch-5-2-3" />);
  expect(html).toContain('2026 건설공사 표준품셈 (정오표 1차 반영)');
  expect(html).toContain('계산 예시');
  expect(html).toContain('100 ÷ 45 = 2.22일');
  expect(html).toMatch(/<details class="ps-original">/);
});

test('note explanations render only when present', () => {
  const plain = renderToString(<PumsemPage slug="arch-5-2-3" />);
  expect(plain).not.toContain('ps-explain');
  const page = { ...gypsum, explain: ['풀이 문장'] };
  PUMSEM_PAGES.push({ ...page, slug: 'test-0-0' });
  expect(renderToString(<PumsemPage slug="test-0-0" />)).toContain('풀이 문장');
  PUMSEM_PAGES.pop();
});
