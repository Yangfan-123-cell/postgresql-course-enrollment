<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { errorMessage, http } from "../api/client";
import { TERM, TERMS } from "./config";

interface Overview {
  total_enrollments: number;
  open_sections: number;
  avg_utilization: number;
  waitlist_total: number;
  selection_open: boolean;
}
interface Course { course_name: string; picks: number }
interface Point { ts: string; count: number }
interface Audit {
  activity: { id: number; actor_id: number; section_id: number; action: string; created_at: string }[];
  discrepancies: { section_id: number; capacity: number; enrolled_count: number; actual: number; drift: number }[];
}

const term = ref(TERM.code);
const hours = ref(6);
const loading = ref(false);
const error = ref("");
const data = ref<{ overview: Overview; courses: Course[]; points: Point[]; audit: Audit }>();
const chart = computed(() => {
  const points = data.value?.points ?? [];
  const peak = Math.max(1, ...points.map(p => p.count));
  return points.map((p, i) =>
    [12 + 576 * i / Math.max(1, points.length - 1), 134 - 116 * p.count / peak].join(","),
  ).join(" ");
});
const actions: Record<string, string> = {
  ENROLL: "选课", DROP: "退课", PROMOTE: "候补晋升", DROP_WAITLIST: "取消候补",
};

async function load() {
  loading.value = true;
  error.value = "";
  data.value = undefined;
  try {
    const [overview, hot, series, audit] = await Promise.all([
      http.get<Overview>("/stats/overview"),
      http.get<{ items: Course[] }>("/stats/hot-courses"),
      http.get<{ points: Point[] }>("/stats/enrollment-series", { params: { term: term.value, hours: hours.value } }),
      http.get<Audit>("/stats/audit"),
    ]);
    data.value = { overview: overview.data, courses: hot.data.items, points: series.data.points, audit: audit.data };
  } catch (cause) {
    error.value = errorMessage(cause);
  } finally {
    loading.value = false;
  }
}
onMounted(load);
</script>

<template>
  <div class="stats-dashboard">
    <h1>教务统计</h1>
    <form @submit.prevent="load">
      <label>趋势学期 <select v-model="term" :disabled="loading">
        <option v-for="item in TERMS" :key="item.code" :value="item.code">{{ item.name }}</option>
      </select></label>
      <label>趋势范围 <select v-model.number="hours" :disabled="loading">
        <option :value="6">最近 6 小时</option>
        <option :value="24">最近 24 小时</option>
      </select></label>
      <button type="submit" :disabled="loading">刷新数据</button>
    </form>
    <p v-if="loading" role="status">正在读取统计数据…</p>
    <p v-else-if="error" role="alert">{{ error }}</p>
    <template v-else-if="data">
      <section>
        <h2>全局概览</h2>
        <dl class="metrics">
          <div><dt>有效选课</dt><dd>{{ data.overview.total_enrollments }}</dd></div>
          <div><dt>有余位的教学班</dt><dd>{{ data.overview.open_sections }}</dd></div>
          <div><dt>平均名额利用率</dt><dd>{{ (100 * data.overview.avg_utilization).toFixed(1) }}%</dd></div>
          <div><dt>候补记录</dt><dd>{{ data.overview.waitlist_total }}</dd></div>
          <div><dt>选课状态</dt><dd>{{ data.overview.selection_open ? "开放" : "关闭" }}</dd></div>
        </dl>
      </section>
      <section>
        <h2>热门课程</h2>
        <ol v-if="data.courses.length">
          <li v-for="(course, index) in data.courses" :key="index">{{ course.course_name }} · {{ course.picks }} 条有效选课</li>
        </ol>
        <p v-else>暂无有效选课。</p>
      </section>
      <section>
        <h2>选课趋势</h2>
        <p>每五分钟获得名额的次数，含候补晋升。</p>
        <svg v-if="data.points.length" viewBox="0 0 600 150" role="img" aria-label="选课趋势折线图">
          <path d="M12 134 H588" stroke="currentColor" opacity=".25" />
          <polyline :points="chart" fill="none" stroke="currentColor" stroke-width="2" />
        </svg>
        <details v-if="data.points.length">
          <summary>查看时间和次数</summary>
          <ul><li v-for="point in data.points" :key="point.ts">{{ new Date(point.ts).toLocaleString("zh-CN") }} · {{ point.count }} 次</li></ul>
        </details>
        <p v-else>暂无趋势数据。</p>
      </section>
      <section>
        <h2>选课对账</h2>
        <p v-if="!data.audit.discrepancies.length">未发现计数差异或超额班级。</p>
        <table v-else>
          <thead><tr><th>教学班</th><th>容量</th><th>登记人数</th><th>实际人数</th><th>差额</th></tr></thead>
          <tbody><tr v-for="row in data.audit.discrepancies" :key="row.section_id">
            <td>{{ row.section_id }}</td><td>{{ row.capacity }}</td><td>{{ row.enrolled_count }}</td>
            <td>{{ row.actual }}</td><td>{{ row.drift }}</td>
          </tr></tbody>
        </table>
      </section>
      <section>
        <h2>最近审计记录</h2>
        <p v-if="!data.audit.activity.length">暂无操作记录。</p>
        <table v-else>
          <thead><tr><th>时间</th><th>操作</th><th>用户编号</th><th>教学班</th></tr></thead>
          <tbody><tr v-for="row in data.audit.activity" :key="row.id">
            <td>{{ new Date(row.created_at).toLocaleString("zh-CN") }}</td>
            <td>{{ actions[row.action] ?? row.action }}</td><td>{{ row.actor_id }}</td><td>{{ row.section_id }}</td>
          </tr></tbody>
        </table>
      </section>
    </template>
  </div>
</template>

<style scoped>
.stats-dashboard { display: grid; gap: 1rem; }
.stats-dashboard section { border: 1px solid #dce3ed; border-radius: .75rem; padding: 1rem; overflow-x: auto; }
.stats-dashboard form, .metrics { display: flex; gap: 1rem; flex-wrap: wrap; }
.metrics dd { margin: 0; font-size: 1.35rem; font-weight: 700; }
.stats-dashboard svg { width: 100%; max-width: 52rem; color: #245aa8; }
.stats-dashboard table { width: 100%; border-collapse: collapse; }
.stats-dashboard th, .stats-dashboard td { padding: .5rem; text-align: left; border-bottom: 1px solid #dce3ed; }
</style>
