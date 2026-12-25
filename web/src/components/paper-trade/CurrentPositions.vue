<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { LoaderCircle } from 'lucide-vue-next';
import type { ContractQuote } from '@/api/contracts';
import type { CloseAllRequest, Environment } from '@/api/cryptoStrategy';
import type { PaperView } from '@/api/paperTrade';
import { Button } from '@/components/ui/button';
import AppConfirmDialog from '@/components/app/AppConfirmDialog.vue';
import PaperTable, { type Column } from './PaperTable.vue';

const props = defineProps<{
  environment: Environment; view?: PaperView | null; contracts: Map<string, ContractQuote>;
  connected: boolean; busy: boolean; liquidating?: boolean;
}>();
const emit = defineEmits<{ closeAll: [request: CloseAllRequest] }>();
const columns: Column[] = [
  { key: 'symbol', label: '合约' }, { key: 'direction', label: '方向' },
  { key: 'positionAmt', label: '数量', numeric: true },
  { key: 'unRealizedProfit', label: '未实现盈亏', numeric: true, pnl: true },
  { key: 'entryPrice', label: '开仓均价', numeric: true }, { key: 'markPrice', label: '标记价', numeric: true },
  { key: 'leverage', label: '杠杆', numeric: true, suffix: '×' }, { key: 'liquidationPrice', label: '强平价', numeric: true },
  { key: 'positionInitialMargin', label: '保证金', numeric: true }, { key: 'source', label: '归属' },
  { key: 'fundingRate', label: '资金费率', numeric: true }, { key: 'marginType', label: '保证金模式' },
  { key: 'positionSide', label: '持仓模式' },
];
const rows = computed(() => props.view?.positions ?? []);
const account = props.environment === 'live' ? 'Live 真实账户' : 'Demo 账户';
const confirming = ref(false);
const request = ref<CloseAllRequest>();
const changed = ref(false);
const positions = computed(() => rows.value.map(p => ({
  symbol: String(p.symbol), position_side: String(p.positionSide ?? 'BOTH'), amount: String(p.positionAmt),
})));
const disabled = computed(() => !props.connected || !props.view?.synced_at || !rows.value.length || props.busy || props.liquidating);
function confirmClose() {
  if (disabled.value || !props.view) return;
  changed.value = false;
  request.value = { synced_at: props.view.synced_at, positions: positions.value };
  confirming.value = true;
}
watch([positions, disabled], () => {
  if (confirming.value && (disabled.value || JSON.stringify(positions.value) !== JSON.stringify(request.value?.positions))) {
    confirming.value = false;
    changed.value = true;
  }
});
function submit() {
  if (!confirming.value || !request.value || disabled.value) return;
  confirming.value = false;
  emit('closeAll', request.value);
}
</script>

<template>
  <section class="min-w-0 space-y-3 rounded-xl border bg-card p-4">
    <header class="flex flex-wrap items-center justify-between gap-2">
      <h2 class="text-lg font-semibold">
        当前持仓
        <span class="ml-1 text-xs font-normal text-muted-foreground">USDT</span>
      </h2>
      <Button
        size="sm"
        variant="destructive"
        :disabled="disabled"
        @click="confirmClose"
      >
        <LoaderCircle
          v-if="liquidating || busy"
          class="animate-spin"
        />
        {{ liquidating ? '清仓核对中' : '一键平仓' }}
      </Button>
    </header>
    <p
      v-if="liquidating"
      role="status"
      class="text-sm text-muted-foreground"
    >
      正在撤单并按市价平仓。核对完成前请勿新增委托。
    </p>
    <p
      v-else-if="changed"
      role="status"
      class="text-sm text-muted-foreground"
    >
      账户状态或持仓已变化，未提交平仓请求。请核对后重新确认。
    </p>
    <slot />
    <PaperTable
      v-if="rows.length"
      :contracts="contracts"
      :rows="rows"
      :columns="columns"
    />
    <p
      v-else
      class="rounded-lg bg-muted/40 py-6 text-center text-sm text-muted-foreground"
    >
      {{ !connected ? '等待账户同步' : liquidating ? '等待核对剩余委托' : '当前空仓' }}
    </p>
    <AppConfirmDialog
      v-model:open="confirming"
      :title="account + ' · 一键平仓'"
      :description="`将关闭自动交易，撤销该账户全部 USDT 永续挂单和条件单，并按市价平掉全部 ${request?.positions.length} 笔持仓（含手动仓位）。成交价可能有滑点。核对完成前请勿新增委托，清仓后需手动开启自动交易。`"
      confirm-text="确认市价全平"
      destructive
      @confirm="submit"
    />
  </section>
</template>
