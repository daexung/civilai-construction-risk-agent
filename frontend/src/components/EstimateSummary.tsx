import React from 'react';
import { ChatResponse, ComputedResult, StatementRow } from '../types';

const won = (value: number | string | null | undefined) =>
  value == null ? '—' : `${Number(value).toLocaleString('ko-KR')}원`;

function row(rows: StatementRow[], name: string): StatementRow | undefined {
  return rows.find(item => item.name === name);
}

/** 견적 결과 맨 위 요약: 무엇을·얼마나·얼마, 그리고 이 금액에 빠진 것. 표와 근거는 아래 '자세히 보기'에 둔다. */
export default function EstimateSummary({ response }: { response: ChatResponse }) {
  const rows = response.tables.statement_rows;
  const total = row(rows, '도급액');
  if (total?.amount == null) return null;
  const multi = response.multi_trade_items ?? [];
  const result = response.result && 'unit_basis' in response.result ? response.result as ComputedResult : null;
  const volume = response.priced?.reference_amounts?.volume;
  const unit = result?.unit_basis.per.replace(/^1/, '') ?? '';
  const title = multi.length > 1 ? `${multi.length}개 작업 통합 견적` : response.work?.title ?? '견적 결과';
  const quantity = multi.length > 1 ? null : volume ? `${Number(volume).toLocaleString('ko-KR')}${unit}` : null;

  const material = row(rows, '재료비');
  const parts = [
    { label: '재료비', amount: material?.amount },
    { label: '노무비', amount: row(rows, '노무비 계')?.amount },
    { label: '경비', amount: row(rows, '경비 계')?.amount },
  ];
  const unpriced = [
    ...(response.priced?.unpriced ?? []).map(item => item.name),
    ...multi.flatMap(item => item.not_calculated_scope.map(entry => entry.name)),
  ];
  const missing = [
    ...(material && Number(material.amount) === 0 ? ['자재·제품 구입비 (재료비 0원)'] : []),
    ...unpriced.filter((name, index) => unpriced.indexOf(name) === index),
  ];

  return <section className="estimate-summary" aria-label="견적 요약">
    <div className="estimate-summary-head">
      <strong className="estimate-summary-title">{title}</strong>
      {quantity && <span className="estimate-summary-quantity">{quantity}</span>}
    </div>
    <div className="estimate-summary-total">
      <span>도급액</span>
      <strong>{won(total.amount)}</strong>
      <small>부가가치세 포함 · 참고용 초안</small>
    </div>
    <ul className="estimate-summary-parts">
      {parts.map(part => <li key={part.label}><span>{part.label}</span><b>{won(part.amount)}</b></li>)}
    </ul>
    {missing.length > 0 && <div className="estimate-summary-missing">
      <strong>이 금액에 들어가지 않은 것</strong>
      <ul>{missing.map(name => <li key={name}>{name}</li>)}</ul>
    </div>}
  </section>;
}
