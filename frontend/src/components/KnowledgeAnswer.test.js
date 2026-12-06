import React, {act} from 'react';
import {createRoot} from 'react-dom/client';
import KnowledgeAnswer from './KnowledgeAnswer';
let node,root;
beforeEach(()=>{global.IS_REACT_ACT_ENVIRONMENT=true;node=document.createElement('div');document.body.appendChild(node);root=createRoot(node);});
afterEach(()=>{act(()=>root.unmount());node.remove();});
const base={answer:'조건을 확인해 주세요.',answer_status_label:'확인 필요',sources:[],related:[],review_material:[],alternatives:[],confirmations:[]};
test('review material is distinct from answer evidence',()=>{
 const source={id:'r',division:'건축부문',section_no:'6-4-3',section_title:'방수',printed_page:606,pdf_page:662,lines:[{n:1,text:'원문',display:'원문'}],image_url:'/api/source/p662.png'};
 act(()=>root.render(<KnowledgeAnswer result={{...base,review_material:[source]}}/>));
 expect(node.textContent).toContain('확인 필요');expect(node.textContent).toContain('검토용 원문');expect(node.textContent).not.toContain('답변 근거 ·');
 expect(node.querySelector('img').getAttribute('src')).toBe('/api/source/p662.png');
});
test('confirmed citations show original line and source page',()=>{
 const source={id:'s',division:'기계설비부문',section_no:'6-2-2',section_title:'적산열량계',printed_page:680,pdf_page:736,lines:[{n:1,text:'배관공 0.569',display:'배관공 0.569',cited:true}]};
 act(()=>root.render(<KnowledgeAnswer result={{...base,answer_status_label:'답변 확인',answer:'0.569인입니다.',sources:[source]}}/>));
 expect(node.textContent).toContain('답변 확인');expect(node.textContent).toContain('인쇄 680쪽');expect(node.textContent).toContain('배관공 0.569');
});
test('work log line shows only the real work done',()=>{
 act(()=>root.render(<KnowledgeAnswer result={{...base,work_log:{searches:2,reads:1,calcs:0,rewrites:1,passed:true}}}/>));
 expect(node.querySelector('.ka-worklog').textContent).toBe('품셈 검색 2번 · 원문 1곳 확인 · 검사 후 1번 고쳐 씀 · 검사 통과');
 act(()=>root.render(<KnowledgeAnswer result={base}/>));
 expect(node.querySelector('.ka-worklog')).toBeNull();
});
test('ambiguous numbers show alternatives without values',()=>{
 act(()=>root.render(<KnowledgeAnswer result={{...base,alternatives:[{division:'건축',number:'4-1-1',title:'먹매김'},{division:'토목',number:'4-1-1',title:'다른 절'}]}}/>));
 expect(node.querySelectorAll('li')).toHaveLength(2);expect(node.textContent).toContain('먹매김');
});
test('chunks from the same section and page share one card',()=>{
 const a={id:'a',division:'공통부문',section_no:'6-1-4',section_title:'펌프차 타설',printed_page:130,pdf_page:186,lines:[{n:1,text:'가',display:'가'}]};
 act(()=>root.render(<KnowledgeAnswer result={{...base,review_material:[a,{...a,id:'b',lines:[{n:2,text:'나',display:'나'}]}]}}/>));
 expect(node.querySelectorAll('.ka-source')).toHaveLength(1);expect(node.textContent).toContain('나');
});
test('loop answer shows headline first, role labels, and the used table cell only',()=>{
 const reason={id:'a',kind:'설명',role:'basis',division:'건축부문',section_no:'4-3-2',section_title:'기초앵커 설치',printed_page:591,pdf_page:647,frame:[],
  lines:[{n:1,text:'앵커(D13mm이하)',display:'앵커(D13mm이하)',cited:true,values:['13']}]};
 const table={id:'b',kind:'표',role:'alternative',division:'건축부문',section_no:'1-2-6',section_title:'앵커 볼트 설치',printed_page:574,pdf_page:630,
  frame:['기준: (개당)','머리글: 구분 | 단위 | 수량 ø16이하 | 수량 ø20이하'],
  lines:[{n:1,text:'철골공 | 단위 인 | 수량 ø16이하 0.05 | 수량 ø20이하 0.08',display:'철골공 | 단위 인 | 수량 ø16이하 0.05 | 수량 ø20이하 0.08',cited:true,values:['0.05']},
         {n:2,text:'비고 | 긴 설명',display:'비고 | 긴 설명',cited:false,values:[]}]};
 act(()=>root.render(<KnowledgeAnswer result={{...base,answer_status_label:'답변 확인',headline:'못 써요.',verdict:'no',answer:'D13 이하 기준이에요.',sources:[reason,table]}}/>));
 expect(node.querySelector('.ka-headline').textContent).toBe('못 써요.');
 expect(node.querySelector('.ka-verdict').textContent).toBe('아니요');
 expect([...node.querySelectorAll('.ka-source-tag')].map(t=>t.textContent)).toEqual(['판단 근거','대신 쓸 기준']);
 const hits=[...node.querySelectorAll('td.hit')].map(t=>t.textContent);
 expect(hits).toEqual(['0.05']);
 expect(node.querySelector('th.hit').textContent).toBe('수량 ø16이하');
 expect(node.textContent).toContain('기준 (개당)');
 expect(node.querySelector('td[colspan="3"]').textContent).toBe('긴 설명');   // 칸이 모자란 줄은 마지막 칸을 넓힌다
});
test('tables with different headers on one page stay apart and shared-cell marks are hidden',()=>{
 const t=(id,head,line)=>({id,kind:'표',role:'basis',division:'건축부문',section_no:'2-1-1',section_title:'벽돌 쌓기',printed_page:579,pdf_page:635,
  frame:[`머리글: ${head}`],lines:[{n:1,text:line,display:line,cited:true,values:['25']}]});
 act(()=>root.render(<KnowledgeAnswer result={{...base,sources:[t('a','구분 | 수량 | 시공량 0.5B','조적공 | 수량 3 | 시공량 0.5B 25 [공동값#1]'),t('b','구분 | 수량 0.5B','벽돌 | 수량 0.5B 75')]}}/>));
 expect(node.querySelectorAll('.ka-source')).toHaveLength(2);
 expect(node.querySelector('td.hit').textContent).toBe('25');
 expect(node.textContent).not.toContain('공동값');
});
