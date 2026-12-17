// S2. 两组使用相同的 VUS、DURATION 和 COURSE_TERM，避免误读终端变量 TERM。
import http from 'k6/http';
import { check, sleep } from 'k6';
import { SharedArray } from 'k6/data';
import { Counter, Trend } from 'k6/metrics';

const BASE = __ENV.BASE || 'http://localhost:8000';
const COURSE_TERM = __ENV.COURSE_TERM || '2026-FALL';

const fileTokens = __ENV.TOKENS_FILE
  ? new SharedArray('browse token', () => {
      const tokens = JSON.parse(open(__ENV.TOKENS_FILE));
      if (!Array.isArray(tokens) || !tokens[0]) {
        throw new Error('TOKENS_FILE must contain at least one token');
      }
      return tokens.slice(0, 1);
    })
  : null;

const listRequests = new Counter('list_requests');
const listLatency = new Trend('list_latency_ms', true);
const serverError = new Counter('server_error_5xx');
const status200 = new Counter('status_200');

export const options = {
  thresholds: { checks: ['rate==1'] },
  scenarios: {
    browse: {
      executor: 'constant-vus',
      vus: Number(__ENV.VUS || 100),
      duration: __ENV.DURATION || '30s',
    },
  },
};

export function setup() {
  if (fileTokens) return;

  const res = http.post(
    `${BASE}/api/v1/auth/login`,
    JSON.stringify({ student_no: 'S0001', password: 'Passw0rd!' }),
    { headers: { 'Content-Type': 'application/json' } },
  );
  if (res.status !== 200) throw new Error(`Browse login failed: ${res.status}`);
  return { token: res.json('access_token') };
}

export default function (data) {
  const token = fileTokens ? fileTokens[0] : data.token;
  const res = http.get(
    `${BASE}/api/v1/sections?term=${encodeURIComponent(COURSE_TERM)}&page=1&size=20`,
    {
      headers: { Authorization: `Bearer ${token}` },
      tags: { name: 'GET /sections' },
    },
  );

  listRequests.add(1);
  listLatency.add(res.timings.duration);
  serverError.add(Number(res.status >= 500 && res.status < 600));
  status200.add(Number(res.status === 200));
  check(res, {
    'nonempty page for requested term': (r) => {
      if (r.status !== 200) return false;
      try {
        const items = r.json('items');
        return Array.isArray(items) && items.length > 0 && items.every((item) => item.term === COURSE_TERM);
      } catch {
        return false;
      }
    },
  });
  sleep(1 + Math.random() * 2);
}
