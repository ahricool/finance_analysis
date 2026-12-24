<script setup lang="ts">
import { computed, onBeforeUnmount, ref, useId, watch } from 'vue';
import { Switch } from '@/components/ui/switch';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { useAuthStore } from '@/stores/authStore';

import { fetchOpportunityAlert, saveOpportunityAlert, type AlertKind } from '@/api/opportunityAlert';
import { opportunityKinds } from '@/components/intraday-options/labels';

const shapes: { kind: AlertKind; description: string }[] = [
  { kind: 'box_breakout', description: '价格在区间内反复震荡后，连续两根分钟线收在箱体上沿之上或下沿之下。' },
  { kind: 'box_retest', description: '箱体突破后，价格回到原边界附近，随后再次沿突破方向站稳。' },
  { kind: 'trend_recovery', description: '趋势中的价格回撤到 20 分钟指数均线附近，随后恢复原来的方向。' },
  { kind: 'trend_continuation', description: '价格沿趋势推进，经过短暂的窄幅整理后，再次向原方向突破。' },
  { kind: 'pivot_breakout', description: '分钟收盘价突破近期已确认的局部高点或跌破局部低点。' },
  { kind: 'midday_wave_breakout', description: '价格突破过去 30 至 60 分钟的震荡区间。强突破可由单根分钟线确认。' },
];
const props = defineProps<{ symbol: string; contract?: boolean }>();
const id = useId();
const auth = useAuthStore();
const canEdit = computed(() => auth.currentUser?.role === 'admin');
const enabled = ref<AlertKind[] | null>(null);
const busy = ref(false);
const error = ref<ParsedApiError | null>(null);
let generation = 0;
let controller: AbortController | undefined;

async function load() {
  const request = ++generation;
  controller?.abort();
  controller = new AbortController();
  enabled.value = null;
  busy.value = true;
  error.value = null;
  try {
    const result = await fetchOpportunityAlert(props.symbol, controller.signal, !!props.contract);
    if (request === generation) enabled.value = result.enabled_kinds;
  } catch (cause) {
    if (request === generation) error.value = getParsedApiError(cause);
  } finally {
    if (request === generation) busy.value = false;
  }
}

async function update(kind: AlertKind, value: boolean) {
  if (busy.value || enabled.value === null || !canEdit.value) return;
  const request = ++generation;
  busy.value = true;
  error.value = null;
  try {
    const result = await saveOpportunityAlert(props.symbol, kind, value, !!props.contract);
    if (request === generation) enabled.value = result.enabled_kinds;
  } catch (cause) {
    if (request === generation) error.value = getParsedApiError(cause);
  } finally {
    if (request === generation) busy.value = false;
  }
}
watch(() => [props.symbol, props.contract], load, { immediate: true });
onBeforeUnmount(() => { ++generation; controller?.abort(); });
</script>

<template>
  <section class="space-y-4">
    <div class="space-y-1">
      <div class="flex items-center justify-between gap-3">
        <h3 class="font-semibold">
          形态提醒
        </h3>
        <span
          role="status"
          class="text-xs text-muted-foreground tabular-nums"
        >
          {{ busy ? (enabled === null ? '正在读取设置…' : '正在保存设置…') : enabled ? `已开启 ${enabled.length} / ${shapes.length}` : '' }}
        </span>
      </div>
      <p class="text-sm leading-6 text-muted-foreground">
        每根 1 分钟 K 线收盘后检查。所选形态首次确认或首次延伸时立即推送，同一标的同一分钟的形态合并为一条消息。
      </p>
    </div>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      action-label="重新读取设置"
      @action="load"
    />
    <div class="grid gap-3 sm:grid-cols-2">
      <div
        v-for="{ kind, description } in shapes"
        :key="kind"
        class="space-y-2 rounded-xl border p-4"
        :class="enabled?.includes(kind) ? 'border-brand/40 bg-brand/5' : 'bg-card'"
      >
        <div class="flex items-center justify-between gap-4">
          <h4 class="text-sm font-semibold">
            {{ opportunityKinds[kind] }}
          </h4>
          <Switch
            :aria-label="opportunityKinds[kind]"
            :aria-describedby="`${id}-${kind}`"
            :model-value="enabled?.includes(kind) ?? false"
            :disabled="busy || enabled === null || !canEdit"
            @update:model-value="update(kind, $event)"
          />
        </div>
        <p
          :id="`${id}-${kind}`"
          class="text-sm leading-6 text-muted-foreground"
        >
          {{ description }}
        </p>
      </div>
    </div>
    <p class="text-xs leading-5 text-muted-foreground">
      {{ canEdit ? '设置全站共享，全部关闭会清除该标的的跟踪状态。' : '仅管理员可修改此全站设置。' }}
      提醒仅跟踪参考价和保护位，不会自动下单。
    </p>
  </section>
</template>
