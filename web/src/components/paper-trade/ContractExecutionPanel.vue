<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, useId } from 'vue';
import { Switch } from '@/components/ui/switch';
import { Button } from '@/components/ui/button';
import PaperTable from './PaperTable.vue';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { loadExecution, changeLeverage, changeLeverageMode, type LeverageMode, type Environment, type ExecutionView } from '@/api/cryptoStrategy';

const props = defineProps<{ environment: Environment }>();
const data = ref<ExecutionView>();
const error = ref<ParsedApiError | null>(null);
const sliderId = useId();
const leverage = ref(1);
const edited = ref(false);
const busy = ref(false);
const confirming = ref(false);
const flexible = computed(() => data.value?.leverage_mode === 'flexible');
const modeDialog = ref(false);
const requestedMode = ref<LeverageMode>('fixed');
function requestMode(value: boolean) {
  requestedMode.value = value ? 'flexible' : 'fixed';
  modeDialog.value = true;
}
async function submitMode() {
  if (busy.value) return;
  modeDialog.value = false;
  busy.value = true;
  submissionError.value = null;
  generation++;
  try {
    data.value = await changeLeverageMode(props.environment, requestedMode.value);
    edited.value = false;
    await refresh();
  } catch (err) {
    submissionError.value = getParsedApiError(err);
    await refresh();
  } finally { busy.value = false; }
}
const submissionError = ref<ParsedApiError | null>(null);
const visibleError = computed(() => submissionError.value ?? error.value);
const account = computed(() => props.environment === 'live' ? '真实账户' : 'Demo 账户');
const symbols = computed(() => data.value?.strategy_symbols ?? []);
const values = computed(() => symbols.value.map(s => data.value?.leverages[s] ?? null));
const uniform = computed(() => values.value.length && values.value.every(v => v === values.value[0]) ? values.value[0] : null);
const currentLabel = computed(() => {
  if (!data.value?.fresh || !values.value.length) return '等待同步';
  if (uniform.value != null) return uniform.value + '×';
  if (values.value.includes(null)) return '部分合约倍数未知';
  return '各合约倍数不同';
});
const batch = computed(() => data.value?.leverage_batch);
const pendingStates = new Set(['QUEUED', 'SENDING', 'UNKNOWN', 'ACCEPTED']);
const waiting = computed(() => batch.value?.items.filter(r => pendingStates.has(r.status)).length ?? 0);
const failures = computed(() => batch.value?.items.filter(r => r.status !== 'CONFIRMED' && !pendingStates.has(r.status)) ?? []);
const confirmed = computed(() => batch.value?.items.filter(r => r.status === 'CONFIRMED').length ?? 0);
const disabled = computed(() => busy.value || !data.value?.fresh || !symbols.value.length ||
  waiting.value > 0 || leverage.value === uniform.value);
type Adjustment = { value: number; symbols: string[]; id: string };
const attempt = ref<Adjustment>();
function openConfirmation() {
  if (disabled.value) return;
  const previous = attempt.value;
  if (!previous || previous.value !== leverage.value || previous.symbols.join(',') !== symbols.value.join(',')) {
    attempt.value = { value: leverage.value, symbols: [...symbols.value], id: crypto.randomUUID() };
  }
  confirming.value = true;
}
const targetRows = computed(() => Object.entries(data.value?.target?.targets ?? {}).map(([symbol, target]) => {
  const weight = Number(target.weight) * 100;
  const multiple = data.value?.fresh ? data.value.leverages[symbol] : null;
  const level = flexible.value ? target.leverage : multiple;
  const valid = (!flexible.value || target.flexible_eligible !== false) && level != null && level >= 1 && level <= (flexible.value ? 20 : 10);
  const exposure = valid ? (weight * level * (flexible.value ? Number(data.value?.target?.weight_scale ?? 1) : 1)).toFixed(2) : null;
  return { symbol, weight: weight.toFixed(2), leverage: target.leverage, confirmed: multiple, exposure };
}));
const rows = computed(() => data.value?.commands.map(row => ({
  ...row, value: row.action === 'LEVERAGE_MODE' ? (row.payload.leverage_mode === 'flexible' ? '灵活' : '固定') : row.action === 'LEVERAGE' ? row.payload.leverage + '×' :
    (Number(row.payload.weight) * 100).toFixed(2) + '%',
})) ?? []);
let timer: ReturnType<typeof setInterval>;
let generation = 0;
async function refresh() {
  const id = ++generation;
  try {
    const result = await loadExecution(props.environment);
    if (id === generation) {
      data.value = result;
      error.value = null;
      if (!edited.value && !confirming.value && !busy.value) {
        const suggested = result.leverage_batch?.leverage ?? uniform.value;
        leverage.value = suggested != null && suggested >= 1 && suggested <= 10 ? suggested : 1;
      }
    }
  } catch (err) {
    if (id === generation) { data.value = undefined; error.value = getParsedApiError(err); }
  }
}
async function submit() {
  const request = attempt.value;
  if (!request || busy.value) return;
  confirming.value = false;
  busy.value = true;
  submissionError.value = null;
  generation++;
  try {
    const result = await changeLeverage(props.environment, request.value, request.symbols, request.id);
    if (data.value) data.value = { ...data.value, leverage_batch: result };
    attempt.value = undefined;
    edited.value = false;
    await refresh();
  } catch (err) {
    submissionError.value = getParsedApiError(err);
    await refresh();
  } finally { busy.value = false; }
}
onMounted(() => { void refresh(); timer = setInterval(refresh, 10_000); });
onBeforeUnmount(() => { generation++; clearInterval(timer); });
</script>

