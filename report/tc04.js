// TC-04 [운영]: 화면별 API P95 3초 이하. 로그인 뒤 조회(GET)만 한다.
// 동시 사용자 VUS명(홀수 = 공정 엔지니어, 짝수 = 품질 담당자) × 화면별 30회, 요청마다 1초 간격.
// 실행 방법은 README "부하 테스트 (k6)". 종료 코드가 0이 아니면 P95가 낮아도 실패다.
import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';

const API = `${__ENV.BASE_URL || 'http://host.docker.internal:8000'}/api/v1`;
const SCREENS = {
  dashboard: '/campaigns/active?product_code=13',
  card: '/batches/850/card',
  history: '/campaigns/history?product_code=13&period=all',
  reports: '/incidents',
  summary: '/incidents/summary',
};

const thresholds = { checks: ['rate==1'] };
for (const name of Object.keys(SCREENS)) {
  thresholds[`http_req_duration{screen:${name}}`] = ['p(95)<=3000'];
}

export const options = {
  noCookiesReset: true, // 로그인 쿠키 유지
  scenarios: {
    tc04: { executor: 'per-vu-iterations', vus: Number(__ENV.VUS || 50), iterations: 30 },
  },
  summaryTrendStats: ['avg', 'med', 'p(95)', 'max', 'count'],
  thresholds,
};

export default function () {
  if (__ITER === 0) {
    const [login_id, password] = __VU % 2 === 1 ? ['pro', __ENV.PRO_PW] : ['qa', __ENV.QA_PW];
    const res = http.post(`${API}/auth/login`, JSON.stringify({ login_id, password }), {
      headers: { 'Content-Type': 'application/json' },
    });
    // 로그인 없이 재면 401이 몇 ms 만에 와서 P95가 통과로 보인다 → 전체 중단
    if (res.status !== 204) exec.test.abort(`로그인 실패: ${login_id} ${res.status}`);
  }
  for (const [screen, path] of Object.entries(SCREENS)) {
    const res = http.get(API + path, { tags: { screen } });
    check(res, { [`${screen} 200`]: (r) => r.status === 200 });
    sleep(1);
  }
}
