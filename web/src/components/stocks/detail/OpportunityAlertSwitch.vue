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
    description="全站共享。形态确认后按提醒方向跟踪。反向、转震荡或触及保护位时提醒并结束。关闭会清除该标的跟踪。"
    :read="fetchOpportunityAlert"
    :save="saveOpportunityAlert"
  />
</template>
