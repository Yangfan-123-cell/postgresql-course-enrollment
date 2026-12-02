<script setup lang="ts">
defineProps<{ selected?: boolean; conflict?: boolean }>();
</script>

<template>
  <article class="course-card" :class="{ 'is-selected': selected, 'is-conflict': conflict }">
    <slot />
  </article>
</template>
