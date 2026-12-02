<script setup lang="ts">
import { computed, onMounted, ref, shallowRef, type ShallowRef } from "vue";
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
interface Block<T> {
  data?: T;
  loading: boolean;
  error: string;
}

const overview = shallowRef<Block<Overview>>({ loading: false, error: "" });
const hot = shallowRef<Block<Course[]>>({ loading: false, error: "" });
const trend = shallowRef<Block<{ term: string; hours: number; points: Point[] }>>({
  loading: false, error: "",
});
const audit = shallowRef<Block<Audit>>({ loading: false, error: "" });
const loading = computed(() =>
  overview.value.loading || hot.value.loading || trend.value.loading || audit.value.loading,
);
const chart = computed(() => {
  const points = trend.value.data?.points ?? [];
  const peak = Math.max(1, ...points.map(p => p.count));
  return points.map((p, i) =>
    [12 + 576 * i / Math.max(1, points.length - 1), 134 - 116 * p.count / peak].join(","),
  ).join(" ");
});
const actions: Record<string, string> = {
  ENROLL: "选课", DROP: "退课", PROMOTE: "候补晋升", DROP_WAITLIST: "取消候补",
};

async function loadBlock<T>(block: ShallowRef<Block<T>>, request: () => Promise<T>) {
  block.value = { ...block.value, loading: true, error: "" };
  try {
    block.value = { data: await request(), loading: false, error: "" };
  } catch (cause) {
    block.value = { ...block.value, loading: false, error: errorMessage(cause) };
  }
}

function load() {
  const params = { term: term.value.trim(), hours: hours.value };
  if (loading.value || !params.term || params.term.length > 20) return;
  void loadBlock(overview, async () => (await http.get<Overview>("/stats/overview")).data);
  void loadBlock(hot, async () => (await http.get<{ items: Course[] }>("/stats/hot-courses")).data.items);
  void loadBlock(trend, async () => {
    const { data } = await http.get<{ points: Point[] }>("/stats/enrollment-series", { params });
    return { ...params, points: data.points };
  });
  void loadBlock(audit, async () => (await http.get<Audit>("/stats/audit")).data);
}
onMounted(load);
</script>

<template>
  <div class="stats-dashboard">
    <h1>教务统计</h1>
    <form @submit.prevent="load">
      <label>趋势学期
        <input v-model.trim="term" list="stats-terms" required maxlength="20" pattern=".*\S.*"
          placeholder="例如 2027-FALL" :disabled="loading" />
      </label>
      <datalist id="stats-terms">
        <option v-for="item in TERMS" :key="item.code" :value="item.code">{{ item.name }}</option>
      </datalist>
      <label>趋势范围 <select v-model.number="hours" :disabled="loading">
        <option :value="6">最近 6 小时</option>
        <option :value="24">最近 24 小时</option>
      </select></label>
      <button type="submit" :disabled="loading">刷新数据</button>
    </form>
    <section>
      <h2>全局概览</h2>
      <p v-if="overview.loading" role="status">正在读取…</p>
      <p v-if="overview.error" role="alert">{{ overview.error }}{{ overview.data ? "，显示上次成功的数据。" : "" }}</p>
      <dl v-if="overview.data" class="metrics">
        <div><dt>有效选课</dt><dd>{{ overview.data.total_enrollments }}</dd></div>
        <div><dt>有余位的教学班</dt><dd>{{ overview.data.open_sections }}</dd></div>
        <div><dt>平均名额利用率</dt><dd>{{ (100 * overview.data.avg_utilization).toFixed(1) }}%</dd></div>
        <div><dt>候补记录</dt><dd>{{ overview.data.waitlist_total }}</dd></div>
        <div><dt>选课状态</dt><dd>{{ overview.data.selection_open ? "开放" : "关闭" }}</dd></div>
      </dl>
    </section>
    <section>
      <h2>热门课程</h2>
      <p v-if="hot.loading" role="status">正在读取…</p>
      <p v-if="hot.error" role="alert">{{ hot.error }}{{ hot.data ? "，显示上次成功的数据。" : "" }}</p>
      <ol v-if="hot.data?.length">
        <li v-for="(course, index) in hot.data" :key="index">{{ course.course_name }} · {{ course.picks }} 条有效选课</li>
      </ol>
      <p v-else-if="hot.data">暂无有效选课。</p>
    </section>
    <section>
      <h2>选课趋势</h2>
      <p>每五分钟获得名额的次数，含候补晋升。</p>
      <p v-if="trend.loading" role="status">正在读取…</p>
      <p v-if="trend.error" role="alert">{{ trend.error }}{{ trend.data ? "，显示上次成功的数据。" : "" }}</p>
      <p v-if="trend.data">{{ trend.data.term }} · 最近 {{ trend.data.hours }} 小时</p>
      <svg v-if="trend.data?.points.length" viewBox="0 0 600 150" role="img" aria-label="选课趋势折线图">
        <path d="M12 134 H588" stroke="currentColor" opacity=".25" />
        <polyline :points="chart" fill="none" stroke="currentColor" stroke-width="2" />
      </svg>
      <details v-if="trend.data?.points.length">
        <summary>查看时间和次数</summary>
        <ul><li v-for="point in trend.data.points" :key="point.ts">{{ new Date(point.ts).toLocaleString("zh-CN") }} · {{ point.count }} 次</li></ul>
      </details>
      <p v-else-if="trend.data">暂无趋势数据。</p>
    </section>
    <section>
      <h2>选课对账</h2>
      <p v-if="audit.loading" role="status">正在读取…</p>
      <p v-if="audit.error" role="alert">{{ audit.error }}{{ audit.data ? "，显示上次成功的数据。" : "" }}</p>
      <p v-if="audit.data && !audit.data.discrepancies.length">未发现计数差异或超额班级。</p>
      <table v-else-if="audit.data">
        <thead><tr><th>教学班</th><th>容量</th><th>登记人数</th><th>实际人数</th><th>差额</th></tr></thead>
        <tbody><tr v-for="row in audit.data.discrepancies" :key="row.section_id">
          <td>{{ row.section_id }}</td><td>{{ row.capacity }}</td><td>{{ row.enrolled_count }}</td>
          <td>{{ row.actual }}</td><td>{{ row.drift }}</td>
        </tr></tbody>
      </table>
    </section>
    <section>
      <h2>最近审计记录</h2>
      <p v-if="audit.loading" role="status">正在读取…</p>
      <p v-if="audit.error" role="alert">{{ audit.error }}{{ audit.data ? "，显示上次成功的数据。" : "" }}</p>
      <p v-if="audit.data && !audit.data.activity.length">暂无操作记录。</p>
      <table v-else-if="audit.data">
        <thead><tr><th>时间</th><th>操作</th><th>用户编号</th><th>教学班</th></tr></thead>
        <tbody><tr v-for="row in audit.data.activity" :key="row.id">
          <td>{{ new Date(row.created_at).toLocaleString("zh-CN") }}</td>
          <td>{{ actions[row.action] ?? row.action }}</td><td>{{ row.actor_id }}</td><td>{{ row.section_id }}</td>
        </tr></tbody>
      </table>
    </section>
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
