<script setup lang="ts">
import SymbolPreferenceSwitch from './SymbolPreferenceSwitch.vue';
import { fetchMinuteForecastPreference, saveMinuteForecastPreference } from '@/api/minuteForecast';

defineProps<{ symbol: string; contract?: boolean }>();
</script>

<template>
  <SymbolPreferenceSwitch
    :symbol="symbol"
    :contract="contract"
    label="1min K 预测"
    :description="contract ? 'Kronos · 连续自然分钟 · 最多 60 根' : '全站共享 · 开启后使用已有的 1 分钟 K 线预测未来最多 60 根，截止当日收盘；数据不足时跳过。'"
    :read="fetchMinuteForecastPreference"
    :save="saveMinuteForecastPreference"
  />
</template>
