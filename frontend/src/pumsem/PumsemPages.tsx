import React from 'react';
import { HelpLayout } from '../help/HelpPages';
import { chatExampleUrl } from '../help/exampleCatalog';
import PAGES from './pages.json';
import '../landing/Landing.css';
import '../help/HelpPages.css';
import './PumsemPages.css';

type Table = { head: string[]; group: string; rows: string[][]; merged_from: number };
export type PumsemData = {
  slug: string; division: string; no: string; title: string; history: string | null; summary: string;
  basis: string | null; chapter: string; printed_page: number; pdf_page: number; image: string;
  table: Table | null; notes: string[]; explain?: string[]; related: { division: string; no: string; title: string }[];
};
export const PUMSEM_PAGES = PAGES as PumsemData[];

// 원문 판·정오표가 바뀌면 이 줄만 고친다.
export const PUMSEM_EDITION = '2026 건설공사 표준품셈 (정오표 1차 반영)';

const LIST_META = {
  title: '품셈 찾아보기 — 2026 건설공사 표준품셈 공종별 기준',
  description: '2026 건설공사 표준품셈의 공종별 인력·시공량 기준을 원문 표와 함께 확인하고, 내 조건으로 견적을 계산해 보세요.',
};

export function pumsemMeta(page: PumsemData | null) {
  if (!page) return LIST_META;
  const people = page.table ? page.table.rows.map(row => `${row[0]} ${row[2]}${row[1]}`).join('·') : '';
  return {
    title: `${page.title} 품셈 (${page.division} ${page.no}) — 2026 표준품셈 | 건셈`,
    description: `2026 표준품셈 ${page.division} ${page.no} ${page.title} ${page.basis ?? ''} 기준${people ? `: ${people}` : ''}. 원문 표·주석(${page.printed_page}쪽)과 함께 확인하고 내 조건으로 계산해 보세요.`,
  };
}

// 계산 예시: 하루 시공량(값 칸)과 하루 인원(수량 칸)으로 예시 물량의 작업일수·인원을 코드로 계산한다.
export const EXAMPLE_AREA = 100;
const round2 = (n: number) => Math.round(n * 100) / 100;
export function workExample(table: Table, area = EXAMPLE_AREA) {
  const qty = table.merged_from - 1;
  return table.head.slice(table.merged_from).map((label, i) => {
    const perDay = Number(table.rows[0][table.merged_from + i]);
    // 화면에 보이는 반올림 작업일수로 곱한다: 사람이 표를 보고 손으로 검산해도 같은 값이 나오게.
    const days = round2(area / perDay);
    return { label, perDay, days, crew: table.rows.map(row => ({ name: row[0], unit: row[1], amount: round2(days * Number(row[qty])) })) };
  });
}

function WorkExample({ table }: { table: Table }) {
  const cases = workExample(table);
  const unit = table.group.match(/\((.+)\)/)?.[1] ?? '';
  return <section aria-labelledby="ps-example-title">
    <h2 id="ps-example-title">{`계산 예시: ${EXAMPLE_AREA}${unit}를 시공하면`}</h2>
    <p className="ps-example-lead">하루 시공량으로 나눠 작업일수를 구하고, 하루 인원을 곱해 필요한 인력을 구합니다.</p>
    <table className="ps-table ps-example">
      <thead><tr><th scope="col">구분</th>{cases.map(c => <th key={c.label} scope="col">{c.label}</th>)}</tr></thead>
      <tbody>
        <tr><th scope="row">작업일수</th>{cases.map(c => <td key={c.label}>{`${EXAMPLE_AREA} ÷ ${c.perDay} = ${c.days}일`}</td>)}</tr>
        {table.rows.map((row, r) => <tr key={row[0]}><th scope="row">{row[0]}</th>
          {cases.map(c => <td key={c.label}>{`${c.crew[r].amount}${c.crew[r].unit}`}</td>)}</tr>)}
      </tbody>
    </table>
    <p className="help-small">작업일수는 소수 셋째 자리에서 반올림한 뒤 인원을 곱했어요. 주석의 할증·경비는 넣지 않은 순수 인력 계산입니다.</p>
  </section>;
}

