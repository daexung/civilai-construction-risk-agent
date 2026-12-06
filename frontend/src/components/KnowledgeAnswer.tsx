import React from 'react';
import { ChevronDown } from 'lucide-react';
import type { KnowledgeResult, KnowledgeSource } from '../types';
import './KnowledgeAnswer.css';

const page = (s: KnowledgeSource) => (s.printed_page ? `인쇄 ${s.printed_page}쪽` : `PDF ${s.pdf_page}쪽`);

// 같은 절·같은 쪽에서 나온 조각은 한 카드로 합친다(같은 제목이 여러 번 보이지 않게). 머리글이 다른 표는 따로 둔다.
function group(sources: KnowledgeSource[]): KnowledgeSource[] {
  const byKey = new Map<string, KnowledgeSource>();
  for (const s of sources) {
    const key = `${s.division}|${s.section_no}|${s.pdf_page}|${s.frame?.find(f => f.startsWith('머리글:')) ?? ''}`;
    const seen = byKey.get(key);
    if (!seen) byKey.set(key, { ...s, lines: [...s.lines] });
    else seen.lines.push(...s.lines.filter(l => !seen.lines.some(x => x.n === l.n && x.text === l.text)));
  }
  return Array.from(byKey.values());
}

type Line = KnowledgeSource['lines'][number];
const same = (a: string, b: string) => a === b || (a !== '' && !isNaN(+a) && !isNaN(+b) && +a === +b);

// 표 조각은 '행이름 | 머리글 값 | 머리글 값' 한 줄로 저장돼 있다. 틀의 머리글로 가로세로 표를 다시 편다.
// 칸 수가 머리글보다 많은 줄은 원문 그대로 한 칸에 보여 준다(잘못 맞추지 않게).
function Table({ source }: { source: KnowledgeSource }) {
  const head = source.frame?.find(f => f.startsWith('머리글:'));
  if (source.kind !== '표' || !head) return null;
  const cols = head.slice('머리글:'.length).trim().split(' | ');
  const basis = source.frame?.find(f => f.startsWith('기준:'))?.slice('기준:'.length).trim();
  // [공동값#1]은 '여러 행에 걸친 같은 칸' 표시라 표에서는 값만 보인다.
  const cellsOf = (l: Line) => (l.display || l.text).replace(/\s*\[공동값#\d+\]/g, '').split(' | ').map((c, i) =>
    i > 0 && cols[i] && c.startsWith(cols[i]) ? c.slice(cols[i].length).trim() || '-' : c);
  const hitCols = new Set<number>();
  const rows = source.lines.map(l => {
    const cells = cellsOf(l);
    const hits = cells.map((c, i) => i > 0 && cells.length <= cols.length && !!l.values?.some(v => same(c, v)));
    hits.forEach((h, i) => h && hitCols.add(i));
    return { l, cells, hits };
  });
  return <div className="ka-table-wrap">
    {basis && <p className="ka-table-basis">기준 {basis}</p>}
    <table className="ka-table">
      <thead><tr>{cols.map((c, i) => <th key={i} className={hitCols.has(i) ? 'hit' : undefined}>{c}</th>)}</tr></thead>
      <tbody>{rows.map(({ l, cells, hits }, r) => <tr key={r} className={l.cited ? 'cited' : undefined}>
        {cells.length > cols.length
          ? <td colSpan={cols.length}>{l.display || l.text}</td>
          : cells.map((c, i) => <td key={i} className={hits[i] ? 'hit' : undefined}
              colSpan={i === cells.length - 1 ? cols.length - i : undefined}>{c}</td>)}
      </tr>)}</tbody>
    </table>
  </div>;
}

const ROLE_LABEL = (s: KnowledgeSource) => s.role === 'alternative' ? '대신 쓸 기준'
  : !s.role ? '답변 근거' : s.kind === '표' && s.lines.some(l => l.values?.length) ? '쓴 숫자' : '판단 근거';

function Source({ source, review }: { source: KnowledgeSource; review: boolean }) {
  const table = Table({ source });  // 표로 펼 수 없으면 null → 줄 목록
  return <details className="ka-source" open={!review && !!source.role}>
    <summary>
      <span className={`ka-source-tag${review ? ' review' : ''}`}>{review ? '검토용 원문' : ROLE_LABEL(source)}</span>
      <span className="ka-source-title">{source.division} {source.section_no} {source.section_title}</span>
      <span className="ka-source-page">{page(source)}</span>
      <ChevronDown size={16} className="ka-chevron" aria-hidden />
    </summary>
    <div className="ka-source-body">
      {table ?? source.lines.map((line, i) => <p key={`${line.n}-${i}`} className={line.cited ? 'cited' : undefined}>
        {line.cited && <strong>인용 · </strong>}{line.display || line.text}</p>)}
      {source.image_url && <details className="ka-image"><summary>원문 쪽 이미지 보기</summary>
        <img loading="lazy" src={source.image_url} alt={`PDF ${source.pdf_page}쪽 원문`} /></details>}
    </div>
  </details>;
}

const VERDICT: Record<string, string> = { yes: '예', no: '아니요', depends: '조건에 따라' };

function workLine(w: NonNullable<KnowledgeResult['work_log']>): string {
  return [`품셈 검색 ${w.searches}번`, w.reads && `원문 ${w.reads}곳 확인`, w.calcs && `계산 ${w.calcs}번`,
    w.rewrites && `검사 후 ${w.rewrites}번 고쳐 씀`, w.passed ? '검사 통과' : '검사 미통과'].filter(Boolean).join(' · ');
}

export default function KnowledgeAnswer({ result }: { result: KnowledgeResult }) {
  const evidence = group(result.sources || []);
  const evidenceIds = new Set((result.sources || []).map(s => s.id));
  const review = group([...(result.related || []), ...(result.review_material || [])].filter(s => !evidenceIds.has(s.id)));
  return <section className="ka" aria-label="품셈 근거 답변">
    <div className="ka-badges">
      <span className={`ka-status status-${result.answer_status || 'unknown'}`}>{result.answer_status_label}</span>
      {result.verdict && VERDICT[result.verdict] && <span className={`ka-verdict v-${result.verdict}`}>{VERDICT[result.verdict]}</span>}
    </div>
    {result.headline && <p className="ka-headline">{result.headline}</p>}
    <p className={`ka-answer${result.headline ? ' detail' : ''}`}>{result.answer}</p>
    {result.work_log && <p className="ka-worklog">{workLine(result.work_log)}</p>}
    {!!result.confirmations?.length && <div className="ka-confirm">
      <strong>확인할 것</strong>
      {result.confirmations.map((c, i) => <p key={i}>{c.text}</p>)}
    </div>}
    {!!result.alternatives?.length && <ul className="ka-list">{result.alternatives.map((a, i) =>
      <li key={i}><b>{a.division} {a.number}</b> {a.title}</li>)}</ul>}
    {result.list && <div className="ka-included"><p>{result.list.note}</p><ul className="ka-list">{result.list.included.map((a, i) =>
      <li key={i}><b>{a.division} {a.number}</b> {a.title}</li>)}</ul></div>}
    {!!(evidence.length || review.length) && <div className="ka-sources">
      {evidence.map(s => <Source key={s.id} source={s} review={false} />)}
      {review.map(s => <Source key={s.id} source={s} review={true} />)}
    </div>}
  </section>;
}
