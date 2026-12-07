import React from 'react';
import { HelpLayout } from '../help/HelpPages';
import { chatExampleUrl } from '../help/exampleCatalog';
import PAGES from './pages.json';
import '../landing/Landing.css';
import '../help/HelpPages.css';
import './PumsemPages.css';

// 내용은 scripts/pumsem_content.py에서 원문과 대조해 적고 scripts/build_pumsem_pages.py가 pages.json으로 만든다.
type Cell = string | { t: string; rs?: number; cs?: number; l?: boolean };
type Grid = { head: Cell[][]; body: Cell[][] };
type Note = string | { text: string; grid?: Grid; explain?: string };
type Block = { heading?: string; basis?: string; grid?: Grid; image?: string; printed_page?: number; notes?: Note[] };
type Crew = { name: string; unit: string; qty: number };
type Example =
  | { kind: 'daily'; amount: number; unit: string; verb: string; cases: { label: string; perDay: number; crew: Crew[] }[] }
  | { kind: 'per_unit'; amount: number; unit: string; verb: string; cases: { label: string; crew: Crew[] }[] }
  | { kind: 'factor'; unit: string; baseLabel: string; base: number; factorNames: string[]; cases: { label: string; factors: number[] }[] };
export type PumsemData = {
  slug: string; division: string; no: string; title: string; source_title: string; history: string | null; summary: string;
  chapter: string; printed_page: number; pdf_page: number; blocks: Block[]; example: Example | null;
  related: { division: string; no: string; title: string }[];
};
// 목록·연결 순서: 부문(공통→토목→건축→기계설비→유지관리) 다음 절 번호 순.
const DIVISION_ORDER = ['공통', '토목', '건축', '기계설비', '유지관리'];
const sectionKey = (p: { division: string; no: string }) => [DIVISION_ORDER.indexOf(p.division), ...p.no.split('-').map(Number)];
const bySection = (a: PumsemData, b: PumsemData) => {
  const [x, y] = [sectionKey(a), sectionKey(b)];
  const i = x.findIndex((v, k) => v !== y[k]);
  return i < 0 ? 0 : x[i] - y[i];
};
export const PUMSEM_PAGES = (PAGES as PumsemData[]).slice().sort(bySection);

// 원문 판·정오표가 바뀌면 이 줄만 고친다.
export const PUMSEM_EDITION = '2026 건설공사 표준품셈 (정오표 1차 반영)';

const LIST_META = {
  title: '품셈 찾아보기 — 2026 건설공사 표준품셈 공종별 기준',
  description: '2026 건설공사 표준품셈의 공종별 인력·시공량 기준을 원문 표와 함께 확인하고, 내 조건으로 견적을 계산해 보세요.',
};

export function pumsemMeta(page: PumsemData | null) {
  if (!page) return LIST_META;
  return {
    title: `${page.title} 품셈 (${page.division} ${page.no}) — 2026 표준품셈 | 건셈`,
    description: `2026 표준품셈 ${page.division} ${page.no} ${page.title}: ${page.summary}. 원문 표·주석(${page.printed_page}쪽)과 계산 예시를 확인하고 내 조건으로 계산해 보세요.`,
  };
}

export const pumsemPath = (page: PumsemData | null) => (page ? `/pumsem/${page.slug}` : '/pumsem');
export const noteText = (note: Note) => (typeof note === 'string' ? note : note.text);
export const firstNote = (page: PumsemData) => noteText(page.blocks.find(b => b.notes?.length)!.notes![0]);

// 계산 예시: 화면에 보이는 반올림 값으로 다음 계산을 한다 — 사람이 손으로 검산해도 같은 값이 나오게.
const round2 = (n: number) => Math.round(n * 100) / 100;
const round3 = (n: number) => Math.round(n * 1000) / 1000;
export function computeExample(example: Example) {
  if (example.kind === 'daily') return example.cases.map(c => {
    const days = round2(example.amount / c.perDay);
    return { label: c.label, perDay: c.perDay, days, crew: c.crew.map(m => ({ ...m, amount: round2(days * m.qty) })) };
  });
  if (example.kind === 'per_unit') return example.cases.map(c => ({
    label: c.label, days: null as number | null, perDay: null as number | null,
    crew: c.crew.map(m => ({ ...m, amount: round2(example.amount * m.qty) })),
  }));
  return example.cases.map(c => ({ label: c.label, factors: c.factors, output: round3(c.factors.reduce((v, f) => v * f, example.base)) }));
}

function cellProps(cell: Cell) {
  return typeof cell === 'string'
    ? { text: cell, props: {} }
    : { text: cell.t, props: { rowSpan: cell.rs, colSpan: cell.cs, className: cell.l ? 'ps-left' : undefined } };
}