export const pumsemPath = (page: PumsemData | null) => (page ? `/pumsem/${page.slug}` : '/pumsem');

function SourceTable({ table, basis }: { table: Table; basis: string | null }) {
  const values = table.head.slice(table.merged_from);
  return <table className="ps-table">
    <caption>{basis}</caption>
    <thead>
      <tr>{table.head.slice(0, table.merged_from).map(h => <th key={h} rowSpan={2} scope="col">{h}</th>)}<th colSpan={values.length} scope="colgroup">{table.group}</th></tr>
      <tr>{values.map(h => <th key={h} scope="col">{h}</th>)}</tr>
    </thead>
    <tbody>{table.rows.map((row, i) => <tr key={row[0]}>
      {row.slice(0, table.merged_from).map((cell, j) => j === 0 ? <th key={j} scope="row">{cell}</th> : <td key={j}>{cell}</td>)}
      {i === 0 && row.slice(table.merged_from).map((cell, j) => <td key={`v${j}`} rowSpan={table.rows.length}>{cell}</td>)}
    </tr>)}</tbody>
  </table>;
}

function Detail({ page }: { page: PumsemData }) {
  const ask = `${page.division} 품셈 ${page.no} ${page.title} 기준으로 견적 내줘. 물량: `;
  return <article className="lp-container ps-detail">
    <nav className="ps-crumbs" aria-label="현재 위치"><a href="/pumsem">품셈 찾아보기</a> › <span>{page.division} · {page.chapter}</span></nav>
    <p className="help-eyebrow">2026 건설공사 표준품셈 · {page.division} {page.no}</p>
    <h1>{page.title}</h1>
    <p className="help-lead">{page.summary}</p>
    <dl className="ps-facts">
      <div><dt>적용 기준</dt><dd>{PUMSEM_EDITION}</dd></div>
      <div><dt>부문·절</dt><dd>{page.division}부문 {page.no}</dd></div>
      <div><dt>원문 위치</dt><dd>{page.chapter} · {page.printed_page}쪽</dd></div>
      {page.history && <div><dt>제정·보완</dt><dd>{page.history}</dd></div>}
    </dl>

    <section aria-labelledby="ps-table-title">
      <h2 id="ps-table-title">기준 표 {page.basis}</h2>
      {page.table && <SourceTable table={page.table} basis={page.basis} />}
      <details className="ps-original">
        <summary>원문 표 이미지 보기 ({page.printed_page}쪽)</summary>
        <img src={page.image} alt={`${page.title} 원문 표 (${page.printed_page}쪽)`} loading="lazy" />
        <p>원문 표 이미지 · 2026 건설공사 표준품셈 {page.printed_page}쪽</p>
      </details>
    </section>

    {page.table && <WorkExample table={page.table} />}

    {page.notes.length > 0 && <section aria-labelledby="ps-notes-title">
      <h2 id="ps-notes-title">주석 [주]</h2>
      <ol className="ps-notes">{page.notes.map((note, i) => <li key={note}>{note.replace(/^[①-⑳]\s*/, '')}
        {page.explain?.[i] && <p className="ps-explain"><span>풀이</span> {page.explain[i]}</p>}</li>)}</ol>
    </section>}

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
        return <li key={`${r.division}${r.no}`}>{target
          ? <a href={pumsemPath(target)}>{r.division} {r.no} {r.title}</a>
          : <a href={chatExampleUrl(`${r.division} 품셈 ${r.no} ${r.title} 기준을 알려줘`)}>{r.division} {r.no} {r.title} <span>(건셈에 물어보기)</span></a>}</li>;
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
      <ul>{pages.map(page => <li key={page.slug}><a href={pumsemPath(page)}><strong>{page.no} {page.title}</strong><span>{page.summary}</span></a></li>)}</ul>
    </section>)}</div>
  </>;
}

export default function PumsemPage({ slug }: { slug: string | null }) {
  const page = slug ? PUMSEM_PAGES.find(p => p.slug === slug) ?? null : null;
  return <HelpLayout path={pumsemPath(page)} meta={pumsemMeta(page)}>{page ? <Detail page={page} /> : <List />}</HelpLayout>;
}
