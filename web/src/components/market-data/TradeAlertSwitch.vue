<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { Switch } from '@/components/ui/switch';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { readTradeAlerts, saveTradeAlerts, type TradeVenue } from '@/api/tradeAlerts';

const props = defineProps<{ venue: TradeVenue }>();
const enabled = ref(false);
const editable = ref(false);
const busy = ref(true);
const error = ref<ParsedApiError | null>(null);

async function load() {
  busy.value = true;
  error.value = null;
  try {
    const state = await readTradeAlerts(props.venue);
    enabled.value = state.enabled;
    editable.value = state.editable;
  } catch (cause) {
    error.value = getParsedApiError(cause);
  } finally {
    busy.value = false;
  }
}

async function update(value: boolean) {
  if (busy.value || !editable.value) return;
  busy.value = true;
  try {
    enabled.value = (await saveTradeAlerts(props.venue, value)).enabled;
  } catch (cause) {
    error.value = getParsedApiError(cause);
  } finally {
    busy.value = false;
  }
}
onMounted(load);
</script>

<template>
  <div class="space-y-2">
    <label class="inline-flex items-center gap-2 text-sm">
      <Switch
        aria-label="开平仓通知"
        :model-value="enabled"
        :disabled="busy || !editable || !!error"
        @update:model-value="update"
      />
      开平仓通知
    </label>
    <p class="text-xs text-muted-foreground">
      {{ venue === 'intraday' || typeof venue === 'object' ? '全站模拟成交通知，由管理员设置。' : '成交通知发送给开启此开关的管理员。' }}
    </p>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重新读取设置"
      @action="load"
    />
  </div>
</template>