function GridTable({ grid, caption, className = 'ps-table' }: { grid: Grid; caption?: string; className?: string }) {
  return <table className={className}>
    {caption && <caption>{caption}</caption>}
    <thead>{grid.head.map((row, r) => <tr key={r}>{row.map((cell, i) => {
      const { text, props } = cellProps(cell);
      return <th key={i} scope={props.colSpan ? 'colgroup' : 'col'} {...props}>{text}</th>;
    })}</tr>)}</thead>
    <tbody>{grid.body.map((row, r) => <tr key={r}>{row.map((cell, i) => {
      const { text, props } = cellProps(cell);
      return i === 0 && !(typeof cell !== 'string' && cell.cs) ? <th key={i} scope="row" {...props}>{text}</th> : <td key={i} {...props}>{text}</td>;
    })}</tr>)}</tbody>
  </table>;
}

function Notes({ notes }: { notes: Note[] }) {
  return <ul className="ps-notes">{notes.map(note => {
    const item = typeof note === 'string' ? { text: note } : note;
    return <li key={item.text}>{item.text}
      {item.grid && <GridTable grid={item.grid} className="ps-table ps-note-table" />}
      {item.explain && <p className="ps-explain"><span>풀이</span> {item.explain}</p>}
    </li>;
  })}</ul>;
}

function SourceBlock({ block, page, index }: { block: Block; page: PumsemData; index: number }) {
  const id = `ps-block-${index}`;
  const heading = block.heading ?? (block.basis ? `기준 표 ${block.basis}` : '기준 표');
  return <section aria-labelledby={id}>
    <h2 id={id}>{heading}</h2>
    {block.grid && <GridTable grid={block.grid} caption={block.heading ? block.basis : undefined} />}
    {block.image && <details className="ps-original">
      <summary>{`원문 표 이미지 보기 (${block.printed_page}쪽)`}</summary>
      <img src={block.image} alt={`${page.source_title} 원문 표 (${block.printed_page}쪽)`} loading="lazy" />
      <p>{`원문 표 이미지 · 2026 건설공사 표준품셈 ${block.printed_page}쪽`}</p>
    </details>}
    {block.notes && block.notes.length > 0 && <>
      {block.grid && <h3 className="ps-notes-title">주석 [주]</h3>}
      <Notes notes={block.notes} />
    </>}
  </section>;
}

function WorkExample({ example }: { example: Example }) {
  if (example.kind === 'factor') {
    const rows = computeExample(example) as { label: string; factors: number[]; output: number }[];
    return <section aria-labelledby="ps-example-title">
      <h2 id="ps-example-title">계산 예시: 하루 시공량 구하기</h2>
      <p className="ps-example-lead">{`${example.baseLabel} ${example.base}${example.unit}에 계수를 곱합니다.`}</p>
      <table className="ps-table ps-example">
        <thead><tr><th scope="col">조건</th>{example.factorNames.map(f => <th key={f} scope="col">{f}</th>)}<th scope="col">하루 시공량</th></tr></thead>
        <tbody>{rows.map(row => <tr key={row.label}><th scope="row">{row.label}</th>
          {row.factors.map((f, i) => <td key={i}>{f.toFixed(1)}</td>)}
          <td>{`${example.base} × ${row.factors.map(f => f.toFixed(1)).join(' × ')} = ${row.output}${example.unit}`}</td></tr>)}</tbody>
      </table>
      <p className="help-small">펌프차 이동·재셋팅 감액(회당 5%)은 넣지 않은 계산입니다.</p>
    </section>;
  }
  const cases = computeExample(example) as { label: string; perDay: number | null; days: number | null; crew: (Crew & { amount: number })[] }[];
  const names = Array.from(new Set(cases.flatMap(c => c.crew.map(m => m.name))));
  const daily = example.kind === 'daily';
  return <section aria-labelledby="ps-example-title">
    <h2 id="ps-example-title">{`계산 예시: ${example.amount}${example.unit}를 ${example.verb}`}</h2>
    <p className="ps-example-lead">{daily
      ? '하루 시공량으로 나눠 작업일수를 구하고, 하루 인원을 곱해 필요한 인력을 구합니다.'
      : `물량에 ${example.unit}당 인원을 곱해 필요한 인력을 구합니다.`}</p>
    <table className="ps-table ps-example">
      <thead><tr><th scope="col">구분</th>{cases.map(c => <th key={c.label} scope="col">{c.label}</th>)}</tr></thead>
      <tbody>
        {daily && <tr><th scope="row">작업일수</th>{cases.map(c => <td key={c.label}>{`${example.amount} ÷ ${c.perDay} = ${c.days}일`}</td>)}</tr>}
        {names.map(name => <tr key={name}><th scope="row">{name}</th>{cases.map(c => {
          const member = c.crew.find(m => m.name === name);
          if (!member) return <td key={c.label}>—</td>;
          return <td key={c.label}>{daily ? `${member.amount}${member.unit}` : `${example.amount} × ${member.qty} = ${member.amount}${member.unit}`}</td>;
        })}</tr>)}
      </tbody>
    </table>
    <p className="help-small">{daily
      ? '작업일수는 소수 셋째 자리에서 반올림한 뒤 인원을 곱했어요. 비고·주석의 할증·감액·경비는 넣지 않은 순수 인력 계산입니다.'
      : '비고·주석의 할증·경비는 넣지 않은 순수 인력 계산입니다.'}</p>
  </section>;
}

