<script setup lang="ts">
import { ref } from "vue";
import { useRouter } from "vue-router";
import { useAuth } from "../stores/auth";
import { errorMessage } from "../api/client";
import Icon from "./widgets/Icon.vue";
import Emblem from "./widgets/Emblem.vue";
import { TERM } from "./config";

const REMEMBER_KEY = "course-enrollment-remember";
const remembered = localStorage.getItem(REMEMBER_KEY) || "";
const no = ref(remembered),
  password = ref(""),
  remember = ref(Boolean(remembered)),
  reveal = ref(false),
  busy = ref(false),
  error = ref("");
const auth = useAuth(),
  router = useRouter(),
  mock = import.meta.env.VITE_MOCK_API === "true";
function fill(account: string) {
  no.value = account;
  password.value = "Passw0rd!";
}
async function submit() {
  busy.value = true;
  error.value = "";
  try {
    await auth.login(no.value.trim(), password.value);
    if (remember.value) localStorage.setItem(REMEMBER_KEY, no.value.trim());
    else localStorage.removeItem(REMEMBER_KEY);
    await router.replace(auth.user?.role === "admin" ? "/admin" : "/hall");
  } catch (e) {
    error.value = errorMessage(e);
  } finally {
    busy.value = false;
  }
}
</script>
<template>
  <div class="login-layout">
    <section class="login-intro">
      <div class="login-brand">
        <Emblem :size="52" />
        <div>
          <strong>课序</strong>
          <span>GRADUATE COURSE SELECTION SYSTEM</span>
        </div>
      </div>
      <div class="login-hero">
        <p class="eyebrow">{{ TERM.name }}</p>
        <h1>研究生选课服务</h1>
        <p class="lead">查询课程余位，安排每周课表，跟踪候补进度。</p>
      </div>
      <img class="campus" src="/campus.svg" alt="" />
    </section>
    <section class="login-form">
      <form @submit.prevent="submit">
        <p class="eyebrow">WELCOME BACK</p>
        <h2>登录选课系统</h2>
        <p class="muted">请使用学号或教务账号登录</p>
        <div class="field">
          <label for="login-no">账号</label>
          <div class="input-wrap">
            <Icon name="user" />
            <input
              id="login-no"
              v-model="no"
              autocomplete="username"
              placeholder="请输入学号或管理员账号"
              required
              maxlength="20"
            />
          </div>
        </div>
        <div class="field">
          <label for="login-password">密码</label>
          <div class="input-wrap">
            <Icon name="lock" />
            <input
              id="login-password"
              v-model="password"
              :type="reveal ? 'text' : 'password'"
              autocomplete="current-password"
              placeholder="请输入密码"
              required
            />
            <button
              type="button"
              class="input-addon"
              :aria-label="reveal ? '隐藏密码' : '显示密码'"
              @click="reveal = !reveal"
            >
              <Icon :name="reveal ? 'eye-off' : 'eye'" />
            </button>
          </div>
        </div>
        <div class="login-options">
          <label class="inline"><input v-model="remember" type="checkbox" />记住账号</label>
        </div>
        <p v-if="error" class="notice error" role="alert">{{ error }}</p>
        <button class="primary full lg" :disabled="busy">
          {{ busy ? "登录中…" : "登录" }}
        </button>
        <div v-if="mock" class="demo-box">
          <div><Icon name="info" :size="16" /><strong>Mock 演示模式</strong> · 密码 Passw0rd!</div>
          <div class="demo-actions">
            <button type="button" @click="fill('S0001')">学生演示 S0001</button>
            <button type="button" @click="fill('admin')">教务演示 admin</button>
          </div>
        </div>
      </form>
      <small class="login-copy">© 2026 高级数据库系统课程项目 · 课序选课平台</small>
    </section>
  </div>
</template>
