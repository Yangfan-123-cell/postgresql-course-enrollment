<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { errorMessage, TOKEN_KEY } from "../api/client";
import { useCart, type CartItem } from "../stores/cart";
import { useEnrollment } from "../stores/enrollment";
import Icon from "./widgets/Icon.vue";
import TimetableGrid from "../components/TimetableGrid.vue";
import type { GridCell } from "./widgets/grid";
import { CREDIT_RULE } from "./config";
import { colorOf, conflictNames, meetingText } from "./format";

const cart = useCart(),
  store = useEnrollment(),
  submitting = ref<number | "batch">(),
  ready = ref(false),
  refreshError = ref(""),
  error = ref(""),
  message = ref("");

const busy = computed(
  () => !ready.value || submitting.value !== undefined || store.busy.length > 0,
);
const enrolledIds = computed(() => new Set(store.items.map((e) => e.section_id)));
const waitingIds = computed(() => new Set(store.waiting.map((w) => w.section_id)));
const enrolledRefs = computed(() =>
  store.items.map((e) => ({
    id: e.section_id,
    name: e.course.name,
    meetings: e.meetings,
  })),
);
// 先排除已选、候补以及和正式课表冲突的课程，再比较剩余意向课。
const candidates = computed(() => cart.items.filter(canSubmit));
const cartRefs = computed(() =>
  candidates.value.map((c) => ({
    id: c.section_id,
    name: c.name,
    term: c.term,
    meetings: c.meetings,
  })),
);

function enrolledConflicts(item: CartItem) {
  if (isDone(item.section_id)) return [];
  return conflictNames(item.meetings, enrolledRefs.value, item.section_id);
}
function internalConflicts(item: CartItem) {
  if (!canSubmit(item)) return [];
  return conflictNames(
    item.meetings,
    cartRefs.value.filter((other) => other.term === item.term),
    item.section_id,
  );
}
function isDone(id: number) {
  return enrolledIds.value.has(id) || waitingIds.value.has(id);
}
function canSubmit(item: CartItem) {
  return !isDone(item.section_id) && !enrolledConflicts(item).length;
}

const submittable = computed(() =>
  candidates.value.filter((item) => !internalConflicts(item).length),
);
const batchCredits = computed(() =>
  submittable.value.reduce((sum, item) => sum + item.credits, 0),
);

const previewCells = computed<GridCell[]>(() => {
  const real: GridCell[] = store.items.flatMap((e) =>
    e.meetings.map((m, i) => ({
      key: `e-${e.section_id}-${i}`,
      weekday: m.weekday,
      start_period: m.start_period,
      end_period: m.end_period,
      title: e.course.name,
      sub: `${m.start_period}–${m.end_period} 节 · 已选`,
      color: colorOf(e.section_id),
      to: `/sections/${e.section_id}`,
    })),
  );
  const ghost: GridCell[] = submittable.value.flatMap((c) =>
    c.meetings.map((m, i) => ({
      key: `c-${c.section_id}-${i}`,
      weekday: m.weekday,
      start_period: m.start_period,
      end_period: m.end_period,
      title: c.name,
      sub: `${m.start_period}–${m.end_period} 节 · 意向`,
      color: colorOf(c.section_id),
      to: `/sections/${c.section_id}`,
      ghost: true,
    })),
  );
  return [...real, ...ghost];
});

const hasWeekend = computed(() => previewCells.value.some((c) => c.weekday > 5));

async function refresh() {
  ready.value = false;
  refreshError.value = "";
  try {
    await store.refresh();
    ready.value = true;
  } catch (e) {
    refreshError.value = `个人列表刷新失败，${errorMessage(e)}`;
  }
}

async function submit(single?: CartItem) {
  if (busy.value || (single ? !canSubmit(single) : !submittable.value.length)) return;
  submitting.value = single?.section_id ?? "batch";
  error.value = "";
  message.value = "";
  let ok = 0;
  let wait = 0;
  const failed: string[] = [];
  // 固定本次提交清单，避免成功移除某项后改变后续提交范围。
  const items = single ? [single] : submittable.value;
  const token = sessionStorage.getItem(TOKEN_KEY);
  const sameSession = () => token && sessionStorage.getItem(TOKEN_KEY) === token;
  for (const [index, item] of items.entries()) {
    // 同一学生每秒最多写入五次，等待期间可能退出或切换账号。
    if (index > 0) await new Promise((resolve) => setTimeout(resolve, 210));
    if (!sameSession()) break;
    try {
      const res = await store.enroll(item.section_id, true);
      if (!sameSession()) break;
      if (res.status === "ENROLLED") {
        ok++;
        if (single) message.value = `已选中《${item.name}》`;
        cart.remove(item.section_id);
      } else {
        wait++;
        if (single) {
          message.value = `已加入《${item.name}》候补队列，当前第 ${res.waitlist.position} 位`;
        }
      }
    } catch (e) {
      failed.push(`《${item.name}》：${errorMessage(e)}`);
    }
  }
  if (!single && (ok || wait)) {
    message.value = `批量提交完成：${ok} 门选课成功，${wait} 门进入候补。`;
  }
  error.value = failed.join("；");
  if (sameSession()) await refresh();
  submitting.value = undefined;
}