function Detail({ page }: { page: PumsemData }) {
  const ask = `${page.division} 품셈 ${page.no} ${page.title} 기준으로 견적 내줘. 물량: `;
  return <article className="lp-container ps-detail">
    <nav className="ps-crumbs" aria-label="현재 위치"><a href="/pumsem">품셈 찾아보기</a> › <span>{`${page.division} · ${page.chapter}`}</span></nav>
    <p className="help-eyebrow">{`2026 건설공사 표준품셈 · ${page.division} ${page.no}`}</p>
    <h1>{page.title}</h1>
    <p className="help-lead">{page.summary}</p>
    <dl className="ps-facts">
      <div><dt>적용 기준</dt><dd>{PUMSEM_EDITION}</dd></div>
      <div><dt>부문·절</dt><dd>{`${page.division}부문 ${page.no} ${page.source_title}`}</dd></div>
      <div><dt>원문 위치</dt><dd>{`${page.chapter} · ${page.printed_page}쪽`}</dd></div>
      {page.history && <div><dt>제정·보완</dt><dd>{page.history}</dd></div>}
    </dl>

    {page.blocks.map((block, i) => <SourceBlock key={i} block={block} page={page} index={i} />)}

    {page.example && <WorkExample example={page.example} />}

    <section className="ps-cta" aria-labelledby="ps-cta-title">
      <h2 id="ps-cta-title">내 현장 물량으로 계산해 보기</h2>
      <p>물량과 조건을 적으면 이 기준으로 인력·비용을 계산하고 산출근거를 보여 드려요. 링크를 눌러도 바로 전송되지 않아요.</p>
      <div className="help-actions">
        <a className="lp-button" href={chatExampleUrl(ask)}>이 기준으로 견적 질문하기</a>
        <a className="help-text-link" href={chatExampleUrl(`${page.division} 품셈 ${page.no} ${page.title}에 대해 궁금한 점: `)}>이 기준에 대해 물어보기</a>
      </div>
    </section>

    {page.related.length > 0 && <section aria-labelledby="ps-related-title">
      <h2 id="ps-related-title">함께 확인하면 좋은 기준</h2>
      <ul className="ps-related">{page.related.map(r => {
        const target = PUMSEM_PAGES.find(p => p.division === r.division && p.no === r.no);
        const label = `${r.division} ${r.no} ${r.title}`;
        return <li key={`${r.division}${r.no}`}>{target
          ? <a href={pumsemPath(target)}>{label}</a>
          : <a href={chatExampleUrl(`${r.division} 품셈 ${r.no} ${r.title} 기준을 알려줘`)}>{label} <span>(건셈에 물어보기)</span></a>}</li>;
      })}</ul>
    </section>}

    <p className="help-small ps-disclaimer">표와 주석은 2026 건설공사 표준품셈 원문을 옮긴 것입니다. 실제 적용 전에는 원문과 현장 조건을 확인해 주세요.</p>
  </article>;
}

function List() {
  const chapters = new Map<string, PumsemData[]>();
  PUMSEM_PAGES.forEach(page => chapters.set(`${page.division} · ${page.chapter}`, [...(chapters.get(`${page.division} · ${page.chapter}`) ?? []), page]));
  return <>
    <div className="lp-container help-hero"><p className="help-eyebrow">2026 건설공사 표준품셈</p>
      <h1>품셈 찾아보기</h1>
      <p className="help-lead">자주 찾는 공종의 인력·시공량 기준을 원문 표와 주석으로 확인하세요.<br className="help-desktop-break" /> 내 현장 물량으로 계산하려면 각 기준에서 바로 질문할 수 있어요.</p>
    </div>
    <div className="lp-container ps-list">{Array.from(chapters).map(([chapter, pages]) => <section key={chapter} aria-label={chapter}>
      <h2>{chapter}</h2>
      <ul>{pages.map(page => <li key={page.slug}><a href={pumsemPath(page)}><strong>{`${page.no} ${page.title}`}</strong><span>{page.summary}</span></a></li>)}</ul>
    </section>)}</div>
  </>;
}

export default function PumsemPage({ slug }: { slug: string | null }) {
  const page = slug ? PUMSEM_PAGES.find(p => p.slug === slug) ?? null : null;
  return <HelpLayout path={pumsemPath(page)} meta={pumsemMeta(page)}>{page ? <Detail page={page} /> : <List />}</HelpLayout>;
}
