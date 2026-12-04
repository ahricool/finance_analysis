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
    description="全站共享。开启后加入每15分钟的短线行情汇总，闭合分钟继续跟踪形态和保护位。关闭会移出汇总并清除跟踪。"
    :read="fetchOpportunityAlert"
    :save="saveOpportunityAlert"
  />
</template>
