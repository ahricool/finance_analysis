<script setup lang="ts">
import { computed } from 'vue';
import type { ContractQuote } from '@/api/contracts';
import type { Row } from '@/api/paperTrade';
import PaperTable, { type Column } from './PaperTable.vue';

const props = defineProps<{ positions: Row[]; complete: boolean; contracts: Map<string, ContractQuote> }>();
const rows = computed(() => props.positions.filter(p => p.source === 'EXTERNAL' || p.source === 'MIXED')
  .map(p => ({
    ...p,
    externalAmt: p.externalAmt ?? (p.source === 'EXTERNAL' ? p.positionAmt : null),
    externalEntry: p.source === 'EXTERNAL' ? p.entryPrice : null,
    externalProfit: p.source === 'EXTERNAL' ? p.unRealizedProfit : null,
    externalMargin: p.source === 'EXTERNAL' ? p.positionInitialMargin : null,
  })));
const pending = computed(() => props.positions.some(p => !['STRATEGY', 'EXTERNAL', 'MIXED'].includes(String(p.source))));
const columns: Column[] = [
  { key: 'symbol', label: '合约' }, { key: 'direction', label: '方向' },
  { key: 'externalAmt', label: '数量', numeric: true },
  { key: 'externalProfit', label: '未实现盈亏', numeric: true, pnl: true },
  { key: 'externalEntry', label: '开仓均价', numeric: true },
  { key: 'markPrice', label: '标记价', numeric: true },
  { key: 'leverage', label: '杠杆', numeric: true, suffix: '×' },
  { key: 'externalMargin', label: '占用保证金', numeric: true },
  { key: 'source', label: '归属' },
];
</script>

<template>
  <section class="min-w-0 space-y-3 rounded-xl border bg-card p-4">
    <h2 class="text-lg font-semibold">
      非策略管理仓位
    </h2>
    <p
      v-if="!complete"
      class="text-sm text-muted-foreground"
    >
      等待账户同步和成交核对。
    </p>
    <template v-else>
      <p class="text-xs leading-relaxed text-muted-foreground">
        以下仓位已计入上方账户持仓。混合持仓只列非策略数量，合并均价、保证金和浮盈亏请看上表。
        手动减仓优先扣减策略数量。
        <span v-if="pending">部分持仓归属待核对，暂未列入。</span>
      </p>
      <PaperTable
        :contracts="contracts"
        :rows="rows"
        :columns="columns"
      />
    </template>
  </section>
</template>
