<script setup lang="ts">
import { onMounted, ref } from "vue";
import { api } from "../api";
import { errorMessage } from "../api/client";
import { useEnrollment } from "../stores/enrollment";
import Icon from "./widgets/Icon.vue";
import { dateText, fillLevel } from "./format";

const store = useEnrollment(),
  error = ref(""),
  message = ref(""),
  loading = ref(false),
  pending = ref<number>(),
  busy = ref(false);

async function load() {
  loading.value = true;
  error.value = "";
  try {
    await store.refresh();
  } catch (e) {
    error.value = errorMessage(e);
  } finally {
    loading.value = false;
  }
}
async function cancel() {
  if (!pending.value) return;
  busy.value = true;
  error.value = "";
  try {
    await api.cancelWaitlist(pending.value);
    pending.value = undefined;
    message.value = "已退出候补队列。";
    await load();
  } catch (e) {
    error.value = errorMessage(e);
    pending.value = undefined;
    try {
      await store.refresh();
    } catch {
      error.value += "；刷新失败，请手动重试";
    }
  } finally {
    busy.value = false;
  }
}
onMounted(load);
</script>
<template>
  <div class="page-heading">
    <div>
      <p class="eyebrow">WAITING LIST</p>
      <h1>候补队列</h1>
      <p class="muted">出现空余名额后系统自动晋升，刷新可查看最新结果。</p>
    </div>
    <button @click="load" :disabled="loading">
      <Icon name="refresh" :size="15" />刷新排位
    </button>
  </div>

  <p class="notice info-banner">
    <Icon name="info" :size="16" />
    退课后按入队顺序递补。若此时与已选课程冲突，名额顺延给下一位同学。
  </p>

  <p v-if="error" role="alert" class="notice error">{{ error }}</p>
  <p v-if="message" role="status" class="notice success">
    <Icon name="check-circle" />{{ message }}
  </p>
  <p v-if="loading" class="empty">正在刷新…</p>
  <div v-else class="course-grid">
    <article v-for="item in store.waiting" :key="item.id" class="course-card wait-card">
      <div class="card-top">
        <span class="badge amber">候补中</span>
        <span class="muted small">教学班 #{{ item.section_id }}</span>
      </div>
      <h2>{{ item.course_name }}</h2>
      <div class="queue-position">
        <strong>{{ item.position }}</strong>
        <div>
          <span>当前排位</span>
          <small>{{ item.position === 1 ? "已在队首，等待空位" : `前面还有 ${item.position - 1} 人` }}</small>
        </div>
      </div>
      <div class="capacity-line">
        <span>班级人数 {{ item.section_enrolled }} / {{ item.section_capacity }}</span>
        <span>{{ Math.round((item.section_enrolled / Math.max(1, item.section_capacity)) * 100) }}%</span>
      </div>
      <div class="meter" :class="fillLevel(item.section_enrolled, item.section_capacity)">
        <span
          :style="{
            width: `${Math.min(100, (item.section_enrolled / Math.max(1, item.section_capacity)) * 100)}%`,
          }"
        ></span>
      </div>
      <p class="small muted">加入时间 {{ dateText(item.joined_at) }}</p>
      <div class="card-actions">
        <RouterLink :to="`/sections/${item.section_id}`">查看课程</RouterLink>
        <button class="danger" @click="pending = item.id">放弃候补</button>
      </div>
    </article>
  </div>
  <div v-if="!loading && !store.waiting.length && !error" class="panel empty-state">
    <Icon name="clock" :size="34" />
    <p>暂无候补课程。已晋升的课程可在“我的课程”中查看。</p>
    <RouterLink to="/hall" class="btn primary">浏览课程</RouterLink>
  </div>
  <div v-if="pending" class="modal-backdrop">
    <section
      class="modal"
      role="dialog"
      aria-modal="true"
      aria-labelledby="cancel-title"
    >
      <h2 id="cancel-title">放弃本次候补？</h2>
      <p>退出后再次加入将重新排队。</p>
      <div class="actions end">
        <button :disabled="busy" @click="pending = undefined">取消</button>
        <button class="danger" :disabled="busy" @click="cancel">
          确认放弃
        </button>
      </div>
    </section>
  </div>
</template>
