<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue';
import { Button } from '@/components/ui/button';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import PaperTable from './PaperTable.vue';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import AppApiErrorAlert from '@/components/app/AppApiErrorAlert.vue';
import { getParsedApiError, type ParsedApiError } from '@/api/error';
import { loadExecution, changeLeverage, type Environment, type ExecutionView } from '@/api/cryptoStrategy';

const props = defineProps<{ environment: Environment }>();
const data = ref<ExecutionView>();
const error = ref<ParsedApiError | null>(null);
const symbol = ref('');
const leverage = ref('');
const busy = ref(false);
const confirming = ref(false);
const account = computed(() => props.environment === 'live' ? '真实账户' : 'Demo 账户');
const current = computed(() => data.value?.leverages[symbol.value]);
const symbols = computed(() => Object.keys(data.value?.leverages ?? {}).sort().map(s => ({ value: s, label: s })));
const levels = Array.from({ length: 10 }, (_, i) => ({ value: String(i + 1), label: (i + 1) + '×' }));
const rows = computed(() => data.value?.commands.map(row => ({
  ...row, value: row.action === 'LEVERAGE' ? row.payload.leverage + '×' :
    (Number(row.payload.weight) * 100).toFixed(2) + '%',
})) ?? []);
const pending = computed(() => data.value?.commands.some(r => r.action === 'LEVERAGE' &&
  r.symbol === symbol.value && ['QUEUED', 'SENDING', 'UNKNOWN', 'ACCEPTED'].includes(r.status)));
const disabled = computed(() => busy.value || !data.value?.fresh || !symbol.value || !(symbol.value in data.value.leverages) ||
  !leverage.value || Number(leverage.value) === current.value || pending.value);
let timer: ReturnType<typeof setInterval>;
let generation = 0;
async function refresh() {
  const id = ++generation;
  try {
    const result = await loadExecution(props.environment);
    if (id === generation) { data.value = result; error.value = null; }
  } catch (err) {
    if (id === generation) { data.value = undefined; error.value = getParsedApiError(err); }
  }
}
async function submit() {
  if (disabled.value) return;
  confirming.value = false;
  busy.value = true;
  try { await changeLeverage(props.environment, symbol.value, Number(leverage.value)); leverage.value = ''; await refresh(); }
  catch (err) { error.value = getParsedApiError(err); }
  finally { busy.value = false; }
}
onMounted(() => { void refresh(); timer = setInterval(refresh, 10_000); });
onBeforeUnmount(() => { generation++; clearInterval(timer); });
</script>

<template>
  <section class="space-y-4 rounded-xl border bg-card p-4 sm:p-5">
    <h2 class="text-lg font-semibold">
      合约杠杆
    </h2>
    <div class="grid items-end gap-3 sm:grid-cols-[2fr_1fr_auto]">
      <FieldSelect
        v-model="symbol"
        label="合约"
        :options="symbols"
        @change="leverage = ''"
      />
      <FieldSelect
        v-model="leverage"
        label="目标杠杆"
        :options="levels"
        :disabled="!symbol"
      />
      <Button
        variant="outline"
        :disabled="disabled"
        @click="confirming = true"
      >
        调整杠杆
      </Button>
    </div>
    <p
      v-if="symbol"
      class="text-sm text-muted-foreground"
      role="status"
    >
      {{ account }} · {{ symbol }} · 当前 {{ current == null ? '—' : current + '×' }}
    </p>
    <AppApiErrorAlert
      v-if="error"
      :error="error"
      @dismiss="error = null"
    />
    <AppConfirmDialog
      v-model:open="confirming"
      :title="'调整' + account + '合约杠杆'"
      :description="symbol + ' · ' + (current == null ? '当前倍数未知' : current + '×') + ' → ' + leverage + '×'"
      confirm-text="确认调整"
      @confirm="submit"
    />
    <template v-if="data?.target">
      <h3 class="text-sm font-medium">
        策略目标仓位
      </h3>
      <PaperTable
        :rows="Object.entries(data.target.targets).map(([s, t]) => ({ symbol: s, weight: (Number(t.weight) * 100).toFixed(2) }))"
        :columns="[{ key: 'symbol', label: '合约' }, { key: 'weight', label: '占账户权益 (%)', numeric: true }]"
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
