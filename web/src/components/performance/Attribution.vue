<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue';
import type { Series, Trade } from '@/api/performance';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog';
import FieldSelect from '@/components/forms/FieldSelect.vue';
import PerformanceTable from './PerformanceTable.vue';
import { contributionBasis, instrument, label, num, tradeFields } from './display';

const props = defineProps<{ series: Series; currency: string }>();
const dimensions = { symbol: '标的', side: '交易方向', regime: '市场环境', factor_bucket: '因子分组', holding: '持仓时长', entry: '开仓原因', exit: '退出原因', leverage: '开仓杠杆' };
const dimension = ref('symbol');
const selected = shallowRef<Trade>();
watch(() => props.series, () => selected.value = undefined);
const groups = computed(() => props.series.groups.filter(g => g.dimension === dimension.value).sort((a,b) => a.pnl - b.pnl));
const trades = computed(() => props.series.trades.map(t => ({ ...t, instrument: instrument(t), direction: t.quantity > 0 ? '多' : '空' })));
const distributions = computed(() => [
  { title: '单笔收益率分布', key: 'distribution', labels: ['<−5%','−5~−2%','−2~0%','0~2%','2~5%','≥5%'] },
  { title: '持仓时间分布', key: 'holding', labels: ['<1小时','1–4小时','4–24小时','1–7天','≥7天'] },
].map(d => ({ title: d.title, items: d.labels.map(text => ({ text, count: props.series.groups.find(g => g.dimension === d.key && g.label === text)?.count ?? 0 })) })));
const stats = { count: '笔数', pnl: '收益', contribution: '收益贡献', win_rate: '胜率', expectancy: '单笔期望', loss_streak: '最大连亏', duration: '平均持仓', mfe: '平均 MFE', mae: '平均 MAE', capture: '捕获率', fee: '手续费', funding: '资金费', slippage: '滑点' };
const detail = { instrument: '标的', direction: '方向', opened: '开仓', closed: '平仓', pnl: '收益', rate: '收益率', duration: '持仓', leverage: '杠杆', mfe: 'MFE', mae: 'MAE', capture: '捕获率', exit_reason: '退出原因' };
const review = computed(() => {
  const low = props.series.trades.filter(t => t.pnl > 0 && t.capture != null && t.capture < .5);
  const losses = props.series.trades.filter(t => t.pnl < 0 && t.mfe != null && t.mfe > 0);
  const drag = props.series.trades.filter(t => t.gross > 0 && t.pnl <= 0);
  const repeat = props.series.groups.filter(g => g.dimension === 'symbol' && g.loss_streak >= 3 && g.pnl < 0);
  return [
    repeat.length && '连续亏损至少 3 笔且净亏损的标的有 ' + repeat.map(g => g.label).join('、'),
    low.length && low.length + ' 笔盈利交易捕获不足一半的持仓期最大浮盈',
    losses.length && losses.length + ' 笔交易曾有浮盈，最终亏损',
    drag.length && drag.length + ' 笔成交毛收益为正，扣除已知费用后未盈利',
  ].filter(Boolean);
});
</script>

<template>
  <section class="space-y-4 rounded-xl border bg-card p-4">
    <div class="flex items-center justify-between gap-3">
      <h2 class="font-semibold">
        盈亏归因
      </h2>
      <FieldSelect
        v-model="dimension"
        class="w-40"
        aria-label="归因维度"
        :options="Object.entries(dimensions).map(([value,text]) => ({ value, label: text }))"
      />
    </div>
    <ul
      v-if="review.length"
      class="space-y-1 rounded-lg bg-muted/40 p-3 text-sm"
    >
      <li
        v-for="item in review"
        :key="item"
      >
        {{ item }}
      </li>
    </ul>
    <PerformanceTable
      :key="dimension"
      :rows="groups"
      :columns="{ label: '分组', ...stats }"
    />
    <p class="text-xs text-muted-foreground">
      <template v-if="series.base">
        收益贡献按{{ contributionBasis(series) }}逐笔折算后相加。
      </template>
      浮盈和回撤只描述持仓期间的观测结果，无法单独证明止盈过早或止损过紧。
    </p>
    <div class="grid gap-6 sm:grid-cols-2">
      <div
        v-for="group in distributions"
        :key="group.title"
        class="space-y-2"
      >
        <h3 class="text-sm font-medium">
          {{ group.title }}
        </h3>
        <div
          v-for="bin in group.items"
          :key="bin.text"
          class="flex items-center gap-3 text-xs tabular-nums"
        >
          <span class="w-16">{{ bin.text }}</span>
          <div class="h-2 flex-1 overflow-hidden rounded bg-muted">
            <div
              class="h-full rounded bg-brand"
              :style="{width: (100 * bin.count / series.count) + '%'}"
            />
          </div>
          <span class="w-14 text-right">{{ bin.count }} 笔</span>
        </div>
      </div>
    </div>
  </section>
  <section
    data-testid="performance-trades"
    class="space-y-3"
  >
    <h2 class="font-semibold">
      逐笔明细 <span class="text-sm font-normal text-muted-foreground">共 {{ trades.length }} 笔 · 点击查看开平仓与费用</span>
    </h2>
    <PerformanceTable
      :rows="trades"
      :columns="detail"
      actionable
      @choose="selected = $event"
    />
    <Dialog
      :open="!!selected"
      @update:open="!$event && (selected = undefined)"
    >
      <DialogContent
        v-if="selected"
        class="max-h-[85dvh] overflow-y-auto"
      >
        <DialogHeader>
          <DialogTitle>{{ instrument(selected) }}</DialogTitle>
          <DialogDescription>{{ label(series) }} · {{ currency }} · {{ series.version }}</DialogDescription>
        </DialogHeader>
        <dl class="grid grid-cols-2 gap-4">
          <div
            v-for="[key,value] in tradeFields(selected)"
            :key="key"
          >
            <dt class="text-xs text-muted-foreground">
              {{ key }}
            </dt>
            <dd class="break-words text-sm font-medium tabular-nums">
              {{ value }}
            </dd>
          </div>
        </dl>
        <p class="text-xs text-muted-foreground">
          成交价已含滑点。收益扣除可核实的手续费与资金费，缺失项以 — 显示。已实现收益 {{ num(selected.pnl, 6) }} {{ currency }}。
        </p>
      </DialogContent>
    </Dialog>
  </section>
</template>
