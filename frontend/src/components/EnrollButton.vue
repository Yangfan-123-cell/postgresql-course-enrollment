<script setup lang="ts">
import Icon from "../views/widgets/Icon.vue";
defineProps<{ busy: boolean; unavailable?: boolean }>();
defineEmits<{ enroll: [] }>();
</script>

<template>
  <button type="button" :disabled="busy || unavailable" @click="$emit('enroll')">
    <slot name="icon"><Icon name="check" :size="16" /></slot>
    <slot>{{ busy ? "提交中…" : "提交选课" }}</slot>
  </button>
</template>
