// S1. Use TOKENS_FILE to assign a seeded student to each VU.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { SharedArray } from 'k6/data';
import { Counter, Rate, Trend } from 'k6/metrics';

const BASE = __ENV.BASE || 'http://localhost:8000';
const SECTION_ID = Number(__ENV.TARGET_SECTION_ID || 1);
const STUDENTS = Number(__ENV.STUDENTS || 200);
const ITERATIONS = Number(__ENV.ITERATIONS || 1);
const MODE = __ENV.MODE || 'burst';

if (MODE !== 'burst' && MODE !== 'ramping') {
  throw new Error('MODE must be burst or ramping');
}

const fileTokens = __ENV.TOKENS_FILE
  ? new SharedArray('grab tokens', () => {
      const tokens = JSON.parse(open(__ENV.TOKENS_FILE));
      if (!Array.isArray(tokens) || tokens.length < STUDENTS) {
        throw new Error('TOKENS_FILE must contain at least STUDENTS tokens');
      }
      return tokens;
    })
  : null;

const enrolled201 = new Counter('enrolled_201');
const waitlisted202 = new Counter('waitlisted_202');
const failed409 = new Counter('failed_409');
const alreadyEnrolled = new Counter('already_enrolled_409');
const sectionFull = new Counter('section_full_409');
const optimisticConflict = new Counter('optimistic_conflict_409');
const lockRetry = new Counter('optimistic_retry_exhausted');
const serializationFailure = new Counter('sqlstate_40001');
const rateLimited = new Counter('rate_limited_429');
const serverError = new Counter('server_error_5xx');
const timeConflict = new Rate('time_conflict_rate');
const grabLatency = new Trend('grab_latency_ms', true);

const burst = {
  executor: 'per-vu-iterations',
  vus: STUDENTS,
  iterations: ITERATIONS,
  maxDuration: '60s',
  gracefulStop: '0s',
};

const ramping = {
  executor: 'ramping-vus',
  startVUs: 0,
  stages: [
    { duration: '30s', target: Math.floor(STUDENTS * 0.2) },
    { duration: '60s', target: STUDENTS },
    { duration: '90s', target: STUDENTS },
    { duration: '30s', target: 0 },
  ],
  gracefulRampDown: '10s',
};

export const options = {
  scenarios: { grab: MODE === 'burst' ? burst : ramping },
  summaryTrendStats: ['avg', 'min', 'med', 'p(90)', 'p(95)', 'p(99)', 'max'],
};

export function setup() {
  if (fileTokens) return;

  const tokens = [];
  for (let i = 1; i <= STUDENTS; i++) {
    const studentNo = 'S' + String(i).padStart(4, '0');
    const res = http.post(
      `${BASE}/api/v1/auth/login`,
      JSON.stringify({ student_no: studentNo, password: 'Passw0rd!' }),
      { headers: { 'Content-Type': 'application/json' } },
    );
    if (res.status === 200) {
      tokens.push(res.json('access_token'));
    } else {
      console.error(`login failed for ${studentNo}: ${res.status}`);
    }
  }
  if (tokens.length === 0) throw new Error('No login tokens obtained. Check the seed data and BASE.');
  return { tokens };
}

export default function (data) {
  const tokens = fileTokens || data.tokens;
  const token = tokens[(__VU - 1) % tokens.length];
  const res = http.post(
    `${BASE}/api/v1/enrollments`,
    JSON.stringify({ section_id: SECTION_ID, allow_waitlist: true }),
    {
      headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}` },
      tags: { name: 'POST /enrollments' },
      timeout: '10s',
    },
  );

  let code;
  let sqlstate;
  if (res.status === 409) {
    try {
      code = res.json('error.code');
      sqlstate = res.json('error.details.sqlstate');
    } catch {
      // Still count an HTTP 409 if it has no JSON error body.
    }
  }

  grabLatency.add(res.timings.duration);
  enrolled201.add(Number(res.status === 201));
  waitlisted202.add(Number(res.status === 202));
  failed409.add(Number(res.status === 409));
  alreadyEnrolled.add(Number(code === 'ALREADY_ENROLLED'));
  sectionFull.add(Number(code === 'SECTION_FULL'));
  optimisticConflict.add(Number(code === 'OPTIMISTIC_CONFLICT'));
  lockRetry.add(Number(code === 'OPTIMISTIC_CONFLICT'));
  serializationFailure.add(Number(sqlstate === '40001'));
  rateLimited.add(Number(res.status === 429));
  serverError.add(Number(res.status >= 500 && res.status < 600));
  timeConflict.add(code === 'TIME_CONFLICT');

  if (res.status === 201) {
    check(res, { 'enrolled 201': (r) => r.json('status') === 'ENROLLED' });
  } else if (res.status === 202) {
    check(res, { 'waitlisted 202': (r) => r.json('status') === 'WAITLISTED' });
  }

  if (MODE === 'ramping') sleep(0.5 + Math.random() * 1.5);
}