<template>
  <section class="space-y-4 rounded-xl border bg-card p-4 sm:p-5">
    <h2 class="text-lg font-semibold">
      合约杠杆
    </h2>
    <p
      class="text-sm text-muted-foreground"
      role="status"
    >
      策略池 {{ symbols.length }} 个合约 · 当前{{ currentLabel }}。新仓按扣除外部占用后的权益、策略权重与杠杆定量。已有仓位沿用开仓时的资金基数。
    </p>
    <div class="flex flex-wrap items-center gap-2 text-sm">
      固定杠杆
      <Switch
        aria-label="灵活杠杆"
        :model-value="flexible"
        :disabled="busy || !data || waiting > 0"
        @update:model-value="requestMode"
      />
      灵活杠杆（策略自主 1–20×）
    </div>
    <p
      v-if="flexible"
      class="text-sm text-muted-foreground"
    >
      持仓中可调整杠杆，交易所确认后加减仓。保证金不足时先减仓，全平优先。
    </p>
    <p class="text-xs text-muted-foreground">
      {{ symbols.join(' · ') }}
    </p>
    <AppConfirmDialog
      v-model:open="modeDialog"
      :title="'切换' + account + '杠杆模式'"
      :description="requestedMode === 'flexible' ? '策略可在开仓及持仓中逐合约设置 1–20× 杠杆，交易所确认后加减仓。' : '下次策略调仓将使用交易所已确认的 1–10× 杠杆。'"
      confirm-text="确认切换"
      @confirm="submitMode"
    />
    <div
      v-if="!flexible"
      class="flex flex-wrap items-end gap-x-6 gap-y-4"
    >
      <div class="w-full space-y-2 sm:max-w-sm">
        <div class="flex items-baseline justify-between">
          <label
            :for="sliderId"
            class="text-sm font-medium"
          >目标杠杆</label>
          <output
            :for="sliderId"
            class="font-semibold tabular-nums"
          >{{ leverage }}×</output>
        </div>
        <input
          :id="sliderId"
          v-model.number="leverage"
          type="range"
          min="1"
          max="10"
          step="1"
          :aria-valuetext="leverage + '倍'"
          :disabled="busy || !data?.fresh || !symbols.length || waiting > 0"
          class="block h-6 w-full cursor-pointer accent-primary disabled:cursor-default"
          @input="edited = true"
        >
        <div
          aria-hidden="true"
          class="flex justify-between text-xs tabular-nums text-muted-foreground"
        >
          <span>1×</span><span>10×</span>
        </div>
      </div>
      <Button
        :disabled="disabled"
        @click="openConfirmation"
      >
        统一调整杠杆
      </Button>
    </div>
    <AppApiErrorAlert
      v-if="visibleError"
      :error="visibleError"
      @dismiss="submissionError = null; error = null"
    />
    <AppConfirmDialog
      v-model:open="confirming"
      :title="'统一调整' + account + '杠杆'"
      :description="`将 ${attempt?.symbols.length} 个策略合约设为 ${attempt?.value}×。下次策略调仓将按确认的倍数计算目标名义仓位。合约包括 ${attempt?.symbols.join('、')}。`"
      confirm-text="确认调整"
      @confirm="submit"
    />
    <div
      v-if="batch"
      class="space-y-1 text-sm"
    >
      <p role="status">
        最近调整至 {{ batch.leverage }}× · 已确认 {{ confirmed }}/{{ batch.items.length }} · 待核对 {{ waiting }} · 未成功 {{ failures.length }}
      </p>
      <ul
        v-if="failures.length"
        class="text-muted-foreground"
      >
        <li
          v-for="item in failures"
          :key="item.symbol"
        >
          {{ item.symbol }} · {{ item.reason || item.status }}
        </li>
      </ul>
    </div>
    <template v-if="data?.target">
      <h3 class="text-sm font-medium">
        策略目标仓位
      </h3>
      <PaperTable
        :rows="targetRows"
        :columns="[{ key: 'symbol', label: '合约' }, { key: 'weight', label: '策略权重 (%)', numeric: true },
                   ...(flexible ? [{ key: 'leverage', label: '策略杠杆 (1–20×)', numeric: true, suffix: '×' },
                                   { key: 'confirmed', label: '当前确认杠杆', numeric: true, suffix: '×' }] : []),
                   { key: 'exposure', label: '目标名义仓位 / 权益 (%)', numeric: true }]"
      />
    </template>
    <template v-if="rows.length">
      <h3 class="text-sm font-medium">
        执行记录
      </h3>
      <PaperTable
        :rows="rows"
        :columns="[
          { key: 'created_at', label: '时间', time: true }, { key: 'symbol', label: '合约' },
          { key: 'action', label: '操作' }, { key: 'value', label: '目标' },
          { key: 'status', label: '状态' }, { key: 'reason', label: '原因' },
        ]"
      />
    </template>
  </section>
</template>
