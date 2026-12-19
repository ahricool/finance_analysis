<script setup lang="ts">
import { computed } from 'vue';
import { ChevronRight } from 'lucide-vue-next';
import type { MarketStructureSnapshot } from '@/api/marketStructure';
import BilingualLabel from '@/components/app/BilingualLabel.vue';
import { formatPercent, formatScore } from '@/utils/quant';
const props = defineProps<{ snapshot: MarketStructureSnapshot }>();
const stateNames: Record<string, string> = {
  BROAD_STRENGTH: '广泛走强', NORMAL: '正常', MILD_DIVERGENCE: '轻度背离', STRONG_DIVERGENCE: '指数明显强于成分股',
  STABLE: '排名稳定', FAST: '快速轮动', EXTREME: '剧烈轮动',
};
const metrics = computed(() => [
  { key: 'breadthDivergence', value: formatPercent(props.snapshot.breadth.breadthDivergence5D),
    state: stateNames[props.snapshot.metrics.states.breadth],
    explanation: '5D 基准收益 − 成分股收益中位数；正值越高，指数领先普通股票越明显。' },
  { key: 'rotationVelocity', value: formatScore(props.snapshot.rotation.rotationVelocity3D), scale: true,
    state: stateNames[props.snapshot.metrics.states.rotation ?? ''] ?? '历史不足或成员变化',
    explanation: 'ETF 综合排名与第 3 个历史快照日比较：0 稳定，50 明显轮动，100 完全反转。' },
  { key: 'leadershipConcentration', value: formatPercent(props.snapshot.leadership.leadershipConcentration5D),
    state: 'Top 10% · 5D', explanation: '正收益前 10% 股票占全体正收益之和的比例；描述领涨分布，非市值加权指数贡献。' },
  { key: 'leadershipHhi', value: formatScore(props.snapshot.leadership.leadershipHhi5D), scale: true,
    state: '5D · 样本数归一化', explanation: '正收益份额的平方和归一化到 0–100。均匀上涨为 0，单只股票贡献全部上涨为 100。' },
]);
</script>

<template>
  <div class="space-y-3">
    <p
      v-if="snapshot.tradeDate < snapshot.expectedTradeDate"
      class="text-sm text-muted-foreground"
    >
      暂无今日市场结构数据 · 以下为最近正式快照
    </p>
    <div class="grid grid-cols-2 gap-3 xl:grid-cols-4">
      <details
        v-for="metric in metrics"
        :key="metric.key"
        class="@container group min-w-0 rounded-lg bg-muted/65 p-3 transition-colors open:bg-muted hover:bg-accent"
      >
        <summary class="list-none text-xs text-muted-foreground [&::-webkit-details-marker]:hidden">
          <span class="flex min-h-12 items-start justify-between gap-1 @[11rem]:min-h-9">
            <BilingualLabel
              :label="metric.key"
              class="font-medium"
              wrap
            />
            <ChevronRight class="size-3.5 shrink-0 transition-transform group-open:rotate-90" />
          </span>
          <strong class="mb-1.5 block text-[1.375rem] leading-7 font-semibold tracking-tight tabular-nums text-foreground">
            {{ metric.value }}<span
              v-if="metric.scale"
              class="text-xs font-normal text-muted-foreground"
            > / 100</span>
          </strong>
          <span>{{ metric.state }}</span>
        </summary>
        <p class="mt-3 border-t pt-2 text-xs leading-5 text-muted-foreground">
          {{ metric.explanation }}
        </p>
      </details>
    </div>
    <details class="text-xs break-words text-muted-foreground">
      <summary class="w-fit font-medium hover:text-foreground">
        范围与广度明细
      </summary>
      <p class="mt-2 leading-6">
        {{ snapshot.metrics.universeKey }} · {{ snapshot.metrics.memberCount }}/{{ snapshot.metrics.universeSize }} 只
        · 覆盖率 {{ formatPercent(snapshot.metrics.dataCoverage) }} · 基准 {{ snapshot.metrics.benchmarkCode }}<br>
        基准 5D {{ formatPercent(snapshot.breadth.benchmarkReturn5D) }} · 中位数 {{ formatPercent(snapshot.breadth.medianMemberReturn5D) }}<br>
        5D 上涨占比 {{ formatPercent(snapshot.breadth.memberPositiveRatio5D) }} · MA10 以上 {{ formatPercent(snapshot.breadth.memberAboveMa10Ratio) }} · MA20 以上 {{ formatPercent(snapshot.breadth.memberAboveMa20Ratio) }}
      </p>
    </details>
  </div>
</template>
