<script setup lang="ts">
import { onMounted, provide } from 'vue';
import { initThemeRuntime } from '@/composables/useTheme';

// vue-echarts THEME_KEY, kept as a string so sign-in doesn't import the chart runtime.
provide('ecTheme', { textStyle: { fontFamily: getComputedStyle(document.body).fontFamily } });

onMounted(() => {
  initThemeRuntime();
});
</script>

<template>
  <slot />
</template>
