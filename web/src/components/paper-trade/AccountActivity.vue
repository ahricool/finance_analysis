<script setup lang="ts">
import { computed } from 'vue';
import { Tabs, TabsList, TabsTrigger, TabsContent } from '@/components/ui/tabs';
import type { ContractQuote } from '@/api/contracts';
import type { PaperSnapshot } from '@/api/paperTrade';
import type { LiveSnapshot } from '@/api/liveTrade';
import PaperTable, { type Column } from './PaperTable.vue';

const props = defineProps<{ snapshot: PaperSnapshot | LiveSnapshot | null; contracts: Map<string, ContractQuote> }>();
const col = (key: string, label: string, numeric = false): Column => ({ key, label, numeric });
const time = (key: string): Column => ({ key, label: '时间', time: true });
const symbol = col('symbol', '合约');
const side = col('side', '方向');
const source = col('source', '来源');
const price = col('price', '价格', true);
const orders = [symbol, side, price, col('origQty', '委托数量', true),
  col('executedQty', '成交数量', true), col('status', '状态'), col('type', '类型'), time('time'), source, col('orderId', '订单 ID')];
const algos = [symbol, side, col('triggerPrice', '触发价', true),
  col('quantity', '数量', true), col('orderType', '类型'), col('algoStatus', '状态'), time('createTime'), source, col('algoId', 'Algo ID'), col('actualOrderId', '实际订单 ID')];
const trades = [symbol, side, price, col('qty', '数量', true), { ...col('realizedPnl', '已实现盈亏', true), pnl: true },
  time('time'), col('commission', '手续费', true), col('commissionAsset', '费用币种'), source,
  col('positionSide', '持仓模式'), col('id', '成交 ID'), col('orderId', '订单 ID')];
const income = [symbol, col('incomeType', '流水类型'), { ...col('income', '金额', true), pnl: true }, col('asset', '币种'), time('time')];
const panels = computed(() => [
  { key: 'trades', label: '成交明细', rows: props.snapshot?.trades, columns: trades },
  { key: 'open', label: '普通挂单', rows: props.snapshot?.view?.open_orders, columns: orders },
  { key: 'conditional', label: '条件挂单', rows: props.snapshot?.view?.open_algos, columns: algos },
  { key: 'income', label: '资金流水', rows: props.snapshot?.income, columns: income },
]);
</script>

<template>
  <Tabs
    default-value="trades"
    class="min-w-0 gap-3 rounded-xl border bg-card p-4"
  >
    <TabsList
      aria-label="委托与成交"
      class="h-auto max-w-full flex-wrap justify-start"
    >
      <TabsTrigger
        v-for="panel in panels"
        :key="panel.key"
        :value="panel.key"
      >
        {{ panel.label }}
        <span
          v-if="panel.rows && (panel.key === 'open' || panel.key === 'conditional')"
          class="ml-1 text-xs tabular-nums text-muted-foreground"
        >{{ panel.rows.length }}</span>
      </TabsTrigger>
    </TabsList>
    <TabsContent
      v-for="panel in panels"
      :key="panel.key"
      :value="panel.key"
    >
      <PaperTable
        :contracts="contracts"
        :rows="panel.rows ?? []"
        :columns="panel.columns"
      />
    </TabsContent>
  </Tabs>
</template>
