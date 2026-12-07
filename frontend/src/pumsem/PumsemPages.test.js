import { renderToString } from 'react-dom/server';
import PumsemPage, { PUMSEM_PAGES, pumsemPath, computeExample, firstNote } from './PumsemPages';

const page = no => PUMSEM_PAGES.find(p => p.no === no);

test('pages use English addresses and are unique', () => {
  PUMSEM_PAGES.forEach(p => expect(pumsemPath(p)).toMatch(/^\/pumsem\/[a-z]+-[0-9-]+$/));
  expect(pumsemPath(page('5-2-3'))).toBe('/pumsem/arch-5-2-3');
  expect(new Set(PUMSEM_PAGES.map(p => p.slug)).size).toBe(PUMSEM_PAGES.length);
  expect(new Set(PUMSEM_PAGES.map(p => p.title)).size).toBe(PUMSEM_PAGES.length);
});

test('daily example divides by output and multiplies the shown rounded days', () => {
  const [single, double, finish] = computeExample(page('5-2-3').example);
  expect(single).toMatchObject({ label: '바탕용(1겹)', perDay: 45, days: 2.22 });
  expect(single.crew.map(m => m.amount)).toEqual([4.44, 2.22]);
  expect(double.days).toBe(2.86);
  expect(double.crew[0].amount).toBe(5.72);
  expect(finish.crew[0].amount).toBe(8);
});

test('ready-mix example matches the first estimate case (100㎥ 철근 → 콘크리트공 15인)', () => {
  const rows = computeExample(page('6-1-1').example);
  const rebar = rows.find(r => r.label === '인력운반·철근');
  expect(rebar.days).toBe(5);
  expect(rebar.crew.find(m => m.name === '콘크리트공').amount).toBe(15);
});

test('per-unit and factor examples', () => {
  const [wall] = computeExample(page('11-2-2').example);
  expect(wall.crew.map(m => m.amount)).toEqual([1.2, 0.2]);
  const [floor, vertical] = computeExample(page('6-4-1').example);
  expect(floor.crew.map(m => m.amount)).toEqual([7.5, 4]);
  expect(vertical.crew.map(m => m.amount)).toEqual([6, 3]);
  const pump = computeExample(page('6-1-4').example).map(r => r.output);
  expect(pump).toEqual([130, 218.4, 83.2]);
});

test('every page renders its first note, an example and folded images', () => {
  PUMSEM_PAGES.forEach(p => {
    const html = renderToString(<PumsemPage slug={p.slug} />);
    expect(html).toContain('2026 건설공사 표준품셈 (정오표 1차 반영)');
    expect(html).toContain('계산 예시');
    expect(html).toContain(firstNote(p).slice(2, 12).replace(/"/g, '&quot;').replace(/'/g, '&#x27;'));
    expect(html).toMatch(/<details class="ps-original">/);
  });
});

test('only checked explanations are shown', () => {
  const html = renderToString(<PumsemPage slug="arch-5-2-3" />);
  expect(html.match(/class="ps-explain"/g)).toHaveLength(3);
  PUMSEM_PAGES.filter(p => p.no !== '5-2-3').forEach(p => {
    expect(renderToString(<PumsemPage slug={p.slug} />)).not.toContain('ps-explain');
  });
});

test('related links point to built pages when they exist', () => {
  const html = renderToString(<PumsemPage slug="arch-5-2-3" />);
  expect(html).toContain('href="/pumsem/arch-5-3-1"');
  expect(html).toContain('href="/pumsem/arch-8-2-4"');
});