onMounted(refresh);
</script>
<template>
  <div class="page-heading">
    <div>
      <p class="eyebrow">COURSE PLANNER</p>
      <h1>选课单</h1>
      <p class="muted">
        选课单保存在本机，不占名额。一键提交会跳过已选、候补和时间冲突的课程。
      </p>
    </div>
    <div class="heading-actions">
      <RouterLink to="/hall" class="btn">
        <Icon name="grid" :size="16" />继续挑课
      </RouterLink>
      <button
        class="primary"
        :disabled="busy || !submittable.length"
        @click="submit()"
      >
        <Icon name="send" :size="16" />
        {{ submitting === "batch" ? "批量提交中…" : `一键提交 (${submittable.length})` }}
      </button>
    </div>
  </div>

  <div class="stat-strip">
    <div class="stat-tile">
      <span>选课单课程</span>
      <strong>{{ cart.items.length }} <small>门 · {{ cart.credits }} 学分</small></strong>
    </div>
    <div class="stat-tile">
      <span>当前已选</span>
      <strong>{{ store.items.length }} <small>门 · {{ store.credits }} 学分</small></strong>
    </div>
    <div class="stat-tile">
      <span>可批量提交</span>
      <strong>{{ submittable.length }} <small>门 · {{ batchCredits }} 学分</small></strong>
    </div>
    <div class="stat-tile">
      <span>预计总学分（本批全部选中）</span>
      <strong>{{ store.credits + batchCredits }} <small>/ {{ CREDIT_RULE.max }}</small></strong>
    </div>
  </div>

  <p v-if="message" role="status" class="notice success">
    <Icon name="check-circle" />{{ message }}
  </p>
  <p v-if="error" role="alert" class="notice error">{{ error }}</p>
  <p v-if="refreshError" role="alert" class="notice error">
    {{ refreshError }}
    <button class="sm" @click="refresh">重试刷新</button>
  </p>

  <div v-if="!cart.items.length" class="panel empty-state">
    <Icon name="bookmark" :size="36" />
    <p>选课单还是空的，去选课大厅点击课程右上角的星标即可加入规划。</p>
    <RouterLink to="/hall" class="btn primary">前往选课大厅</RouterLink>
  </div>

  <div v-else class="split-layout">
    <section class="cart-list">
      <article
        v-for="item in cart.items"
        :key="item.section_id"
        class="panel cart-card"
        :class="{
          'is-conflict': enrolledConflicts(item).length || internalConflicts(item).length,
        }"
      >
        <div class="cart-main">
          <div class="cart-head">
            <span class="course-code">{{ item.code }}</span>
            <span class="tag">{{ item.dept }}</span>
            <span class="tag">{{ item.credits }} 学分</span>
            <span v-if="enrolledIds.has(item.section_id)" class="badge green">已选中</span>
            <span v-else-if="waitingIds.has(item.section_id)" class="badge amber">候补中</span>
          </div>
          <RouterLink :to="`/sections/${item.section_id}`" class="course-title">
            {{ item.name }}
          </RouterLink>
          <p class="muted small">
            {{ item.teacher }} · {{ meetingText(item.meetings) }}
          </p>
          <p v-if="enrolledConflicts(item).length" class="conflict-hint">
            <Icon name="alert" :size="15" />与已选课程《{{
              enrolledConflicts(item).join("》《")
            }}》时间冲突
          </p>
          <p v-else-if="internalConflicts(item).length" class="conflict-hint warn">
            <Icon name="alert" :size="15" />与选课单中《{{
              internalConflicts(item).join("》《")
            }}》时间重叠，请单独择一提交
          </p>
        </div>
        <div class="cart-actions">
          <button
            class="primary sm"
            :disabled="busy || !canSubmit(item)"
            @click="submit(item)"
          >
            {{
              store.busy.includes(item.section_id)
                ? "提交中…"
                : enrolledIds.has(item.section_id)
                  ? "已选"
                  : waitingIds.has(item.section_id)
                    ? "候补中"
                    : "提交选课"
            }}
          </button>
          <button
            class="sm danger"
            :disabled="submitting !== undefined"
            @click="cart.remove(item.section_id)"
          >
            移出
          </button>
        </div>
      </article>
    </section>

    <section class="panel preview-panel">
      <div class="panel-head">
        <div>
          <h2>批量提交预览</h2>
          <p class="muted small">实线为已选课程，虚线为本次可批量提交的课程</p>
        </div>
        <RouterLink to="/timetable" class="small">完整课表 →</RouterLink>
      </div>
      <div class="timetable-wrap compact">
        <TimetableGrid :cells="previewCells" :weekend="hasWeekend" :highlight-today="false" />
      </div>
    </section>
  </div>
</template>
