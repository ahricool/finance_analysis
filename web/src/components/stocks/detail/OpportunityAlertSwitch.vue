<script setup lang="ts">
import SymbolPreferenceSwitch from './SymbolPreferenceSwitch.vue';
import { fetchOpportunityAlert, saveOpportunityAlert } from '@/api/opportunityAlert';

defineProps<{ symbol: string; contract?: boolean }>();
</script>

<template>
  <SymbolPreferenceSwitch
    :symbol="symbol"
    :contract="contract"
    label="短线机会提醒"
    description="全站共享 · 仅在已有的 1 分钟 K 线满足短线机会条件时提醒。"
    :read="fetchOpportunityAlert"
    :save="saveOpportunityAlert"
  />
</template>
