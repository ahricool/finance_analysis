<script setup lang="ts">
import { computed } from 'vue';
import { ExternalLink } from 'lucide-vue-next';
import { Badge } from '@/components/ui/badge';
import type { StrategyMetadataLike } from './StrategyMetadataSummary.vue';

export interface StrategyRuleItem {
  key?: string;
  label: string;
  text: string;
}

const props = defineProps<{
  strategyKey: string;
  metadata?: StrategyMetadataLike | null;
  rules?: StrategyRuleItem[] | null;
  fallbackDescription?: string | null;
}>();

const keyText = computed(() => props.metadata?.strategy_key ?? props.metadata?.strategyKey ?? props.strategyKey);
const researchId = computed(() => props.metadata?.research_id ?? props.metadata?.researchId ?? '');
const researchRound = computed(() => props.metadata?.research_round ?? props.metadata?.researchRound ?? '');
const researchUrl = computed(() => {
  const raw = (props.metadata?.research_url ?? props.metadata?.researchUrl ?? '').trim();
  return /^https?:\/\//i.test(raw) ? raw : '';
});

const coreKeys = new Set(['entry', 'exit', 'stop_loss', 'take_profit']);
const isCore = (rule: StrategyRuleItem) => Boolean(rule.key && coreKeys.has(rule.key))
  || ['进场条件', '退出条件', '止损条件', '止盈条件', '止盈与锁盈条件'].includes(rule.label);

const metaEntries = computed(() => {
  if (!props.metadata) return [];
  return [
    { label: '策略标识（Key）', value: keyText.value, mono: true },
    { label: '研究原型 / 代号', value: researchId.value, mono: true },
    { label: '策略类型', value: props.metadata.category ?? '' },
    { label: '交易方向', value: props.metadata.direction ?? '' },
    { label: '评估 / 调仓节奏', value: props.metadata.cadence ?? '' },
    { label: '标的池与仓位上限', value: props.metadata.universe ?? '' },
    { label: '敞口与风险预算', value: props.metadata.exposure ?? '' },
    { label: '调研轮次', value: researchRound.value, href: researchUrl.value },
  ].filter(item => item.value);
});
</script>

<template>
  <div
    class="min-w-0 space-y-4"
    data-testid="strategy-rules-panel"
  >
    <section
      v-if="metaEntries.length"
      class="rounded-xl border bg-card p-4"
    >
      <h3 class="text-sm font-semibold">
        策略元数据与研究出处
      </h3>
      <p
        v-if="metadata?.summary"
        class="mt-2 text-sm leading-relaxed text-muted-foreground"
      >
        {{ metadata.summary }}
      </p>
      <dl class="mt-3 grid gap-3 sm:grid-cols-2">
        <div
          v-for="entry in metaEntries"
          :key="entry.label"
          class="min-w-0 rounded-lg border bg-muted/20 p-3"
        >
          <dt class="text-xs text-muted-foreground">
            {{ entry.label }}
          </dt>
          <dd
            class="mt-1 break-words text-sm font-medium"
            :class="{ 'font-mono text-xs': entry.mono }"
          >
            <a
              v-if="entry.href"
              :href="entry.href"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex items-center gap-1 underline underline-offset-2 hover:text-primary"
            >
              {{ entry.value }}<ExternalLink
                class="size-3.5 shrink-0"
                aria-hidden="true"
              />
            </a>
            <template v-else>
              {{ entry.value }}
            </template>
          </dd>
        </div>
      </dl>
    </section>

    <section class="rounded-xl border bg-card p-4">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <h3 class="text-sm font-semibold">
          交易规则明细
        </h3>
        <span class="text-xs text-muted-foreground">进场 · 退出 · 止损 · 止盈 · 仓位风控</span>
      </div>
      <div
        v-if="rules && rules.length"
        class="mt-4 grid gap-4 lg:grid-cols-2"
      >
        <article
          v-for="rule in rules"
          :key="rule.key ?? rule.label"
          class="min-w-0 rounded-lg border p-4"
          :class="isCore(rule) ? 'border-border bg-muted/30' : 'bg-muted/15'"
        >
          <div class="flex items-center justify-between gap-2">
            <h4 class="text-sm font-semibold">
              {{ rule.label }}
            </h4>
            <Badge
              v-if="isCore(rule)"
              variant="secondary"
              class="text-[11px]"
            >
              核心规则
            </Badge>
          </div>
          <p class="mt-2 break-words text-sm leading-relaxed text-muted-foreground">
            {{ rule.text }}
          </p>
        </article>
      </div>
      <p
        v-else
        class="mt-3 text-sm leading-relaxed text-muted-foreground"
      >
        {{ fallbackDescription || '暂无策略说明' }}
      </p>
      <slot name="footer" />
    </section>
  </div>
</template>
